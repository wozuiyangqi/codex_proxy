"""Authentication, cancellation and a full stored turn through the model tool path."""

import asyncio
import json
import socket
from uuid import uuid4

import pytest

from swarm import api, engine, screen, screen_pipe
from tests.test_features import HEADERS, OTHER, USER, send
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_screen import Host
from tests.test_supervision import Pair


def register(c, url, mode="auto", name="窗口助手"):
    return c.post(url + "/members", json=dict(name=name, role="测试", avatar=0, screen=mode))


def host_for(monkeypatch):
    host = Host()
    monkeypatch.setattr(api.store, "screen", screen.Hub(api.store, host))
    return host


def test_native_only_and_profile_never_starts_capture(web, monkeypatch):
    c, url = web
    assert c.get(url + "/screen").json() == {"available": False}
    assert c.post(url + "/screen", json={"member": 1, "mode": "auto"}).status_code == 409
    host = host_for(monkeypatch)
    mid = register(c, url, "read").json()["id"]
    assert not host.calls
    assert c.post(url + "/screen", json={"member": mid, "mode": "auto"}).status_code == 409
    assert (
        c.post(url + "/screen", json={"member": mid, "mode": "read", "pid": 1}).status_code == 422
    )
    state = c.post(url + "/screen", json={"member": mid, "mode": "read"}).raise_for_status().json()
    assert "id" in state and state["mode"] == "read" and not state["started"]
    assert c.get(url + "/screen/" + state["id"] + "/frame").status_code == 409
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    assert c.get(url + "/screen").status_code == 404
    foreign = c.post("/api/rooms", json={"name": "B"}).json()["id"]
    other = f"/api/rooms/{foreign}"
    assert register(c, other).status_code == 403
    assert c.get(other + "/screen").status_code == 403
    assert c.post(other + "/screen", json={"member": mid, "mode": "read"}).status_code == 403
    assert host.stops == [state["id"]]
    c.post("/api/auth/login", json=USER).raise_for_status()
    assert not c.get(url + "/screen").json().get("id")
    assert (
        c.post(
            url + "/messages",
            json=dict(mode="auto", request_id=str(uuid4()), text="查看", screen_id=state["id"]),
        ).status_code
        == 409
    )


def test_prepared_window_is_revoked_on_edit_delete_logout_and_stop(web, monkeypatch):
    c, url = web
    host = host_for(monkeypatch)
    mid = register(c, url).json()["id"]
    for action in ("edit", "logout", "stop", "delete"):
        state = (
            c.post(url + "/screen", json={"member": mid, "mode": "auto"}).raise_for_status().json()
        )
        key = state["id"]
        end = url + "/screen/" + key
        if action == "edit":
            c.put(
                url + f"/members/{mid}", json=dict(name="修改", role="QA", avatar=1, screen="auto")
            ).raise_for_status()
        elif action == "logout":
            c.post("/api/auth/logout").raise_for_status()
            c.post("/api/auth/login", json=USER).raise_for_status()
        elif action == "stop":
            c.delete(end).raise_for_status()
        else:
            c.delete(url + f"/members/{mid}").raise_for_status()
        assert host.stops[-1] == key and c.delete(end).status_code == 409
        assert not c.get(url + "/screen").json().get("id")


def test_assigned_member_only_shot_and_ordinary_control_never_persisted(web, monkeypatch):
    c, url = web
    host = host_for(monkeypatch)
    mid = register(c, url).json()["id"]
    other = register(c, url, name="未选中").json()["id"]
    client = Pair()

    async def turn(tid, prompt, effort=None, **kwargs):
        key = tid + "-turn"
        clicked = tid == "thread-1"
        result = client.tool(tid, key, "screen_view")

        def observed(f):
            if clicked and f.result()[2]:
                a = client.tool(tid, key, "screen_fill", ref=11, text="temporary-private-text")
                a.add_done_callback(
                    lambda x: client.say(tid, key, "完成" if x.result()[2] else "操作失败")
                )
            else:
                client.say(tid, key, "已拦截" if not f.result()[2] else "意外授权")

        result.add_done_callback(observed)
        return key

    client.turn = turn
    monkeypatch.setattr(engine, "Codex", lambda: client)
    state = c.post(url + "/screen", json={"member": mid, "mode": "auto"}).raise_for_status().json()
    base = dict(mode="parallel", request_id=str(uuid4()), text="识别窗口", screen_id=state["id"])
    assert c.post(url + "/messages", json=base | dict(members=[other])).status_code == 409
    messages = send(c, url, base | dict(members=[mid, other]))
    blob = json.dumps(messages)
    assert (
        "temporary-private-text" not in blob and state["id"] not in blob and "Test-only" not in blob
    )
    assert [m["content"] for m in messages[1:]] == ["完成", "已拦截"]
    assert len([op for op, _ in host.calls if op == "act"]) == 1
    assert host.stops == [state["id"]]
    assert (
        c.post(
            url + "/messages", json=base | dict(request_id=str(uuid4()), members=[mid])
        ).status_code
        == 409
    )


@pytest.mark.parametrize("action", ["allow", "deny", "stop", "cancel", "remove"])
def test_only_owner_can_act_on_one_time_confirmation_card(web, monkeypatch, action):
    c, url = web
    host = host_for(monkeypatch)
    mid = register(c, url).json()["id"]
    client = Pair()

    async def turn(tid, prompt, effort=None, **kwargs):
        tid2 = tid + "-turn"

        def viewed(f):
            assert f.result()[2]
            applied = client.tool(tid, tid2, "screen_fill", ref=11, text="拟填写的内容")

            def answered(f):
                if not f.cancelled():
                    client.say(tid, tid2, "已操作" if f.result()[2] else "未执行")

            applied.add_done_callback(answered)

        client.tool(tid, tid2, "screen_view").add_done_callback(viewed)
        return tid2

    client.turn = turn
    monkeypatch.setattr(engine, "Codex", lambda: client)
    state = c.post(url + "/screen", json=dict(member=mid, mode="confirm")).raise_for_status().json()
    lease = url + "/screen/" + state["id"]
    with c.websocket_connect(
        "ws://127.0.0.1:8080/ws",
        headers=HEADERS | {"Cookie": "swarm_session=" + c.cookies.get("swarm_session")},
    ) as ws:
        c.post(
            url + "/messages",
            json=dict(
                mode="auto", text="填入本轮测试内容", request_id=str(uuid4()), screen_id=state["id"]
            ),
        ).raise_for_status()
        decision = None
        while True:
            event = ws.receive_json()
            assert "拟填写的内容" not in json.dumps(event, ensure_ascii=False)
            if event["type"] == "busy" and not event["data"]:
                break
            if (
                decision
                or event["type"] != "message"
                or not any(step.get("awaiting_screen") for step in event["data"].get("steps", []))
            ):
                continue
            pending = c.get(url + "/screen").json()["pending"]
            assert pending["value"] == "拟填写的内容" and pending["rect"] == [10, 20, 92, 28]
            assert pending["token"] not in str(event)
            decision = lease + "/decision/" + pending["token"]
            frame = c.get(lease + "/frame").raise_for_status()
            assert (
                frame.headers["Cache-Control"] == "no-store"
                and frame.headers["content-type"] == "image/jpeg"
            )
            assert c.post(decision, json={"approve": True, "text": "修改"}).status_code == 422
            assert not any(op == "act" for op, _ in host.calls)
            if action == "stop":
                c.delete(lease).raise_for_status()
            elif action == "cancel":
                c.post(url + "/stop").raise_for_status()
            elif action == "remove":
                c.delete(url + f"/members/{mid}").raise_for_status()
            else:
                c.post(decision, json={"approve": action == "allow"}).raise_for_status()
            assert c.post(decision, json={"approve": True}).status_code == 409
        assert decision is not None
        c.post("/api/auth/logout").raise_for_status()
        assert ws.receive()["code"] == 4401
    c.post("/api/auth/login", json=USER).raise_for_status()
    assert host.stops == [state["id"]]
    assert sum(op == "act" for op, _ in host.calls) == int(action == "allow")
    rows = c.get(url).json()["messages"]
    assert "awaiting_screen" not in str(rows) and "拟填写的内容" not in str(rows)
    assert c.get(lease + "/frame").status_code == 409


@pytest.mark.parametrize("verdict", ["pass", "pause"])
def test_supervised_window_is_worker_only_and_review_does_not_include_text(
    web, monkeypatch, verdict
):
    c, url = web
    host = host_for(monkeypatch)
    lead = register(c, url, name="产品").json()["id"]
    worker = register(c, url, name="开发").json()["id"]
    text = "只给选中控件的内容"

    def work(client, tid, turn):
        def plan_done(f):
            assert f.result()[2]
            client.tool(tid, turn, "screen_view").add_done_callback(view_done)

        def view_done(f):
            assert f.result()[2]
            client.tool(tid, turn, "screen_fill", ref=11, text=text).add_done_callback(fill_done)

        def fill_done(f):
            if not f.cancelled() and f.result()[2]:
                client.say(tid, turn, "已完成。")

        client.tool(tid, turn, "progress", summary="我先核对窗口，再填写字段。").add_done_callback(
            plan_done
        )

    client = Pair(votes=[("pass", "按计划执行"), (verdict, "请再次核对")], plans=[work])
    monkeypatch.setattr(engine, "Codex", lambda: client)
    body = dict(mode="supervise", text="核对后填写", members=[lead, worker], supervisor_id=lead)
    wrong = c.post(url + "/screen", json=dict(member=lead, mode="auto")).raise_for_status().json()
    assert (
        c.post(
            url + "/messages", json=body | dict(request_id=str(uuid4()), screen_id=wrong["id"])
        ).status_code
        == 409
    )
    assert [op for op, _ in host.calls] == ["pick"]
    c.delete(url + "/screen/" + wrong["id"]).raise_for_status()
    selected = (
        c.post(url + "/screen", json=dict(member=worker, mode="auto")).raise_for_status().json()
    )
    messages = send(c, url, body | dict(request_id=str(uuid4()), screen_id=selected["id"]))
    assert not screen.TOOLS.intersection(t["name"] for t in client.threads[0].get("tools", ()))
    assert screen.TOOLS.issubset(t["name"] for t in client.threads[1]["tools"])
    assert any("填写窗口文本" in review for review in client.judgments)
    assert text not in str(client.judgments) + str(messages)
    assert sum(op == "act" for op, _ in host.calls) == int(verdict == "pass")
    assert host.stops == [wrong["id"], selected["id"]]


async def test_native_ipc_uses_only_a_stream_and_drops_late_replies():
    a, b = socket.socketpair()
    host = await screen_pipe.Host.connect(a)
    reader, writer = await asyncio.open_connection(sock=b)
    stopped = []
    host.on_stop = stopped.append
    try:
        task = asyncio.create_task(host.call("view", lease="one"))
        request = json.loads(await reader.readline())
        assert request["lease"] == "one"
        writer.write(b'{"seq":999,"result":{"app":"invalid"}}\n')
        writer.write(json.dumps({"seq": request["seq"], "result": {"app": "own"}}).encode() + b"\n")
        assert (await task) == {"app": "own"}
        writer.write(b'{"event":"stop","lease":"one"}\n')
        host.stop("two")
        assert json.loads(await reader.readline()) == {"seq": 0, "op": "stop", "lease": "two"}
        task = asyncio.create_task(host.call("view", lease="three"))
        await reader.readline()
        writer.close()
        with pytest.raises(ConnectionError):
            await task
        assert stopped == ["one", None] and not host.available
    finally:
        await host.close()
        writer.close()
