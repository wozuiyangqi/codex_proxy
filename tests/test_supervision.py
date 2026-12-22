"""Deterministic supervision turns. No live account or private project needed."""

import asyncio
import json

import pytest

from swarm import api, engine
from tests.test_engine import create
from tests.test_features import OTHER
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_workspace_writes import group as group


class Pair:
    """A real event queue: executor keeps sending events while the PM is reviewing."""

    def __init__(self, votes=(), plans=()):
        self.events = asyncio.Queue()
        self.threads = []
        self.inputs = []
        self.judgments = []
        self.stops = []
        self.answers = []
        self.votes = list(votes)
        self.plans = list(plans)
        self.seq = 0
        self.visible = asyncio.Event()
        self.paused = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def start(self, **opts):
        self.threads.append(opts)
        return {"thread": {"id": "thread-" + str(len(self.threads))}, "model": "mock"}

    def say(self, tid, turn, text, phase="final_answer", *, finish=True):
        part = dict(id=turn + "-item", type="agentMessage", phase=phase)

        def send(event, **params):
            self.events.put_nowait((event, dict(threadId=tid, turnId=turn, **params)))

        send("item/started", item=part)
        send("item/agentMessage/delta", itemId=part["id"], delta=text)
        if finish:
            send("item/completed", item=part | dict(text=text))
            send("turn/completed", turn=dict(id=turn, status="completed"))

    def tool(self, tid, turn, name, **args):
        fut = asyncio.get_running_loop().create_future()
        self.answers.append(fut)
        self.events.put_nowait(
            (
                "swarm/tool",
                dict(
                    threadId=tid,
                    turnId=turn,
                    callId="call-" + str(len(self.answers)),
                    tool="swarm_" + name,
                    arguments=args,
                    reply=fut,
                ),
            )
        )
        return fut

    async def turn(self, tid, prompt, effort=None, *, output_schema=None):
        self.seq += 1
        turn = "turn-" + str(self.seq)
        self.inputs.append((tid, prompt))
        if output_schema:
            assert tid == "thread-1"
            self.judgments.append(prompt)
            self.visible.set()
            vote = self.votes.pop(0) if self.votes else ("pass", "符合方向")
            if vote == "wait":
                self.paused.set()
                return turn
            raw = (
                json.dumps(dict(decision=vote[0], message=vote[1]), ensure_ascii=False)
                if isinstance(vote, tuple)
                else vote
            )
            self.say(tid, turn, raw)
        elif tid == "thread-1":
            self.say(tid, turn, "只实现订单导出，不做支付。")
        elif self.plans:
            self.plans.pop(0)(self, tid, turn)
        else:
            self.say(tid, turn, "已按要求只导出订单。")
        return turn

    async def stop(self, tid, turn):
        self.stops.append((tid, turn))


async def launch(monkeypatch, pair):
    monkeypatch.setattr(engine, "Codex", lambda: pair)
    job = create(2, "supervise")
    job.people[0].update(access="auto", tests=True)
    job.people[1].update(access="auto")
    await job.prepare()
    job.task = asyncio.create_task(job.run(asyncio.Lock()))
    return job


async def test_interrupt_before_turn_completion_then_correct_in_new_thread(monkeypatch):
    def plan(pair, tid, turn):
        pair.events.put_nowait(
            ("item/reasoning/textDelta", dict(threadId=tid, turnId=turn, delta="SECRET_REASONING"))
        )
        pair.say(tid, turn, "我将新增支付和发票。\n\n", phase="commentary", finish=False)
        pair.tool(tid, turn, "write_file", path="late.txt", content="NO")

    pair = Pair([("correct", "去掉支付，聚焦订单导出。")], [plan])
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(job.task, 3)
    assert pair.stops == [("thread-2", "turn-2")]
    assert len(pair.threads) == 3 and len(pair.judgments) == 2
    assert "支付和发票" in pair.judgments[0]
    assert "SECRET_REASONING" not in str(pair.inputs) + str(job.rows)
    assert "去掉支付" in pair.inputs[3][1] + pair.threads[2]["role"]
    assert (await pair.answers[0])[2] is False
    supervisor_tools = {s["name"] for s in pair.threads[0].get("tools", ())}
    assert "swarm_read_lines" in supervisor_tools
    assert not supervisor_tools.intersection(
        {
            "swarm_write_file",
            "swarm_patch_file",
            "swarm_request_test",
            "swarm_run_check",
            "swarm_progress",
        }
    )
    assert "swarm_progress" in {s["name"] for s in pair.threads[1]["tools"]}
    assert [m["status"] for m in job.rows if m["member"] == 2] == ["stopped", "done"]
    assert any("去掉支付" in m["content"] for m in job.rows if m["member"] == 1)
    assert not any('{"decision"' in m["content"] for m in job.rows)
    assert not any(m["status"] in engine.LIVE for m in job.rows)


async def test_committed_short_progress_is_checked_without_waiting_for_final(monkeypatch):
    def plan(pair, tid, turn):
        pair.tool(tid, turn, "progress", summary="已确定只导出订单。")
        pair.say(tid, turn, "导出完成。")

    pair = Pair(plans=[plan])
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(job.task, 3)
    assert len(pair.judgments) == 2 and "只导出订单" in pair.judgments[0]
    assert (await pair.answers[0])[2] is True
    assert not pair.stops and all(m["status"] == "done" for m in job.rows)


@pytest.mark.parametrize(
    "bad",
    [
        "not-json",
        '{"decision":"pass","message":""}',
        '{"decision":"unexpected","message":"unsafe"}',
        ("pause", "请确认是否需要支付。"),
    ],
)
async def test_no_progress_continues_on_invalid_or_blocking_judgment(monkeypatch, bad):
    def plan(pair, tid, turn):
        pair.tool(tid, turn, "progress", summary="准备继续。")

    pair = Pair([bad], [plan])
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(job.task, 3)
    assert len(pair.stops) == 1 and not (await pair.answers[0])[2]
    assert len(pair.threads) == 2
    assert any(m["member"] == 2 and m["status"] == "stopped" for m in job.rows)


async def test_corrections_are_bounded(monkeypatch):
    pair = Pair([("correct", "改为导出")] * 5)
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(job.task, 3)
    assert len(pair.threads) == 4 and len(pair.judgments) == 3
    assert all(m["status"] == "stopped" for m in job.rows if m["member"] == 2)


async def test_stop_during_review_stops_both_members(monkeypatch):
    pair = Pair(["wait"])
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(pair.visible.wait(), 3)
    await job.remove(member=1)
    await asyncio.wait_for(job.task, 3)
    assert {tid for tid, _ in pair.stops} == {"thread-1", "thread-2"}
    assert not any(m["status"] in engine.LIVE for m in job.rows)


def request(group, ids, supervisor=None, **extra):
    from uuid import uuid4

    req = dict(text="制作导出功能", request_id=str(uuid4()), mode="supervise", members=ids)
    if supervisor is not None:
        req["supervisor_id"] = supervisor
    return group.client.post(group.url + "/messages", json=req | extra)


def test_api_only_accepts_two_current_distinct_members(group):
    group.add("none", "开发")
    group.add("none", "产品")
    a, b = group.ids
    for ids, lead in (([a], a), ([a, a], a), ([a, b], None), ([a, b], b + 1000), ([a, b, b], b)):
        assert request(group, ids, lead).status_code == 422
    assert request(group, [a, b + 1000], a).status_code == 409
    assert request(group, [a, b], a, mode="parallel").status_code == 422
    group.client.post("/api/auth/login", json=OTHER).raise_for_status()
    assert request(group, [a, b], b).status_code == 404


def test_supervised_write_is_stopped_before_publish_then_replaced(group, monkeypatch):
    group.add("auto", "开发")
    group.add("none", "产品")
    dev, pm = group.ids

    def bad(pair, tid, turn):
        pair.tool(tid, turn, "progress", summary="准备创建导出配置。")
        pair.tool(tid, turn, "write_file", path="payment.txt", content="INTERNAL_NOT_FOR_PM")

    def good(pair, tid, turn):
        pair.tool(tid, turn, "progress", summary="只新增导出配置。")
        pair.tool(tid, turn, "write_file", path="export.txt", content="csv")
        pair.say(tid, turn, "导出完成。")

    pair = Pair([("pass", "继续"), ("correct", "不能增加支付功能")], [bad, good])
    monkeypatch.setattr(engine, "Codex", lambda: pair)
    result = request(group, [dev, pm], pm, output="word")
    assert result.status_code == 200, result.text

    async def finish():
        if job := api.jobs.get(group.room):
            await asyncio.wait_for(job.task, 5)

    group.client.portal.call(finish)
    assert not (group.root / "payment.txt").exists()
    assert (group.root / "export.txt").read_text() == "csv"
    assert "payment.txt" in pair.judgments[1] and "INTERNAL_NOT_FOR_PM" not in str(pair.judgments)
    assert not pair.answers[1].result()[2]
    rows = group.client.get(group.url).json()["messages"]
    checks = [m for m in rows if m["step"] == 7]
    assert len(checks) == 5 and checks[1]["member"] == pm
    assert "不能增加支付" in checks[1]["content"]
    interrupted = next(m for m in rows if m["step"] == 5)
    assert (
        interrupted["steps"][-1].get("blocked") and "已拦截" in interrupted["steps"][-1]["detail"]
    )
    assert "INTERNAL_NOT_FOR_PM" not in str(rows)
    assert rows[0]["report"]["status"] == "ready"
    assert rows[0]["report"]["partial"] is False
    from io import BytesIO

    from docx import Document

    from swarm import reports

    batch = rows[0]["batch"]
    reports.output_path(api.store, group.room, batch).unlink()
    regenerated = group.client.get(group.url + "/reports/" + batch + ".docx")
    regenerated.raise_for_status()
    doc = "\n".join(p.text for p in Document(BytesIO(regenerated.content)).paragraphs)
    assert "不能增加支付" in doc and "导出完成" in doc and "符合方向" not in doc
    (record,) = group.history()
    assert record["path"] == "export.txt" and record["member_id"] == dev
    group.undo(record)
    assert not (group.root / "export.txt").exists()


async def test_short_commentary_is_reviewed_before_an_item_finishes(monkeypatch):
    def step(pair, tid, turn):
        pair.say(tid, turn, "开始加支付。", "commentary", finish=False)

    pair = Pair([("correct", "改做导出")], [step])
    job = await launch(monkeypatch, pair)
    try:
        await asyncio.wait_for(pair.visible.wait(), 0.3)
    finally:
        if not pair.visible.is_set():
            job.cancel()
        await job.task
    assert len(pair.judgments) == 2 and pair.stops == [("thread-2", "turn-2")]


async def test_long_stream_is_reviewed_once_per_piece_and_capped(monkeypatch):
    from swarm import supervision

    monkeypatch.setattr(supervision, "MAX_REVIEWS", 3)

    def step(pair, tid, turn):
        pair.say(tid, turn, "已找到订单。\n\n" + "导" * 310 + "。\n\n这是超限的尾段。")

    pair = Pair(plans=[step])
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(job.task, 3)
    assert len(pair.judgments) == 3
    checks = [m["steps"][0] for m in job.rows if m["step"] == 7]
    assert [s["detail"] for s in checks] == ["已找到订单。", "导" * 240, "导" * 70 + "。"]
    assert job.rows[2]["status"] == "stopped" and "3 次" in job.rows[2]["detail"]


async def test_expired_vote_interrupts_both_and_rejects_waiting_requests(monkeypatch):
    from swarm import supervision

    monkeypatch.setattr(supervision, "REVIEW_TIMEOUT", 0.05)

    def plan(pair, tid, turn):
        pair.tool(tid, turn, "progress", summary="拟创建目录。")
        pair.tool(tid, turn, "create_directory", path="exports")

    pair = Pair(["wait"], [plan])
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(job.task, 2)
    assert all(not f.result()[2] for f in pair.answers)
    assert {tid for tid, _ in pair.stops} == {"thread-1", "thread-2"}
    assert job.rows[-1]["status"] == "failed" and "超时" in job.rows[-1]["detail"]
    assert job.rows[2]["status"] == "stopped"


async def test_contradictory_votes_cannot_grant_access(monkeypatch):
    pair = Pair(['{"decision":"pause","decision":"pass","message":"不一致"}'])
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(job.task, 3)
    assert job.rows[2]["status"] == "stopped"


async def test_supervised_report_excludes_rejected_draft_and_repeated_passes(monkeypatch):
    import io

    from docx import Document

    from swarm import reports

    def draft(pair, tid, turn):
        pair.say(tid, turn, "旧草稿不应进入文档。")

    pair = Pair([("correct", "必须删掉支付"), ("pass", "核对通过，符合要求")], [draft])
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(job.task, 3)
    output = reports.decision(dict(output="word"), job.rows)
    assert not output["partial"] and output["replies"] == 2
    assert reports.decision(dict(output="word"), job.rows[:4])["partial"]
    text = "\n".join(p.text for p in Document(io.BytesIO(reports.render(job.rows))).paragraphs)
    assert "旧草稿" not in text and "核对通过" not in text
    assert "必须删掉支付" in text and "已按要求只导出" in text
    assert text.index("必须删掉支付") < text.index("已按要求只导出")


@pytest.mark.parametrize("approved", [True, False])
def test_manual_approval_waits_for_completed_supervised_attempt(group, monkeypatch, approved):
    group.add("none", "产品")
    group.add("propose", "开发")
    pm, dev = group.ids

    def plan(pair, tid, turn):
        pair.tool(tid, turn, "progress", summary="拟提交订单导出。")
        pair.tool(tid, turn, "propose_file", path="order.txt", content="ready")
        pair.say(tid, turn, "草稿已提交。")

    pair = Pair([("pass", "可以"), ("pass", "允许提交"), "wait"], [plan])
    monkeypatch.setattr(engine, "Codex", lambda: pair)
    request(group, [pm, dev], pm).raise_for_status()

    async def waiting():
        await asyncio.wait_for(pair.paused.wait(), 3)
        return next(m for m in api.jobs[group.room].rows if m["step"] == 5)["steps"][-1]["action"]

    key = group.client.portal.call(waiting)
    url = group.url + "/actions/" + key
    status = group.client.get(url).json()["status"]
    early = group.client.post(url, json={"approve": True})

    async def finish():
        job = api.jobs[group.room]
        if approved:
            pair.say("thread-1", "turn-5", '{"decision":"pass","message":"可以审阅"}')
        else:
            job.cancel()
        await asyncio.wait_for(job.task, 3)

    group.client.portal.call(finish)
    assert status == "reviewing" and early.status_code == 409
    assert not (group.root / "order.txt").exists()
    assert group.client.get(url).json()["status"] == ("pending" if approved else "expired")
    assert group.client.post(url, json={"approve": True}).status_code == (200 if approved else 409)
    assert (group.root / "order.txt").exists() == approved


async def test_clarification_from_pm_does_not_start_execution(monkeypatch):
    class Underspecified(Pair):
        async def turn(self, tid, prompt, effort=None, **kwargs):
            self.say(tid, "pm-question", "**需确认**，请指出导出字段。")
            return "pm-question"

    pair = Underspecified()
    job = await launch(monkeypatch, pair)
    await asyncio.wait_for(job.task, 3)
    assert len(pair.threads) == 1 and job.rows[1]["status"] == "done"
    assert "尚未启动" in job.rows[1]["detail"]


async def test_check_effort_respects_member_override_and_uses_low_for_unset_pm(monkeypatch):
    class Efforts(Pair):
        async def turn(self, tid, prompt, effort=None, **kwargs):
            self.calls.append(effort)
            return await super().turn(tid, prompt, effort, **kwargs)

    for override in ("", "medium"):
        pair = Efforts()
        pair.calls = []
        monkeypatch.setattr(engine, "Codex", lambda current=pair: current)
        job = create(2, "supervise")
        job.people[0]["effort"] = override
        job.people[1]["effort"] = "high"
        await job.prepare()
        await asyncio.wait_for(job.run(asyncio.Lock()), 3)
        assert pair.calls == [override or "low", "high", override or "low"]


PRIVATE_EDIT = [dict(line=1, old_text="PRIVATE_BEFORE", new_text="PRIVATE_AFTER")]


@pytest.mark.parametrize(
    ("access", "tool", "args", "summary"),
    [
        ("auto", "create_directory", dict(path="pay/new/"), "pay/new"),
        ("auto", "write_file", dict(path="pay/new.txt", content="PRIVATE"), "7 字节"),
        ("auto", "patch_file", dict(path="pay/index.txt", edits=PRIVATE_EDIT), "第 1 行"),
        ("propose", "propose_file", dict(path="pay/new.txt", content="PRIVATE"), "7 字节"),
        ("propose", "propose_patch", dict(path="pay/index.txt", edits=PRIVATE_EDIT), "第 1 行"),
        ("propose", "request_test", dict(runner="unittest"), "unittest"),
        ("develop", "run_check", dict(runner="compileall"), "compileall"),
    ],
)
async def test_every_side_effect_requires_a_checkpoint_and_an_operation_vote(
    monkeypatch, access, tool, args, summary
):
    from swarm.capabilities import Tools

    def worker(pair, tid, turn):
        pair.tool(tid, turn, tool, **args)
        pair.tool(tid, turn, "progress", summary="只做导出。")
        pair.tool(tid, turn, tool, **args)

    execute = Tools.execute

    async def guard(self, m, person, tool_name, *rest):
        assert tool_name == "swarm_progress", "operation ran before approval"
        return await execute(self, m, person, tool_name, *rest)

    pair = Pair([("pass", "继续"), ("pause", "需要用户确认")], [worker])
    monkeypatch.setattr(engine, "Codex", lambda: pair)
    monkeypatch.setattr(Tools, "execute", guard)
    job = create(2, "supervise")
    job.people[1].update(access=access, tests=access == "propose")
    await job.prepare()
    await asyncio.wait_for(job.run(asyncio.Lock()), 3)
    assert [a.result()[2] for a in pair.answers] == [False, True, False]
    assert "swarm_progress" in pair.answers[0].result()[0]
    assert len(pair.judgments) == 2 and summary in pair.judgments[1]
    assert "PRIVATE" not in str(pair.judgments) and "PRIVATE" not in str(job.rows)
    assert job.rows[2]["status"] == "stopped" and job.rows[-1]["steps"][0]["decision"] == "pause"


def test_correction_keeps_prior_approved_changes_and_forwards_only_paths(group, monkeypatch):
    group.add("none", "产品")
    group.add("auto", "研发")
    pm, dev = group.ids

    def plan(pair, tid, turn):
        pair.tool(tid, turn, "progress", summary="生成导出说明文件。")
        pair.tool(tid, turn, "write_file", path="export.txt", content="PRIVATE_CONTENT")
        pair.tool(tid, turn, "progress", summary="下一步加支付。")

    pair = Pair([("pass", "同意"), ("pass", "允许写入"), ("correct", "停止支付，确认导出")], [plan])
    monkeypatch.setattr(engine, "Codex", lambda: pair)
    request(group, [dev, pm], pm).raise_for_status()

    async def finish():
        if job := api.jobs.get(group.room):
            await asyncio.wait_for(job.task, 3)

    group.client.portal.call(finish)
    assert "export.txt" in pair.threads[2]["role"]
    assert "PRIVATE_CONTENT" not in str(pair.inputs) + str(pair.threads)
    assert (group.root / "export.txt").read_text() == "PRIVATE_CONTENT"
    (record,) = group.history()
    group.undo(record)
    assert not (group.root / "export.txt").exists()
