"""Temporary single-window access. No macOS permission, real screen or cloud is used here."""

import asyncio
import base64
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from swarm import api, capabilities, screen
from swarm.auth import Session
from swarm.db import OWNER, now

JPEG = b"\xff\xd8" + b"Test-only-window" + b"\xff\xd9"


class Host:
    available = True

    def __init__(self):
        self.calls = []
        self.stops = []
        self.rev = 0

    def stop(self, lease):
        self.stops.append(lease)

    async def call(self, op, **data):
        self.calls.append((op, data))
        if op == "pick":
            return {"app": "测试窗口"}
        if op == "view":
            self.rev += 1
            return dict(
                image=base64.b64encode(JPEG).decode(),
                width=600,
                height=300,
                controls=[
                    dict(
                        ref=self.rev * 10 + i,
                        kind=kind,
                        label=label,
                        confirm=confirm,
                        rect=[10, 20, 92, 28],
                    )
                    for i, (kind, label, confirm) in enumerate(
                        [
                            ("click", "预览", False),
                            ("fill", "项目名", False),
                            ("fill", "已有内容", True),
                            ("click", "确认付款", False),
                            ("scroll", "滚动区", False),
                        ]
                    )
                ],
            )
        return {"ok": True, "ack": True}


async def setup(mode="auto", seconds=0):
    host = Host()
    p = dict(id=7, name="阿梨", screen=mode)
    session = Session(OWNER, "test", now() + 3600000, "owner-one")

    async def all(sql, params):
        return [{"config": json.dumps(p)}]

    store = SimpleNamespace(all=all)
    hub = screen.Hub(store, host)
    store.screen = hub
    state = await hub.choose(4, session, p, mode, seconds)
    job = SimpleNamespace(
        room=4,
        people=[p],
        session_id=session.digest,
        owner_id=OWNER,
        batch=str(uuid4()),
        mode="parallel",
        stopping=False,
        ignored=set(),
        store=store,
        tools=None,
        supervision=None,
    )

    async def flush(*_):
        pass

    job.flush = flush
    lease = await hub.attach(job, state["id"])
    m = dict(member=p["id"], id=31, status="running", step=1, steps=[])
    return host, hub, job, m, lease, p, session


async def execute(lease, m, tool, **args):
    step = dict(time=now(), status="running")
    m["steps"].append(step)
    return await lease.execute(
        m, "swarm_screen_" + tool, args, step, asyncio.get_running_loop().create_future()
    )


def test_tools_are_absent_until_one_round_is_explicitly_bound():
    for permanent in ("none", "read", "confirm", "auto"):
        p = dict(screen=permanent)
        assert not (set(capabilities.allowed(p, [])) & screen.TOOLS)
        assert "swarm_screen_" not in capabilities.directions(p, [])
    assert set(capabilities.allowed({"_screen": "read"}, [])) == {"swarm_screen_view"}
    assert set(capabilities.allowed({"_screen": "auto"}, [])) == screen.TOOLS
    confirm = capabilities.directions({"_screen": "confirm"}, [])
    assert "调用工具" in confirm and "确认卡" in confirm and "不要用聊天" in confirm
    with pytest.raises(ValidationError):
        api.Person(name="A", avatar=0, role="B", screen="full")
    with pytest.raises(ValidationError):
        api.Person(name="A", avatar=0, role="B", _screen="auto")
    for invalid in (2, False, 0.0, 60.0, "0"):
        with pytest.raises(ValidationError):
            screen.Selection(member=1, mode="auto", seconds=invalid)
    assert screen.Selection(member=1, mode="auto").seconds == 0


async def test_confirmation_only_for_visible_control_not_invalid_pixel_region():
    host, hub, job, m, lease, p, session = await setup()
    actual = host.call

    async def cropped(op, **kwargs):
        result = await actual(op, **kwargs)
        result["controls"][0]["rect"] = [0, 0, 0, 2]
        result["controls"][1]["rect"] = [590, 20, 90, 20]
        result["controls"][2]["rect"] = [280, 290, 80, 35]
        return result

    host.call = cropped
    await execute(lease, m, "view")
    assert list(lease.controls) == [14]
    lease.close()


async def test_task_lease_renews_stall_guard_only_on_successful_screen_step():
    host, hub, job, m, lease, p, session = await setup()
    progress = []
    job.screen_progress = lambda: progress.append(True)
    await execute(lease, m, "view")
    assert len(progress) == 1
    with pytest.raises(ValueError):
        await execute(lease, m, "click", ref=12)
    assert len(progress) == 1
    lease.close()


async def test_watchdog_does_not_change_a_timed_grant_or_revoked_access():
    from swarm.engine import Batch

    host, hub, job, m, lease, p, session = await setup()
    extensions = []
    job.screen_timer = SimpleNamespace(expired=lambda: False, reschedule=extensions.append)
    Batch.screen_progress(job)
    assert len(extensions) == 1
    assert 599 < extensions[0] - asyncio.get_running_loop().time() <= 600
    lease.seconds = 60
    Batch.screen_progress(job)
    lease.seconds = 0
    lease.close()
    Batch.screen_progress(job)
    assert len(extensions) == 1


@pytest.mark.parametrize("seconds", [0, 60, 180, 300])
async def test_time_limits_reach_the_selected_boundary_and_never_cross_sessions(
    monkeypatch, seconds
):
    host, hub, job, m, lease, p, session = await setup("auto", seconds)
    clock = now()
    end = lease.expires if seconds else session.expires
    assert end and end > clock
    monkeypatch.setattr(screen, "now", lambda: end - 1)
    assert lease.live()
    await execute(lease, m, "view")
    if not seconds:
        assert end - clock > 300_000 and lease.expires is None
    monkeypatch.setattr(screen, "now", lambda: end)
    with pytest.raises(ValueError, match="已停止或过期"):
        await execute(lease, m, "click", ref=10)
    assert host.stops == [lease.id] and not any(op == "act" for op, _ in host.calls)


async def test_explicit_member_one_round_one_window_and_no_time_renewal():
    host, hub, job, m, lease, p, session = await setup()
    assert p["_screen"] == "auto" and job.window_share is lease
    assert hub.state(4, session)["expires"] is None
    assert "id" not in hub.state(5, session)
    assert "id" not in hub.state(4, Session(OWNER, "test", session.expires, "other"))
    with pytest.raises(ValueError):
        await hub.attach(job, lease.id)
    with pytest.raises(ValueError):
        await hub.choose(4, session, p, "read", 60)
    for extra in ({"member": 8}, {"step": 3}, {"step": 4}, {"step": 7}, {"status": "stopped"}):
        with pytest.raises(ValueError):
            await execute(lease, m | extra, "view")
    assert not any(op == "view" for op, _ in host.calls)
    text, image, ok = await execute(lease, m, "view")
    assert ok and base64.b64decode(image) == JPEG and "项目名" in text
    assert "确认付款" not in text and hub.state(4, session)["reads"] == 1
    assert lease.frame() == JPEG
    await execute(lease, m, "click", ref=10)
    with pytest.raises(ValueError):
        await execute(lease, m, "click", ref=10)
    await execute(lease, m, "view")
    await execute(lease, m, "fill", ref=21, text="普通内容")
    await execute(lease, m, "view")
    await execute(lease, m, "scroll", ref=34, direction="down")
    assert hub.state(4, session)["actions"] == 3
    assert "普通内容" not in str(m) and "普通内容" not in str(hub.state(4, session))
    assert [a["kind"] for op, a in host.calls if op == "act"] == ["click", "fill", "scroll"]
    lease.close()
    assert host.stops == [lease.id] and not hub.state(4, session).get("id")
    with pytest.raises(ValueError):
        lease.frame()
    with pytest.raises(ValueError):
        await execute(lease, m, "view")


@pytest.mark.parametrize("mode", ["read", "confirm", "auto"])
async def test_deny_wrong_action_stale_and_sensitive_targets(mode):
    host, hub, job, m, lease, p, session = await setup(mode, 60)
    assert 0 < hub.state(4, session)["expires"] - now() <= 60000
    await execute(lease, m, "view")
    for op, args in (
        ("click", {"ref": 13}),
        ("click", {"ref": 11}),
        ("click", {"ref": -1}),
        ("fill", {"ref": 11, "text": "\n"}),
        ("fill", {"ref": 11, "text": "a" * 601}),
        ("fill", {"ref": 11, "text": "S\u202eS"}),
        ("scroll", {"ref": 14, "direction": "left"}),
        ("click", {"ref": True}),
    ):
        with pytest.raises(ValueError):
            await execute(lease, m, op, **args)
    if mode == "read":
        with pytest.raises(ValueError):
            await execute(lease, m, "click", ref=10)
    await execute(lease, m, "view")
    with pytest.raises(ValueError):
        await execute(lease, m, "click", ref=10)
    assert not any(op == "act" for op, _ in host.calls)
    lease.close()


@pytest.mark.parametrize("mode,ref", [("confirm", 11), ("auto", 12)])
@pytest.mark.parametrize("result", ["approve", "deny", "stop", "native", "revoke", "expired"])
async def test_pending_only_for_current_login_single_use_and_cancel(mode, ref, result):
    host, hub, job, m, lease, p, session = await setup(mode)
    await execute(lease, m, "view")
    shown = asyncio.Event()

    async def flush(*_):
        shown.set()

    job.flush = flush
    task = asyncio.create_task(execute(lease, m, "fill", ref=ref, text="预览只在本次可见"))
    await asyncio.wait_for(shown.wait(), 1)
    pending = hub.state(4, session)["pending"]
    token = pending["token"]
    assert "预览只在本次可见" in str(pending)
    assert "预览只在本次可见" not in str(m) and token not in str(m)
    assert not hub.state(4, Session(OWNER, "test", session.expires, "other")).get("pending")
    assert not any(op == "act" for op, _ in host.calls)
    if result == "stop":
        lease.close()
    elif result == "native":
        host.on_stop(lease.id)
    elif result == "revoke":
        p["screen"] = "none"
        lease.decide(token, True)
    elif result == "expired":
        lease.expires = now() - 1
        with pytest.raises(ValueError):
            lease.decide(token, True)
    else:
        lease.decide(token, result == "approve")
    if result == "approve":
        await task
    else:
        with pytest.raises(ValueError):
            await task
    with pytest.raises(ValueError):
        lease.decide(token, True)
    assert len([op for op, _ in host.calls if op == "act"]) == int(result == "approve")
    assert not hub.state(4, session).get("pending")
    lease.close()


async def test_stop_during_observation_discards_late_image():
    host, hub, job, m, lease, p, session = await setup()
    real = host.call

    async def delayed(op, **kwargs):
        host.on_stop(lease.id)
        return await real(op, **kwargs)

    host.call = delayed
    with pytest.raises(ValueError):
        await execute(lease, m, "view")
    assert not hub.state(4, session).get("id")
    with pytest.raises(ValueError):
        lease.frame()


async def test_unconfirmed_click_is_never_repeated_even_if_control_ref_changes():
    host, hub, job, m, lease, p, session = await setup()
    actual = host.call

    async def unconfirmed(op, **kwargs):
        result = await actual(op, **kwargs)
        return {"ack": False} if op == "act" else result

    host.call = unconfirmed
    await execute(lease, m, "view")
    result, _, ok = await execute(lease, m, "click", ref=10)
    assert not ok and "核对" in result
    answer, _, _ = await execute(lease, m, "view")
    assert "预览" not in answer
    with pytest.raises(ValueError):
        await execute(lease, m, "click", ref=20)
    assert sum(op == "act" for op, _ in host.calls) == 1
    assert m["steps"][1]["status"] == "failed"
    assert m["steps"][1]["screen_uncertain"] is True
    lease.close()


async def test_stale_controls_do_not_report_a_sent_action_and_timeout_revokes():
    host, hub, job, m, lease, p, session = await setup()
    await execute(lease, m, "view")
    with pytest.raises(ValueError):
        await execute(lease, m, "click", ref=99)
    assert not m["steps"][-1].get("screen_uncertain")

    async def timeout(*args, **kwargs):
        raise TimeoutError

    host.call = timeout
    with pytest.raises(ValueError, match="核对"):
        await execute(lease, m, "click", ref=10)
    assert m["steps"][-1]["screen_uncertain"]
    assert host.stops == [lease.id] and hub.current is None
