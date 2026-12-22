"""User and room scope, snapshots, code visibility and independent delivery."""

import asyncio
import io
from uuid import uuid4

import pytest
from docx import Document

from swarm import api, engine, reports
from tests.test_features import OTHER
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_supervision_team import Team, network
from tests.test_workspace_writes import group as group


@pytest.fixture
def team(group):
    for index, access in enumerate(["none", "read", "auto", "auto"]):
        group.add(access, f"user{index + 1}")
    group.rules = [
        dict(
            supervisor=s,
            executor=e,
            focus="核对字段" if s == group.ids[1] else "需求方向",
            code=s == group.ids[1],
        )
        for s in group.ids[:2]
        for e in group.ids[2:]
    ]
    group.settings = group.url + "/supervision"
    return group


def question(group, **overrides):
    return group.client.post(
        group.url + "/messages",
        json=dict(
            text="检查导出",
            request_id=str(uuid4()),
            members=group.ids,
            mode="supervise",
            rules=group.rules,
            output="word",
        )
        | overrides,
    )


def finish(group):
    async def wait():
        if job := api.jobs.get(group.room):
            await asyncio.wait_for(job.task, 5)

    group.client.portal.call(wait)
    return group.client.get(group.url).json()["messages"]


def test_supervision_is_scoped_versioned_and_removal_requires_review(team):
    c = team.client
    assert c.get(team.settings).json() == {"rules": [], "revision": 0, "needs_review": False}
    config = dict(rules=team.rules, revision=0)
    saved = c.put(team.settings, json=config)
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 1
    assert saved.json() == c.get(team.settings).json() == c.get(team.url).json()["supervision"]
    assert c.put(team.settings, json=config).status_code == 409
    assert question(team, supervision_revision=0).status_code == 409
    room = c.post("/api/rooms", json={"name": "另一个房间"}).json()["id"]
    url = f"/api/rooms/{room}/supervision"
    assert not c.get(url).json()["rules"]
    assert c.put(url, json=config).status_code == 422
    c.delete(team.url + "/members/" + str(team.ids[0])).raise_for_status()
    stale = c.get(team.settings).json()
    assert stale["needs_review"] and stale["revision"] == 2
    assert all(r["supervisor"] == team.ids[1] for r in stale["rules"])
    assert (
        question(
            team, rules=stale["rules"], members=team.ids[1:], supervision_revision=2
        ).status_code
        == 409
    )
    c.put(team.settings, json=dict(rules=[], revision=2)).raise_for_status()
    assert not c.get(team.settings).json()["rules"]
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    assert c.get(team.settings).status_code == 404
    assert c.put(team.settings, json=config).status_code == 404
    assert question(team).status_code == 404


def test_reject_bad_graphs_and_stale_authority(team):
    for extra in (
        {"rules": []},
        {"rules": team.rules + team.rules[:1]},
        {"rules": team.rules[:1]},
        {"mode": "parallel"},
        {"supervisor_id": team.ids[0]},
        {"members": team.ids + team.ids[:1]},
        {"rules": [r | {"code": True} for r in team.rules]},
        {"rules": [r | {"policy": "invalid"} for r in team.rules]},
        {"rules": [r | {"supervisor": r["executor"]} for r in team.rules]},
        {"rules": [r | {"executor": 99999} for r in team.rules]},
    ):
        assert question(team, **extra).status_code == 422
    assert not team.client.get(team.url).json()["messages"]


def test_code_evidence_is_private_and_failed_worker_only_marks_partial(team, monkeypatch):
    class Code(Team):
        def execute(self, name, tid, turn, attempt):
            self.tool(tid, turn, "progress", summary=name + "开始")
            self.tool(tid, turn, "write_file", path=name + ".py", content="PRIVATE_DIFF=42")
            self.say(tid, turn, "交付 " + name)

        def verdict(self, name, data):
            if data.get("待应用的代码差异") and data["执行人"] == "user3":
                return "pause", "请确认前端要求"
            return "pass", "符合要求"

    client = Code()
    monkeypatch.setattr(engine, "Codex", lambda: client)
    team.client.put(team.settings, json=dict(revision=0, rules=team.rules)).raise_for_status()
    response = question(team, supervision_revision=1)
    assert response.status_code == 200, response.text
    rows = finish(team)
    assert rows[0]["report"]["partial"] and rows[0]["report"]["status"] == "ready"
    assert not (team.root / "user3.py").exists()
    assert (team.root / "user4.py").read_text() == "PRIVATE_DIFF=42"
    assert "PRIVATE_DIFF" not in str(rows)
    diffs = [(name, d) for name, d in client.calls if "PRIVATE_DIFF" in str(d)]
    assert len(diffs) == 2 and all(name == "user2" for name, _ in diffs)
    assert len(team.history()) == 1
    assert len(client.stops) == 1 and client.stops == client.work["user3"]
    doc = "\n".join(p.text for p in Document(io.BytesIO(reports.render(rows))).paragraphs)
    assert "user2 → user3" in doc and "请确认前端要求" in doc and "PRIVATE_DIFF" not in doc
    assert "交付 user4" in doc and "交付 user3" not in doc
    team.undo(team.history()[0])


def test_full_10_members_can_submit_graph(group, monkeypatch):
    for i in range(10):
        group.add("none", f"user{i + 1}")
    group.rules = [
        r | dict(supervisor=group.ids[r["supervisor"] - 1], executor=group.ids[r["executor"] - 1])
        for r in network(10)
    ]
    client = Team()
    monkeypatch.setattr(engine, "Codex", lambda: client)
    question(group, limit=10).raise_for_status()
    rows = finish(group)
    assert len([r for r in rows if r["step"] == 7]) == 32
    assert len([r for r in rows if r["step"] == 5]) == 8
    assert not rows[0]["report"]["partial"]
    assert rows[0]["report"]["replies"] == 10


def test_advisory_diff_is_captured_before_publish_even_for_delayed_reviewer(team, monkeypatch):
    class Preview(Team):
        def execute(self, name, tid, turn, attempt):
            self.tool(tid, turn, "progress", summary="准备交付")
            self.tool(tid, turn, "write_file", path=name + ".txt", content="NEW_BODY")
            self.say(tid, turn, "交付完成。")

        async def start(self, **opts):
            if "你已发布监督方向" in opts["role"]:
                await asyncio.sleep(0.1)
            return await super().start(**opts)

    client = Preview()
    monkeypatch.setattr(engine, "Codex", lambda: client)
    qa, one, two = team.ids[1:]
    rules = [
        dict(supervisor=qa, executor=dev, stages=["write"], code=True, policy="notify")
        for dev in [one, two]
    ]
    question(team, members=[qa, one, two], rules=rules).raise_for_status()
    rows = finish(team)
    assert len(team.history()) == 2
    assert len(client.calls) == 2 and all(
        "NEW_BODY" in d.get("待应用的代码差异", "") for _, d in client.calls
    )
    assert all(r["status"] == "done" for r in rows)
    assert "NEW_BODY" not in str(rows)
