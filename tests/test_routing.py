"""Smart assignment chooses participants, never capabilities."""

import asyncio
from uuid import uuid4

import pytest

from swarm import engine, routing
from tests.test_engine import create
from tests.test_features import send
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_supervision_team import Team


def candidates():
    roles = ["产品经理", "架构师", "后端开发", "前端开发"]
    return [
        dict(
            id=i,
            role=role,
            name="员工" + str(i),
            agent="",
            skills=[],
            access="none",
            avatar=i,
            prompt="private",
        )
        for i, role in enumerate(roles, 1)
    ]


@pytest.mark.parametrize(
    "q",
    [
        "帮我做数据库设计",
        "设计一套订单管理数据库表结构",
        "MySQL 表设计和索引方案",
        "出个订单建表 SQL",
    ],
)
def test_database_is_engineering_work_with_architecture_review(q):
    roster = candidates()
    pick = routing.quick(q, roster)
    assert pick.primary == 3 and pick.reviewers == [2] and not pick.helpers
    assert "后端" in pick.why
    assert routing.quick("前端只展示数据库表结构，不要设计数据库", roster) is None
    assert routing.quick("用数据库设计这个例子写产品文案", roster) is None
    assert routing.quick("按客服流程做一张表", roster) is None


@pytest.mark.parametrize(
    "bad",
    [
        dict(primary=88),
        dict(primary=1, helpers=[1]),
        dict(primary=1, reviewers=[2], helpers=[2]),
        dict(primary=1, helpers=[2, 3, 4]),
        dict(primary=1, access="auto"),
        dict(primary=True),
    ],
)
def test_model_cannot_expand_roster_or_grants(bad):
    with pytest.raises(ValueError):
        routing.validate(bad | dict(why="理由"), candidates())


def test_public_routing_prompt_discards_private_material():
    people = candidates()
    people[2].update(
        agent="backend",
        skills=["database-migration"],
        browser=dict(mode="read", sites=["https://private.example"]),
    )
    text = routing.prompt(people, "设计订单表", [], "")
    assert "database-migration" in text and "backend" in text
    assert "private" not in text and "https:" not in text


async def test_auto_plan_is_replaced_before_workers_and_stays_limited(monkeypatch):
    job = create(4, "auto")
    job.people = candidates()
    job.question = "根据数据做个可视化面板"
    job.store.uploads = "not-used"

    async def save(*_):
        return 1

    job.store.execute = save

    async def members(_):
        return candidates()

    job.store.members = members
    team = Team()
    monkeypatch.setattr(engine, "Codex", lambda: team)

    async def choose(job, row):
        assert row["status"] == "running"
        return routing.Choice(primary=4, helpers=[3], why="后端整理数据，前端做面板")

    monkeypatch.setattr(routing, "choose", choose)
    seen = []
    job.send = lambda _, e: seen.append(e["data"])
    await job.prepare()
    assert seen[0]["report"]["chain"]["selecting"] and not team.threads
    await job.run(asyncio.Lock())
    chain = job.rows[0]["report"]["chain"]
    assert chain["primary"] == 4 and chain["dependencies"] == [dict(before=3, after=4)]
    published = next(
        i for i, m in enumerate(seen) if m.get("report", {}).get("chain", {}).get("primary") == 4
    )
    started = next(i for i, m in enumerate(seen) if m["step"] == 5 and m["status"] == "running")
    assert published < started
    assert list(team.work) == ["员工3", "员工4"]
    assert all(("private" not in r.get("content", "")) for r in seen)


def test_room_automatic_and_named_member_override(web, monkeypatch):
    c, url = web
    room = c.get(url).json()
    for p in room["members"]:
        c.delete(url + f"/members/{p['id']}").raise_for_status()
    ids = []
    for p in candidates():
        p.pop("id")
        ids.append(c.post(url + "/members", json=p).raise_for_status().json()["id"])
    monkeypatch.setattr(engine, "Codex", Team)

    def ask(text, selected=None):
        rows = send(
            c, url, dict(text=text, mode="auto", members=selected or [], request_id=str(uuid4()))
        )
        return [m for m in rows if m["batch"] == rows[-1]["batch"]]

    rows = ask("请设计订单数据库")
    chain = rows[0]["report"]["chain"]
    assert chain["primary"] == ids[2] and chain["workers"] == [ids[2]]
    assert chain["rules"][0]["supervisor"] == ids[1]
    assert {r["member"] for r in rows if r["member"]} == set(ids[1:3])
    assert rows[0]["detail"].startswith("主责")
    assert any(r["step"] == 7 for r in rows)
    assert "private" not in str(chain)
    named = ask("请设计订单数据库", [ids[0]])
    assert len(named) == 2 and named[1]["member"] == ids[0]
    assert named[0]["report"]["chain"]["mode"] == "parallel"
    typed = ask("@员工4 帮我设计数据库")
    assert len(typed) == 2 and typed[1]["member"] == ids[3]
    err = c.post(
        url + "/messages",
        json=dict(text="@不存在 设计订单数据库", mode="auto", members=[], request_id=str(uuid4())),
    )
    assert err.status_code == 422


def test_mentions_and_limited_database_assignments():
    roster = candidates()
    assert routing.mentions("引用 小明「@员工4 设计」\n\n帮我设计", roster) == []
    assert routing.mentions("发到 user@example.com。@员工3", roster) == []
    assert routing.mentions("@员工2 @员工3 设计", roster) == [2, 3]
    assert routing.mentions("@全员 设计", roster) == [1, 2, 3, 4]
    assert routing.quick("设计订单数据库，不要执行 SQL", roster).primary == 3
    assert routing.quick("让产品经理讲讲数据库设计的思路", roster) is None
    assert routing.quick("请不要让后端设计数据库", roster) is None
    assert routing.quick("我不做数据库设计了，帮我排下项目计划", roster) is None
    assert routing.quick("只要后端一人设计数据库", roster) is None
    assert routing.quick(
        "设计 MySQL 订单数据库，只有后端动手，不要注释，不要发送任何连接信息。", roster
    ).reviewers == [2]
    assert routing.quick("设计订单数据库，不用架构师复核", roster) is None
    assert routing.quick("设计订单数据库，不要包含真实密码", roster).primary == 3
    assert routing.quick("整理数据库设计，做成 PPT 并给我 Excel", roster) is None
    roster[1]["role"] = "前端架构师"
    assert routing.quick("帮我做订单数据库设计", roster) is None
