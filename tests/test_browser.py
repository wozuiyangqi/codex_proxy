"""Grants are positive, exact-origin allowlists and are checked before every action."""

import pytest
from pydantic import ValidationError

from swarm import api, capabilities


def member(**browser):
    return api.Person(name="小陈", role="测试", avatar=0, browser=browser).model_dump()


def test_default_has_no_browser_and_grants_are_independent_of_project():
    no_browser = dict(name="小金", access="develop", role="工程", avatar=0)
    assert not any(k.startswith("swarm_browser") for k in capabilities.allowed(no_browser, []))
    reader = member(mode="read", sites=["https://EXAMPLE.org/"])
    assert reader["browser"]["sites"] == ["https://example.org"]
    names = capabilities.allowed(reader, [])
    assert "swarm_browser_open" in names and "swarm_browser_read" in names
    assert "swarm_browser_click" not in names and "swarm_write_file" not in names
    writer = member(mode="confirm", sites=["https://demo.example"])
    assert "swarm_browser_click" in capabilities.allowed(writer, [])
    assert "swarm_browser_fill" in capabilities.allowed(writer, [])
    assert "swarm_browser_screenshot" in capabilities.allowed(reader, [])


@pytest.mark.parametrize(
    "site",
    [
        "https://*",
        "https://*.example.org",
        "https://example.org/a",
        "http://169.254.169.254",
        "http://10.1.2.3",
        "http://localhost",
        "http://127.1:8000",
        "file:///tmp/a",
        "https://user:pass@example.org",
        "http://[::1]",
        "http://localhost:22",
        "https://example.org?query",
        "https://example.org\\@else.example",
        "http://2130706433:8080",
    ],
)
def test_invalid_grant_rejected(site):
    with pytest.raises(ValidationError):
        member(mode="read", sites=[site])


def test_auto_requires_an_explicit_set_and_site():
    with pytest.raises(ValidationError):
        member(mode="auto", sites=["https://example.org"])
    with pytest.raises(ValidationError):
        member(mode="auto", sites=[], actions=["fill"])
    with pytest.raises(ValidationError):
        member(mode="auto", sites=["https://example.org"], actions=["pay"])
    auto = member(mode="auto", sites=["https://example.org"], actions=["click"])
    assert auto["browser"]["actions"] == ["click"]


def test_read_scope_and_action_policy():
    from swarm.browser import Grant, access_url, permit

    grant = Grant(mode="auto", sites=["https://example.org"], actions=["click"])
    assert access_url(grant, "https://example.org/search?q=ok") == "https://example.org"
    for invalid in (
        "file:///etc",
        "https://example.org:8443",
        "http://example.org",
        "https://example.org.bad",
        "https://example.org@bad.com",
        "https://example.org\\@bad.com",
        "https://bad.com@EXAMPLE.ORG",
    ):
        with pytest.raises(ValueError):
            access_url(grant, invalid)
    assert permit(grant, "click", "更多信息") == "auto"
    assert permit(grant, "submit", "提交测试") == "confirm"
    for label in ("删除账户", "支付订单", "Transfer funds", "确认购买", "Delete account"):
        with pytest.raises(ValueError):
            permit(grant, "click", label)
    with pytest.raises(ValueError):
        permit(Grant(mode="read", sites=grant.sites), "click", "查看")


async def test_resolved_private_addresses_fail_closed(monkeypatch):
    import asyncio
    import socket

    from swarm.browser import safe_address

    async def private(*_, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.0.12", 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", private)
    with pytest.raises(ValueError):
        await safe_address("public.example", 443)
    assert await safe_address("127.0.0.1", 8000) == "127.0.0.1"


async def test_one_time_review_rechecks_live_member_authority():
    import asyncio
    from types import SimpleNamespace

    from swarm import browser

    seen = []

    async def flush(m, force):
        seen.append(m["steps"][0].copy())

    job = SimpleNamespace(stopping=False, ignored=set(), flush=flush)
    session = browser.Sessions(job)
    step = dict(status="running")
    m = dict(id=3, member=9, status="running", steps=[step])
    task = asyncio.create_task(session.confirm(m, step, "提交登记", None))
    await asyncio.sleep(0)
    token = seen[0]["browser_request"]
    with pytest.raises(ValueError):
        await session.decide("unknown", "approve")
    await session.decide(token, "approve")
    await task
    with pytest.raises(ValueError):
        await session.decide(token, "approve")
    task = asyncio.create_task(session.confirm(m, step, "提交登记", None))
    await asyncio.sleep(0)
    session.cancel(m)
    with pytest.raises(ValueError):
        await task
    assert not session.pending


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/order?action=delete",
        "https://example.org/%E6%94%AF%E4%BB%98",
        "https://example.org/r?mode=%2564elete",
        "https://example.org/#/checkout",
    ],
)
def test_sensitive_destinations_are_checked_before_open_and_interaction(url):
    from swarm.browser import risk_target

    assert risk_target(url)
    assert not risk_target("https://example.org/help?item=3")
