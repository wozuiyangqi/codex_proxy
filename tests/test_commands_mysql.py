"""End-to-end approval checks against a disposable *second* MySQL schema."""

import os
from uuid import uuid4

import pytest

from swarm import api, engine
from tests.mysql_sandbox import temporary_schema
from tests.test_features import HEADERS, USER
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql
from tests.test_supervision import Pair

pytestmark = pytest.mark.skipif(
    os.getenv("SWARM_MYSQL_TESTS") != "1", reason="opt-in throwaway schema"
)


@pytest.fixture
def schema():
    with temporary_schema() as target:
        yield target


class Operation(Pair):
    def __init__(self, tool, args):
        super().__init__()
        self.request = (tool, args)

    async def turn(self, tid, prompt, effort=None, *, output_schema=None):
        self.seq += 1
        turn = "turn-" + str(self.seq)
        name, args = self.request
        fut = self.tool(tid, turn, name, **args)
        fut.add_done_callback(lambda answer: self.say(tid, turn, answer.result()[0]))
        return turn


def test_one_shot_decisions_schema_conflicts_and_rollback_boundaries(
    schema, web, tmp_path, monkeypatch
):
    cfg, cur = schema
    c, url = web
    project = tmp_path / "sample"
    project.mkdir()
    path = project / "schema.sql"
    path.write_text("CREATE TABLE orders (id BIGINT PRIMARY KEY, amount DECIMAL(12,2) NOT NULL);")
    c.put(url + "/workspace", json=dict(path=str(project.resolve()))).raise_for_status()
    conn = c.put(url + "/database", json=cfg)
    conn.raise_for_status()
    assert "password" not in conn.json() and conn.json()["connected"]
    public = {k: cfg[k] for k in ("name", "port", "user")}
    person = dict(
        name="建表助手",
        role="后端",
        avatar=2,
        access="read",
        shell="confirm",
        database=public | dict(mode="confirm"),
    )
    mid = c.post(url + "/members", json=person).raise_for_status().json()["id"]
    assert c.get(url).json()["database"] == conn.json()
    rid = int(url.split("/")[-1])

    def run(sql=None, *, command=None, decision=None, at_wait=None):
        monkeypatch.setattr(
            engine,
            "Codex",
            lambda: (
                Operation("shell", dict(command=command))
                if command
                else Operation("database", dict(sql=sql))
            ),
        )
        handled = set()
        batch = str(uuid4())
        with c.websocket_connect(
            "ws://127.0.0.1:8080/ws",
            headers=HEADERS | {"Cookie": "swarm_session=" + c.cookies["swarm_session"]},
        ) as ws:
            c.post(
                url + "/messages",
                json={
                    "mode": "parallel",
                    "members": [mid],
                    "request_id": batch,
                    "text": "在授权测试库执行步骤",
                },
            ).raise_for_status()
            while True:
                f = ws.receive_json()
                if f["type"] == "busy" and not f["data"]:
                    break
                if f["type"] != "message":
                    continue
                for s in f["data"].get("steps", []):
                    token = s.get("command_request")
                    if not token or token in handled:
                        continue
                    handled.add(token)
                    assert s["preview"] and s["scope"] and s["impact"] and s["expires"]
                    if at_wait:
                        at_wait(s)
                    ticket = url + "/commands/" + token
                    if decision == "stop":
                        c.post(url + "/stop").raise_for_status()
                    elif decision != "disconnect":
                        assert isinstance(decision, bool)
                        assert c.post(ticket, json=dict(approve=1)).status_code == 422
                        c.post(ticket, json=dict(approve=decision)).raise_for_status()
                    assert c.post(ticket, json=dict(approve=True)).status_code == 409
            # Close from the server before TestClient cancels its WebSocket thread.
            c.portal.call(lambda: next(iter(api.accounts.subscribers)).put_nowait(1000))
            assert ws.receive()["code"] == 1000
        assert len(handled) == int(decision is not None)
        response = c.get(url).raise_for_status()
        if cfg["password"] in response.text:
            pytest.fail("Credential in room history")
        assert all(t not in response.text for t in handled)
        rows = [
            m for m in response.json()["messages"] if m["batch"] == batch and m["member"] == mid
        ]
        assert len(rows) == 1
        return rows[0]

    def empty(step=None):
        cur.execute("SHOW TABLES")
        assert not cur.fetchall()
        if step:
            assert "CREATE TABLE" in step["preview"] and step.get("source_path") == "schema.sql"

    def via_file(approve, inspect=empty):
        return run(command="mysql < schema.sql", decision=approve, at_wait=inspect)

    assert "未批准" in via_file(False)["content"]
    empty()
    via_file("stop")
    empty()
    original = path.read_text()
    assert "文件发生变化" in via_file(True, lambda s: path.write_text(original + "\n"))["content"]
    empty()
    command_reply = run(command="wc -l schema.sql", decision=True)["content"]
    assert "用户已批准本次操作" in command_reply and command_reply.rstrip().endswith("1")
    row = via_file(True)
    assert row["steps"][-1]["dispatched"] and "已执行一次" in row["content"]
    cur.execute("INSERT INTO orders VALUES (1,12.34)")
    assert "已存在" in run(original)["content"]
    sql = "ALTER TABLE orders ADD COLUMN note VARCHAR(80) NULL"

    def alter(s):
        cur.execute("ALTER TABLE orders ADD COLUMN other_id BIGINT NULL")

    assert "表结构发生变化" in run(sql, decision=True, at_wait=alter)["content"]
    cur.execute("SHOW COLUMNS FROM orders")
    assert [r[0] for r in cur.fetchall()] == ["id", "amount", "other_id"]
    assert "已执行一次" in run(sql, decision=True)["content"]
    assert (
        "已执行一次" in run("CREATE INDEX idx_amount ON orders(amount)", decision=True)["content"]
    )
    cur.execute("SELECT * FROM orders")
    assert tuple(map(str, cur.fetchone())) == ("1", "12.34", "None", "None")
    person["database"]["mode"] = "read"
    c.put(url + "/members/" + str(mid), json=person).raise_for_status()
    for sql, expected in (
        ("show tables", "orders"),
        ("show create table orders", "idx_amount"),
        ("show index from orders", "idx_amount"),
        ("desc orders", "note"),
        ("select count(*) from orders", "1"),
    ):
        assert expected in run(sql)["content"]
    assert "只读权限" in run("CREATE TABLE forbidden(id INT)")["content"]
    assert "只读权限" in run(command="mysql < schema.sql")["content"]
    assert run("DROP TABLE orders")["steps"][-1]["status"] == "failed"
    person["database"]["mode"] = "confirm"
    c.put(url + "/members/" + str(mid), json=person).raise_for_status()

    def disconnect(s):
        c.delete(url + "/database").raise_for_status()

    assert (
        "未批准"
        in run("CREATE TABLE hold(id INT)", decision="disconnect", at_wait=disconnect)["content"]
    )
    cur.execute("SHOW TABLES")
    assert cur.fetchall() == (("orders",),)
    c.put(url + "/database", json=cfg).raise_for_status()
    c.post("/api/auth/logout").raise_for_status()
    c.post("/api/auth/login", json=USER).raise_for_status()
    assert not c.get(url + "/database").json()["connected"] and rid not in api.store.database_links
