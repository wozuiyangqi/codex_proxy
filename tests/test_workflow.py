"""A planned hand-off is visible immediately and also governs actual execution."""

import asyncio
from uuid import uuid4

import pytest

from swarm import engine
from tests.test_engine import create
from tests.test_features import OTHER, send
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_supervision_team import Team


async def workflow(team, monkeypatch, limit=3):
    monkeypatch.setattr(engine, "Codex", lambda: team)
    job = create(4, "workflow", limit=limit)
    job.supervision.rules = [dict(supervisor=1, executor=2)]
    job.dependencies = [dict(before=2, after=3)]
    job.store.uploads = "not-used"
    events = []
    job.send = lambda room, e: events.append(
        (e["data"]["name"], e["data"]["step"], e["data"]["status"])
    )
    await job.prepare()
    # In-memory tests here exercise dispatch, not database-backed report packaging.
    job.report = None
    return job, events


async def test_publishes_plan_at_enqueue_then_waits_for_review_and_passes_real_work(monkeypatch):
    class Pause(Team):
        def verdict(self, name, data):
            if data["阶段"] == "公开进度":
                return None
            return super().verdict(name, data)

    team = Pause()
    job, events = await workflow(team, monkeypatch)
    chain = job.rows[0]["report"]["chain"]
    assert chain["mode"] == "workflow" and chain["workers"] == [2, 3, 4]
    assert chain["dependencies"] == [dict(before=2, after=3)]
    assert chain["rules"][0]["supervisor"] == 1
    assert not team.threads
    job.task = asyncio.create_task(job.run(asyncio.Lock()))
    try:
        await asyncio.wait_for(team.paused.wait(), 2)
        assert "user3" not in team.work and "user4" in team.work
        team.decide(*team.waiting["user1", "user2"], "pass", "可交付")
        await asyncio.wait_for(job.task, 2)
        assert events.index(("总指挥", 8, "done")) < events.index(("user1", 4, "running"))
        assert events.index(("user2", 5, "done")) < events.index(("user3", 5, "running"))
        assert events.index(("user3", 5, "done")) < events.index(("总指挥", 3, "running"))
        assert len(team.work["user3"]) == 1
        assert any(
            team.staff[tid] == "user3" and "user2完成" in prompt for tid, prompt in team.inputs
        )
        assert not any("user2完成" in t["role"] for t in team.threads)
    finally:
        job.cancel()
        await job.task


async def test_blocked_work_skips_only_its_descendants_and_never_occupies_a_slot(monkeypatch):
    class Reject(Team):
        def verdict(self, name, data):
            return "pause", "需要用户确认"

    team = Reject()
    job, events = await workflow(team, monkeypatch, 1)
    await asyncio.wait_for(job.run(asyncio.Lock()), 2)
    assert "user3" not in team.work and ("user3", 5, "skipped") in events
    assert ("user4", 5, "done") in events
    assert all(row["status"] not in engine.LIVE for row in job.rows)


async def test_correction_does_not_release_dependents_early(monkeypatch):
    class Correction(Team):
        def verdict(self, name, data):
            if len(self.work["user2"]) == 1:
                return "correct", "切换到导出"
            return "pass", "通过"

    team = Correction()
    job, events = await workflow(team, monkeypatch)
    await asyncio.wait_for(job.run(asyncio.Lock()), 3)
    assert (
        events.index(("user2", 5, "stopped"))
        < events.index(("user2", 6, "done"))
        < events.index(("user3", 5, "running"))
    )


def test_dependency_cycles_and_unselected_members_rejected_before_launch(web, monkeypatch):
    c, url = web
    ids = [m["id"] for m in c.get(url).json()["members"]]
    one, two, three = ids
    edges = [dict(supervisor=one, executor=two)]

    def ask(deps, **opts):
        return (
            dict(
                request_id=str(uuid4()),
                members=ids,
                text="订单导出",
                mode="workflow",
                rules=edges,
                dependencies=[dict(before=a, after=b) for a, b in deps],
            )
            | opts
        )

    for bad in [
        ask([(two, two)]),
        ask([(two, three), (three, two)]),
        ask([(two, 99999)]),
        ask([(two, three), (two, three)]),
        ask([(two, three)], mode="parallel", rules=None),
    ]:
        assert c.post(url + "/messages", json=bad).status_code == 422
    assert not c.get(url).json()["messages"]
    monkeypatch.setattr(engine, "Codex", Team)
    rows = send(c, url, ask([(two, three)]))
    assert rows[0]["report"]["chain"]["dependencies"] == [dict(before=two, after=three)]
    assert rows[-1]["step"] == 3 and rows[-1]["status"] == "done"
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    assert c.get(url).status_code == 404


@pytest.mark.parametrize("mode", ["parallel", "review", "debate", "native", "supervise"])
async def test_each_mode_has_live_roster_before_any_answer(mode):
    job = create(2, mode)
    job.store.uploads = "not-used"
    emitted = []
    job.send = lambda _, event: emitted.append(event)
    await job.prepare()
    plan = emitted[0]["data"]["report"]["chain"]
    assert plan["mode"] == mode
    assert [item["id"] for item in plan["people"]] == [1, 2]
    assert not any(m["chunks"] for m in job.rows)
