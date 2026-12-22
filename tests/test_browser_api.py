"""Browser controls and history live inside authenticated room boundaries."""

from types import SimpleNamespace
from uuid import uuid4

from swarm import api, db
from tests.test_features import OTHER, send
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401


def test_browser_receipts_are_bound_to_room_and_expire(web):
    c, url = web
    room = int(url.split("/")[-1])
    a = c.get(url).json()["members"][0]["id"]
    rows = send(c, url, dict(request_id=str(uuid4()), text="一次读取", members=[a]))
    mid = rows[1]["id"]
    key = uuid4().hex
    token = uuid4().hex
    trace = dict(
        tool="swarm_browser_screenshot", kind="tool", title="截屏", status="done", shot=key
    )
    c.portal.call(
        api.store.execute,
        "REPLACE INTO swarm_traces(msg,steps) VALUES(%s,%s)",
        (mid, db.encode([trace])),
    )
    folder = api.store.private / "browser-shots"
    folder.mkdir(exist_ok=True)
    (folder / key).write_bytes(b"\xff\xd8stored")
    (folder / token).write_bytes(b"unrelated")
    shots = url + "/browser/shots/"
    live = url + f"/browser/live/{mid}"
    answer = url + "/browser/" + token
    assert c.get(shots + key).content == b"\xff\xd8stored"
    assert c.get(shots + token).status_code == 404
    assert c.get(live).status_code == 409
    calls = []

    class Browser:
        async def decide(self, key, value):
            if key != token or calls:
                raise ValueError("expired")
            calls.append(value)

        async def shot(self, message):
            if message != mid:
                raise ValueError("unknown")
            return b"\xff\xd8live"

    api.jobs[room] = SimpleNamespace(tools=SimpleNamespace(browser=Browser()))
    try:
        assert c.get(live).content == b"\xff\xd8live"
        assert c.post(answer, json={"decision": "always"}).status_code == 422
        assert c.post(answer, json={"decision": "approve"}).status_code == 200
        assert c.post(answer, json={"decision": "approve"}).status_code == 409
        c.post("/api/auth/login", json=OTHER).raise_for_status()
        assert c.post(answer, json={"decision": "approve"}).status_code == 404
        assert c.get(shots + key).status_code == 404
        assert c.get(live).status_code == 404
        assert calls == ["approve"]
    finally:
        del api.jobs[room]


def test_browser_must_not_target_the_running_gptbot_service(web):
    c, url = web
    for host in ("localhost", "127.0.0.1"):
        member = dict(
            name="验收员",
            avatar=1,
            role="检查",
            browser=dict(mode="read", sites=[f"http://{host}:8080"]),
        )
        result = c.post(url + "/members", json=member)
        assert result.status_code == 422 and "GPTBot" in result.text
