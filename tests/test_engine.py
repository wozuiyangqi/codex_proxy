"""Offline regression tests. No OpenAI calls and no connection to a database."""

import asyncio
from types import SimpleNamespace

import pytest

from swarm import engine
from swarm.engine import Batch, Stream, history_text
from swarm.probe import summary


class Memory:
    def __init__(self):
        self.rows = {}

    async def insert(self, items):
        for row in items:
            row["id"] = len(self.rows) + 1
            self.rows[row["id"]] = row.copy()

    async def save(self, m):
        self.rows[m["id"]] = m.copy()


def create(n=3, mode="parallel", limit=3):
    people = [dict(name=f"user{i}", id=i, role="test", avatar=0) for i in range(1, n + 1)]
    return Batch(Memory(), lambda *_: None, 1, mode, "问题", people, "", limit)


def test_separate_items_and_drop_late_deltas():
    s = Stream()
    m = {"chunks": 0}
    assert s.apply(
        m, "item/started", {"item": {"type": "agentMessage", "id": "a", "phase": "commentary"}}
    )
    s.apply(m, "item/agentMessage/delta", {"itemId": "a", "delta": "thinking"})
    assert m["content"] == "" and m["detail"] == "thinking"
    s.apply(m, "item/agentMessage/delta", {"itemId": "b", "delta": "hel"})
    s.apply(m, "item/completed", {"item": {"type": "agentMessage", "id": "b", "text": "hello"}})
    s.apply(m, "item/agentMessage/delta", {"itemId": "b", "delta": "lo"})
    assert m["content"] == "hello"
    assert not s.apply(m, "item/reasoning/textDelta", {"delta": "private"})


def test_context_excludes_partial_failed_and_outdated():
    rows = [dict(name="A", role="test", content=str(i) + "_x", status="done") for i in range(6)]
    rows[-1]["status"] = "failed"
    rows[-2]["status"] = "running"
    history = history_text(rows, 65)
    assert (
        "3_x" in history and "4_x" not in history and "5_x" not in history and "1_x" not in history
    )


async def test_long_member_list_fits_mysql():
    job = create(50)
    for p in job.people:
        p["name"] = "甲" * 30 + str(p["id"])
    await job.prepare()
    assert len(job.rows[0]["detail"]) <= 320


async def test_native_routing_interleaving_and_duplicate_spawn():
    job = create(0, "native")
    await job.prepare()
    job.client = SimpleNamespace(events=asyncio.Queue())
    job.attach(job.root, "parent", "my-model")

    async def feed(event, tid, **kwargs):
        job.client.events.put_nowait((event, dict(threadId=tid, **kwargs)))
        await job.event()

    for name in list(engine.EXPERTS)[: job.native_count]:
        item = dict(
            type="subAgentActivity", agentPath="/root/" + name, kind="started", agentThreadId=name
        )
        await feed("item/started", "parent", item=item)
        await feed("item/completed", "parent", item=item)
        await feed("turn/started", name, turn={"id": name})
    for key in ("design", "review", "action", "action", "review", "design"):
        await feed("item/agentMessage/delta", key, turnId=key, itemId="same", delta=key)
    for key in list(engine.EXPERTS)[: job.native_count]:
        await feed("item/agentMessage/delta", key, turnId="wrong", itemId="same", delta="leak")
        await feed("turn/completed", key, turn={"id": key, "status": "completed"})
        await feed("item/agentMessage/delta", key, turnId=key, itemId="same", delta="late")
        assert job.by_thread[key]["content"] == key * 2
        assert job.by_thread[key]["status"] == "done"
    assert len(job.rows) == 5


async def test_stopped_member_ignores_later_output_while_others_finish():
    job = create(2)
    await job.prepare()
    stopped = []

    async def stop(tid, turn):
        stopped.append((tid, turn))

    job.client = SimpleNamespace(events=asyncio.Queue(), stop=stop)
    for m in job.rows[1:]:
        job.attach(m, m["name"], "test")
        m["turn_id"] = "turn"
    await job.remove(member=1)
    assert stopped == [("user1", "turn")]
    for name in ["user1", "user2"]:
        job.client.events.put_nowait(
            (
                "item/agentMessage/delta",
                dict(threadId=name, turnId="turn", itemId="m", delta="value"),
            )
        )
    while not job.client.events.empty():
        await job.event()
    assert job.rows[1]["status"] == "stopped" and not job.rows[1]["content"]
    assert job.rows[2]["content"] == "value"


class FakeCodex:
    def __init__(self):
        self.events = asyncio.Queue()
        self.start_roles = []
        self.inputs = []
        self.active = set()
        self.max_active = 0

    async def start(self, **params):
        self.start_roles.append(params["role"])
        return dict(thread={"id": str(len(self.start_roles))}, model="demo")

    async def turn(self, tid, prompt, effort=None):
        self.inputs.append(prompt)
        self.active.add(tid)
        self.max_active = max(self.max_active, len(self.active))
        self.events.put_nowait(
            (
                "item/agentMessage/delta",
                dict(threadId=tid, turnId=tid, itemId="i", delta="answer_" + tid),
            )
        )
        self.events.put_nowait(
            ("turn/completed", dict(threadId=tid, turn={"id": tid, "status": "completed"}))
        )
        return tid


@pytest.mark.parametrize(("mode", "num"), [("parallel", 5), ("review", 11), ("debate", 11)])
async def test_bounded_concurrency_frozen_first_round_and_summary(mode, num):
    job = create(5, mode, limit=2)
    await job.prepare()
    job.client = client = FakeCodex()
    end = job.end

    async def finish(m, *args):
        client.active.discard(m["thread_id"])
        await end(m, *args)

    job.end = finish
    await job.execute()
    assert client.max_active == 2
    assert len(client.inputs) == num
    assert len(set(client.inputs[:5])) == 1
    assert all(m["status"] == "done" for m in job.rows)
    if mode != "parallel":
        assert "answer_5" in client.inputs[5] and "answer_6" not in client.inputs[9]
        assert "answer_10" in client.inputs[-1]
    if mode == "debate":
        assert "正方" in client.start_roles[0] and "反方" in client.start_roles[1]


async def test_remove_before_second_round_does_not_call_deleted_member():
    job = create(3, "review")
    await job.prepare()
    job.client = FakeCodex()
    await job.remove(member=2)
    await job.execute()
    assert not any(m["step"] == 2 and m["member"] == 2 for m in job.rows)
    assert len(job.client.inputs) == 5


async def test_call_limit_halts_queue(monkeypatch):
    class Limited(FakeCodex):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def turn(self, *args):
            raise engine.CodexError("rate limit exceeded")

    client = Limited()
    monkeypatch.setattr(engine, "Codex", lambda: client)
    job = create(3, limit=1)
    await job.prepare()
    await job.run(asyncio.Lock())
    assert len(client.start_roles) == 1
    assert all(m["status"] == "failed" and "用量" in m["detail"] for m in job.rows[1:])


async def test_queue_cancelled_before_worker_start():
    job = create()
    await job.prepare()
    job.task = asyncio.create_task(job.run(asyncio.Lock()))
    job.cancel()
    await asyncio.gather(job.task, return_exceptions=True)
    assert all(m["status"] == "stopped" for m in job.rows[1:])


def test_probe_rejects_mismatched_turn_or_nonconcurrent():
    records = {
        k: dict(
            started=0,
            finished=10,
            parent="root",
            turn=k,
            status="completed",
            items={k: dict(id=k, final=f"[{k}]", chunks=[[1, "[", k], [2, k + "]", k]])},
        )
        for k in "ABC"
    }
    assert summary(records, "root", True)["passed"]
    records["C"]["started"] = 11
    assert not summary(records, "root", True)["passed"]
    records["C"]["started"] = 1
    records["B"]["items"]["B"]["chunks"][0][2] = "A"
    assert not summary(records, "root", True)["passed"]


async def test_named_native_agent_is_bound_by_path_not_spawn_order():
    job = create(3, "native")
    for p in job.people:
        p["prompt"] = "test"
    await job.prepare()
    job.attach(job.root, "root", "m")
    await job.child(
        dict(
            type="subAgentActivity",
            kind="started",
            agentPath="/root/member_3",
            agentThreadId="test",
        )
    )
    assert job.by_thread["test"]["member"] == 3
    assert job.by_thread["test"]["name"] == "user3"
    with pytest.raises(engine.CodexError, match="路径"):
        await job.child(
            dict(
                type="subAgentActivity",
                kind="started",
                agentPath="/root/other",
                agentThreadId="unknown",
            )
        )
    with pytest.raises(engine.CodexError, match="路径"):
        await job.child(
            dict(
                type="subAgentActivity",
                kind="started",
                agentPath="/root/member_3",
                agentThreadId="duplicate",
            )
        )


@pytest.mark.parametrize("count", [1, 3, 5, 10])
async def test_native_count_and_routing(count):
    job = Batch(Memory(), lambda *_: None, 3, "native", "测试", [], "", native_count=count)
    await job.prepare()
    job.attach(job.root, "root", "model")
    assert job.rows[0]["detail"] == f"{count} 位临时子代理"
    prompt = engine.native_prompt("", "问题", {}, count)
    keys = list(engine.EXPERTS)[:count]
    assert all(f'"{key}"' in prompt for key in keys)
    assert all(f'"{key}"' not in prompt for key in list(engine.EXPERTS)[count:])
    for path in reversed(keys):
        await job.child(
            dict(
                type="subAgentActivity",
                agentPath="/root/" + path,
                kind="started",
                agentThreadId=path,
            )
        )
        assert job.by_thread[path]["name"] == engine.EXPERTS[path][0]
    assert job.root["detail"] == f"已派生 {count}/{count} 位子代理"
    with pytest.raises(engine.CodexError, match="上限"):
        await job.child(
            dict(
                type="subAgentActivity",
                agentPath="/root/unexpected",
                kind="started",
                agentThreadId="extra",
            )
        )
    assert len(job.rows) == count + 2


async def test_ten_named_members_override_default():
    job = create(10, "native")
    assert job.native_count == 10
    await job.prepare()
    job.attach(job.root, "root", "model")
    for i in range(10, 0, -1):
        await job.child(
            dict(
                type="subAgentActivity",
                kind="started",
                agentPath=f"/root/member_{i}",
                agentThreadId=str(i),
            )
        )
        assert job.by_thread[str(i)]["member"] == i
        assert job.by_thread[str(i)]["name"] == f"user{i}"
    assert len({m["member"] for m in job.rows[2:]}) == 10


async def test_replay_real_ten_when_available(monkeypatch):
    import json

    from tests.replay import CAPTURE, Replay

    if not CAPTURE.is_file():
        pytest.skip("run the opt-in 10-agent long probe first")
    trace = json.loads(CAPTURE.read_text())
    parent = next(iter(trace.values()))["parent"]
    stats = summary(trace, parent, True, 10)
    assert stats["streams_verified"] and stats["peak_streams"] == 10
    assert stats["all_streams_in_same_second"] > 0
    monkeypatch.setattr(engine, "Codex", Replay)
    job = Batch(Memory(), lambda *_: None, 1, "native", "回放", [], "", native_count=10)
    await job.prepare()
    await asyncio.wait_for(job.run(asyncio.Lock()), timeout=10)
    assert job.root["detail"] == "子代理完成 10/10"
    assert len(job.store.rows) == 12
    for source in stats["agents"]:
        m = job.by_thread[source["thread"]]
        assert job.store.rows[m["id"]]["content"] == source["text"]
        assert m["turn_id"] == source["turn"] and m["status"] == "done"
        assert m["chunks"] == source["deltas"]


@pytest.mark.parametrize("access", ["auto", "read", "propose"])
async def test_native_auto_grant_only_covers_project_writes(access, monkeypatch, tmp_path):
    from swarm.capabilities import Bridge
    from swarm.codex import Codex

    job = create(1, "native")
    job.people[0]["access"] = access
    await job.prepare()
    client = Codex()
    client.work = SimpleNamespace(name=str(tmp_path))
    captured = {}

    async def open_bridge(bridge):
        bridge.url = "http://127.0.0.1:12345/local-test"
        captured["annotations"] = {k["name"]: k["annotations"] for k in bridge.tools}
        return bridge

    async def close_bridge(*args):
        pass

    async def rpc(method, params):
        if method == "config/read":
            return {"config": {"mcp_servers": {"external": {}}}}
        assert method == "thread/start"
        captured.update(params)
        return {"modelProvider": "openai"}

    monkeypatch.setattr(Bridge, "__aenter__", open_bridge)
    monkeypatch.setattr(Bridge, "__aexit__", close_bridge)
    monkeypatch.setattr(client, "rpc", rpc)
    async with job.tools.connect(client):
        await client.start(native=True)
    servers = captured["config"]["mcp_servers"]
    assert servers["external"] == {"enabled": False}
    assert captured["approvalPolicy"] == "never" and captured["sandbox"] == "read-only"
    if access == "auto":
        assert servers["swarm"].get("tools") == {
            name: {"approval_mode": "approve"}
            for name in ("swarm_write_file", "swarm_create_directory", "swarm_patch_file")
        }
        assert captured["annotations"]["swarm_patch_file"]["destructiveHint"]
        assert not captured["annotations"]["swarm_patch_file"]["readOnlyHint"]
        assert captured["annotations"]["swarm_write_file"]["destructiveHint"]
        assert not captured["annotations"]["swarm_write_file"]["readOnlyHint"]
    else:
        assert "tools" not in servers["swarm"]
        assert "swarm_write_file" not in captured["annotations"]
        assert "swarm_patch_file" not in captured["annotations"]


async def test_pre_dispatch_tool_failure_has_a_visible_receipt():
    job = create(1)
    await job.prepare()
    job.client = SimpleNamespace(events=asyncio.Queue())
    job.attach(job.rows[1], "child", "test")
    item = dict(
        type="mcpToolCall", id="a", server="swarm", tool="swarm_write_file", status="failed"
    )
    job.client.events.put_nowait(("item/completed", dict(threadId="child", item=item)))
    await job.event()
    (step,) = job.rows[1]["steps"]
    assert step["status"] == step["receipt"] == "failed"
    assert "未收到" in step["detail"] and "change" not in step
