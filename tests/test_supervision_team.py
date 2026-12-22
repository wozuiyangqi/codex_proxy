"""Directed, independently interruptible supervision using deterministic Codex events."""

import asyncio
import json

import pytest

from swarm import engine, supervision
from tests.test_engine import create
from tests.test_supervision import Pair


class Team(Pair):
    def __init__(self):
        super().__init__()
        self.staff = {}
        self.work = {}
        self.calls = []
        self.waiting = {}
        self.ready = asyncio.Event()

    async def start(self, **opts):
        reply = await super().start(**opts)
        tid = reply["thread"]["id"]
        self.staff[tid] = opts["role"].split("昵称是")[1].split("，")[0]
        return reply

    def execute(self, name, tid, turn, attempt):
        self.tool(tid, turn, "progress", summary=name + "开始")
        self.say(tid, turn, name + "完成")

    def verdict(self, name, data):
        return "pass", "符合要求"

    def decide(self, tid, turn, decision, message):
        self.say(
            tid, turn, json.dumps(dict(decision=decision, message=message), ensure_ascii=False)
        )

    async def turn(self, tid, prompt, effort=None, *, output_schema=None):
        self.seq += 1
        turn = f"turn-{self.seq}"
        name = self.staff[tid]
        self.inputs.append((tid, prompt))
        if output_schema:
            data = json.loads(prompt.split("\n")[-1])
            self.calls.append((name, data))
            if v := self.verdict(name, data):
                self.decide(tid, turn, *v)
            else:
                self.waiting[name, data["执行人"]] = tid, turn
                self.paused.set()
        elif any(
            tag in self.threads[int(tid.split("-")[1]) - 1]["role"]
            for tag in ("实时监督模式的执行人", "编排模式的执行人")
        ):
            work = self.work.setdefault(name, [])
            work.append((tid, turn))
            self.execute(name, tid, turn, len(work))
        else:
            self.say(tid, turn, name + "请完成订单导出")
        return turn

    async def stop(self, tid, turn):
        await super().stop(tid, turn)
        self.visible.set()


def network(n=4, **fields):
    return [dict(supervisor=i, executor=j, **fields) for i in (1, 2) for j in range(3, n + 1)]


async def launch(monkeypatch, team, n=4, rules=None):
    monkeypatch.setattr(engine, "Codex", lambda: team)
    job = create(n, "supervise", limit=10)
    job.supervision.rules = network(n) if rules is None else rules

    def show(_, event):
        row = event["data"]
        if row["member"] == 4 and row["status"] == "done" and row["step"] in (5, 6):
            team.ready.set()

    job.send = show
    await job.prepare()
    job.task = asyncio.create_task(job.run(asyncio.Lock()))
    return job


async def test_interrupt_does_not_wait_for_other_votes_or_delay_other_worker(monkeypatch):
    class SlowQA(Team):
        def execute(self, name, tid, turn, attempt):
            if name == "user3" and attempt == 1:
                self.tool(tid, turn, "progress", summary="改做支付")
                self.tool(tid, turn, "write_file", path="late.txt", content="no")
            else:
                super().execute(name, tid, turn, attempt)

        def verdict(self, name, data):
            if data["公开内容"] == "改做支付":
                return ("correct", "不要支付") if name == "user1" else None
            return super().verdict(name, data)

    team = SlowQA()
    job = await launch(monkeypatch, team)
    try:
        await asyncio.wait_for(team.visible.wait(), 1)
        await asyncio.wait_for(team.paused.wait(), 1)
        await asyncio.wait_for(team.ready.wait(), 1)
        assert team.stops == team.work["user3"]
        assert not team.answers[1].result()[2]
        team.decide(*team.waiting["user2", "user3"], "pass", "可以继续")
        await asyncio.wait_for(job.task, 2)
        assert len(team.work["user3"]) == 2 and len(team.work["user4"]) == 1
        assert {(a, d["执行人"]) for a, d in team.calls} == {
            ("user1", "user3"),
            ("user2", "user3"),
            ("user1", "user4"),
            ("user2", "user4"),
        }
        assert all(row["status"] not in engine.LIVE for row in job.rows)
    finally:
        job.cancel()
        await job.task


async def test_ten_members_interleaved_and_mutual_reviews_are_finite(monkeypatch):
    team = Team()
    rules = network(10) + [dict(supervisor=3, executor=4), dict(supervisor=4, executor=3)]
    job = await launch(monkeypatch, team, 10, rules)
    await asyncio.wait_for(job.task, 3)
    assert len(team.calls) == 2 * len(rules)
    assert len(team.work) == 8 and len([r for r in job.rows if r["step"] == 4]) == 4
    assert all(r["status"] == "done" for r in job.rows)
    for r in job.rows:
        if r["step"] == 7:
            trace = r["steps"][0]
            assert (
                next(m for m in job.rows if m["id"] == trace["source"])["name"] == trace["executor"]
            )
            assert r["name"] != trace["executor"]


@pytest.mark.parametrize("policy", ["notify", "confirm", "block"])
async def test_per_edge_policy_and_stage(monkeypatch, policy):
    class Reject(Team):
        def verdict(self, name, data):
            if name == "user2" and data["执行人"] == "user3":
                return "correct", "请改正"
            return "pass", "通过"

    team = Reject()
    rules = network(stages=["progress"])
    rules[2].update(policy=policy, focus="接口格式")
    job = await launch(monkeypatch, team, rules=rules)
    await asyncio.wait_for(job.task, 2)
    assert all(d["阶段"] == "公开进度" for _, d in team.calls)
    assert any(d["监督重点"] == "接口格式" for _, d in team.calls)
    assert len(team.work["user3"]) == (3 if policy == "block" else 1)
    assert len(team.stops) == {"block": 3, "confirm": 1, "notify": 0}[policy]
    assert not set(team.work["user4"]).intersection(team.stops)


async def test_manual_stop_is_scoped_to_target(monkeypatch):
    class Slow(Team):
        def verdict(self, name, data):
            if data["执行人"] == "user3":
                return None
            return super().verdict(name, data)

    team = Slow()
    job = await launch(monkeypatch, team)
    await asyncio.wait_for(team.paused.wait(), 1)
    row = next(r for r in job.rows if r["step"] == 5 and r["member"] == 3)
    await job.remove(message=row["id"])
    await asyncio.wait_for(job.task, 2)
    assert row["status"] == "stopped" and len(team.work["user3"]) == 1
    assert all(m["status"] == "done" for m in job.rows if m["member"] == 4)
    assert not set(team.work["user4"]).intersection(team.stops)
    assert not any(m["status"] in engine.LIVE for m in job.rows)


@pytest.mark.parametrize(
    "rules",
    [
        [],
        network() + network()[:1],
        network() + [dict(supervisor=1, executor=1)],
        network()[:1],
        network() + [dict(supervisor=8, executor=4)],
        network(stages=[]),
        network(stages=["other"]),
        network(policy="allow"),
        network(code=True),
        network(focus="x" * 501),
    ],
)
async def test_bad_graph_rejected_before_execution(rules):
    job = create(4, "supervise")
    job.supervision.rules = rules
    with pytest.raises(ValueError):
        await job.prepare()
    assert not job.rows


async def test_conflicting_corrections_pause_only_affected_target(monkeypatch):
    class Conflict(Team):
        def verdict(self, name, data):
            if data["阶段"] == "合并纠偏":
                return "pause", "格式要求冲突"
            if data["执行人"] == "user3":
                return "correct", ("只用 CSV" if name == "user1" else "只用 JSON")
            return super().verdict(name, data)

    team = Conflict()
    job = await launch(monkeypatch, team)
    await asyncio.wait_for(job.task, 2)
    assert len(team.work["user3"]) == 1 and team.stops == team.work["user3"]
    assert any(m["content"] == "格式要求冲突" for m in job.rows)
    assert any(m["member"] == 4 and m["status"] == "done" for m in job.rows)


async def test_timeout_fails_closed_for_one_target(monkeypatch):
    class Slow(Team):
        def verdict(self, name, data):
            if name == "user2" and data["执行人"] == "user3":
                return None
            return super().verdict(name, data)

    monkeypatch.setattr(supervision, "REVIEW_TIMEOUT", 0.05)
    job = await launch(monkeypatch, Slow())
    await asyncio.wait_for(job.task, 2)
    assert any(m["member"] == 3 and m["status"] == "stopped" for m in job.rows)
    assert any(m["member"] == 4 and m["status"] == "done" for m in job.rows)


async def test_slow_advisory_holds_no_executor_slot(monkeypatch):
    class Slow(Team):
        def verdict(self, name, data):
            if data["执行人"] == "user3":
                return None
            return super().verdict(name, data)

    client = Slow()
    monkeypatch.setattr(engine, "Codex", lambda: client)
    job = create(4, "supervise", limit=1)
    job.supervision.rules = [
        dict(supervisor=1, executor=3, policy="notify", stages=["progress"]),
        dict(supervisor=2, executor=4, stages=["progress"]),
    ]

    def send(_, ev):
        m = ev["data"]
        if m["member"] == 4 and m["status"] == "done":
            client.ready.set()

    job.send = send
    await job.prepare()
    job.task = asyncio.create_task(job.run(asyncio.Lock()))
    try:
        await asyncio.wait_for(client.paused.wait(), 1)
        await asyncio.wait_for(client.ready.wait(), 0.4)
        advice = next(r for r in job.rows if r["step"] == 7 and r["member"] == 1)
        await job.remove(message=advice["id"])
        client.decide(*client.waiting["user1", "user3"], "correct", "只提醒")
        await asyncio.wait_for(job.task, 2)
        assert not client.stops and all(m["status"] == "done" for m in job.rows)
    finally:
        job.cancel()
        await job.task


async def test_each_side_of_a_mutual_link_has_independent_tool_permissions(monkeypatch):
    class Mutual(Team):
        async def turn(self, tid, prompt, effort=None, *, output_schema=None):
            if output_schema:
                self.tool(
                    tid, f"turn-{self.seq + 1}", "write_file", path="denied.txt", content="private"
                )
            return await super().turn(tid, prompt, effort, output_schema=output_schema)

    client = Mutual()
    monkeypatch.setattr(engine, "Codex", lambda: client)
    job = create(2, "supervise", limit=2)
    for p in job.people:
        p.update(access="develop", tests=True)
    job.supervision.rules = [dict(supervisor=1, executor=2), dict(supervisor=2, executor=1)]
    await job.prepare()
    await asyncio.wait_for(job.run(asyncio.Lock()), 2)
    assert len(client.work) == 2 and len(client.calls) == 4
    assert sum(f.result()[2] for f in client.answers) == 2
    for options in client.threads:
        tools = {t["name"] for t in options["tools"]}
        if "实时监督模式的执行人" in options["role"]:
            assert {"swarm_progress", "swarm_write_file", "swarm_run_check"} <= tools
        else:
            assert "swarm_read_file" in tools
            assert not tools.intersection({"swarm_write_file", "swarm_progress", "swarm_run_check"})
    assert "private" not in str(job.rows)


async def test_stop_one_reviewer_stops_only_their_assigned_targets(monkeypatch):
    class Held(Team):
        def verdict(self, name, data):
            return None if name == "user1" else super().verdict(name, data)

    team = Held()
    job = await launch(
        monkeypatch, team, rules=[dict(supervisor=1, executor=3), dict(supervisor=2, executor=4)]
    )
    await asyncio.wait_for(team.paused.wait(), 1)
    await job.remove(member=1)
    await asyncio.wait_for(job.task, 1)
    assert team.work["user3"][0] in team.stops
    assert team.work["user4"][0] not in team.stops
    assert any(m["status"] == "done" and m["member"] == 4 for m in job.rows)
    assert not any(m["status"] in engine.LIVE for m in job.rows)


async def test_test_results_are_checked_with_no_private_output(monkeypatch):
    from swarm.capabilities import Tools

    class Quality(Team):
        def execute(self, name, tid, turn, attempt):
            self.tool(tid, turn, "progress", summary="先跑测试")
            self.tool(tid, turn, "run_check", runner="compileall")
            self.say(tid, turn, "完成。")

        def verdict(self, name, data):
            if "未通过" in data["公开内容"]:
                return "pause", "测试失败，请确认"
            return "pass", "测试通过"

    async def fake_check(self, m, runner, step):
        ok = m["member"] == 4
        step.update(status="done" if ok else "failed", automatic=True, detail="已执行")
        return "PRIVATE_RAW_OUTPUT", None, ok

    monkeypatch.setattr(Tools, "run_check", fake_check)
    client = Quality()
    monkeypatch.setattr(engine, "Codex", lambda: client)
    job = create(4, "supervise", limit=2)
    for p in job.people[2:]:
        p["access"] = "develop"
    job.supervision.rules = network(stages=["test"])
    await job.prepare()
    await asyncio.wait_for(job.run(asyncio.Lock()), 2)
    assert client.stops == client.work["user3"]
    assert len(client.calls) == 4 and {data["阶段"] for _, data in client.calls} == {"测试结果"}
    assert "PRIVATE_RAW_OUTPUT" not in str(client.calls)
    assert [(r["member"], r["status"]) for r in job.rows if r["step"] == 5] == [
        (3, "stopped"),
        (4, "done"),
    ]
    paused = next(m for m in job.rows if m["member"] == 3)
    assert paused["steps"][-1]["detail"] == "已执行"
