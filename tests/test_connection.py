"""Expose real delays and inherit local macOS proxies without touching global settings."""

import asyncio
from types import SimpleNamespace

import pytest

from swarm import codex
from tests.test_engine import create


def test_mac_proxy_is_only_a_fallback_for_loopback(monkeypatch):
    original = {"PATH": "bin", "HOME": "/test", "NO_PROXY": "internal"}
    monkeypatch.setattr(
        codex,
        "system_proxies",
        lambda: dict(http="http://127.0.0.1:7777", https="http://localhost:7777"),
    )
    env = codex.connection_env(original)
    assert (
        env["HTTP_PROXY"] == "http://127.0.0.1:7777"
        and env["HTTPS_PROXY"] == "http://localhost:7777"
    )
    assert "127.0.0.1" in env["NO_PROXY"] and "internal" in env["NO_PROXY"]
    assert "HTTP_PROXY" not in original
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "all_proxy"):
        explicit = original | {key: "http://localhost:1234"}
        assert codex.connection_env(explicit) == explicit


@pytest.mark.parametrize(
    "proxy",
    [
        "http://remote.test:8000",
        "http://user:pass@127.0.0.1:8000",
        "file:///a",
        "http://localhost:8000/path",
        "http://127.0.0.1:70000",
        "http://localhost:8080?token=hidden",
        "http://localhost:bad",
    ],
)
def test_ignore_remote_credentialed_or_malformed_system_proxy(proxy, monkeypatch):
    monkeypatch.setattr(codex, "system_proxies", lambda: {"https": proxy})
    assert codex.connection_env({}) == {}


async def test_retry_notice_is_sanitized_and_ends_on_progress():
    job = create(1)
    await job.prepare()
    job.client = SimpleNamespace(events=asyncio.Queue())
    m = job.rows[1]
    job.attach(m, "tid", "model")
    m["turn_id"] = "turn"

    async def send(event, turn="turn", **params):
        job.client.events.put_nowait((event, dict(threadId="tid", turnId=turn, **params)))
        await job.event()

    await send("error", "stale", willRetry=True, error={"message": "request_timeout secret"})
    assert m["detail"] == ""
    await send("error", willRetry=True, error={"message": "request_timeout secret"})
    assert "超时" in m["detail"] and "重试" in m["detail"] and "secret" not in str(m)
    assert job.store.rows[m["id"]]["detail"] == m["detail"]
    await send("item/agentMessage/delta", itemId="1", delta="已返回")
    assert m["content"] == "已返回" and not m["detail"]
    await send("error", willRetry=True, error={"message": "retrying stream and secret"})
    assert "重试" in m["detail"] and "secret" not in str(m)
    job.client.events.put_nowait(
        ("turn/completed", dict(threadId="tid", turn={"id": "turn", "status": "completed"}))
    )
    await job.event()
    assert not m["detail"] and m["status"] == "done"


@pytest.mark.parametrize("message", ["request_timeout", "connection timed out", "连接超时"])
def test_terminal_network_failure_is_actionable_and_redacted(message):
    from swarm.engine import failure

    detail = failure(codex.CodexError(message + " https://example.test?secret=hidden"))
    assert "超时" in detail and "网络" in detail and "hidden" not in detail
