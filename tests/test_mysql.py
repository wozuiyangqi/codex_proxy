"""Opt-in: exercise real MySQL tables in random throwaway schemas, never the working db."""

import os
import secrets
import stat
from uuid import uuid4

import pytest
from starlette.websockets import WebSocketDisconnect

from swarm import api, db, migration
from swarm.auth import COOKIE
from swarm.migration import MYSQL_TABLES

pytestmark = pytest.mark.skipif(
    os.getenv("SWARM_MYSQL_TESTS") != "1", reason="set SWARM_MYSQL_TESTS=1 for local MySQL checks"
)

HOST = "http://127.0.0.1:8080"
HEADERS = {"X-Swarm-Local": "1", "Origin": HOST}
OWNER = {"username": "测试管理员", "password": secrets.token_urlsafe(16)}
OTHER = {"username": "second", "password": secrets.token_urlsafe(16)}


@pytest.fixture
def mysql(monkeypatch, tmp_path):
    import pymysql
    from pymysql.constants import CLIENT

    schema = "swarm_check_" + uuid4().hex
    monkeypatch.setenv("SWARM_STORAGE", "mysql")
    monkeypatch.setenv("MYSQL_DATABASE", schema)
    _, opts = db.settings()
    opts["cursorclass"] = pymysql.cursors.DictCursor
    monkeypatch.setattr(db, "ROOT", tmp_path)
    for key, opt in (
        ("USER", "user"),
        ("HOST", "host"),
        ("PORT", "port"),
        ("PASSWORD", "password"),
    ):
        monkeypatch.setenv("MYSQL_" + key, str(opts[opt]))
    api.accounts.failures.clear()
    with pymysql.connect(**opts, client_flag=CLIENT.MULTI_STATEMENTS) as conn, conn.cursor() as cur:
        cur.execute(f"CREATE DATABASE `{schema}` CHARACTER SET utf8mb4")
        try:
            cur.execute(f"USE `{schema}`")
            yield cur
        finally:
            assert schema.startswith("swarm_check_")
            cur.execute(f"DROP DATABASE `{schema}`")


def client():
    from fastapi.testclient import TestClient

    return TestClient(api.app, base_url=HOST, headers=HEADERS)


def setup(c):
    status = c.get("/api/auth/status").json()
    assert status["user"] is None and status["setup"]
    assert db.ROOT / status["setup_path"] == api.store.setup_path
    path = api.store.setup_path
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    data = OWNER | {"code": path.read_text().strip()}
    assert c.post("/api/auth/setup", json=OWNER | {"code": "not-valid"}).status_code == 403
    res = c.post("/api/auth/setup", json=data)
    assert res.status_code == 200 and res.json()["owner"]
    assert "httponly" in res.headers["set-cookie"].lower()
    assert "samesite=strict" in res.headers["set-cookie"].lower()
    assert not path.exists()
    assert c.post("/api/auth/setup", json=data).status_code == 409
    return c.cookies.get(COOKIE)


def check_snapshot(mysql, *, started=True):
    if migration.CLEAN_INSTALL:
        rooms, members, messages = (7, 58, 0) if started else (0, 0, 0)
    else:
        rooms, members, messages = 10, 67, 16
    for table, expected in (
        ("users", 1),
        ("sessions", 0),
        ("rooms", rooms),
        ("members", members),
        ("messages", messages),
    ):
        mysql.execute(f"SELECT COUNT(*) AS n FROM `{table}`")
        assert mysql.fetchone()["n"] == expected, table
    mysql.execute("SELECT COALESCE(SUM(LENGTH(content)), 0) AS bytes FROM messages")
    assert mysql.fetchone()["bytes"] == (0 if migration.CLEAN_INSTALL else 11647)
    mysql.execute("SELECT username,password_hash FROM users WHERE id=1")
    assert mysql.fetchone() == {"username": "owner", "password_hash": None}


def test_mysql_init_file(mysql):
    sql = migration.INIT_SQL
    assert sql.is_file()
    mysql.execute(sql.read_text(encoding="utf-8"))
    while mysql.nextset():
        pass
    check_snapshot(mysql, started=False)
    with client() as c:
        assert c.get("/api/auth/status").json()["setup"]
    check_snapshot(mysql)


def test_empty_mysql_loads_snapshot_once(mysql):
    with client():
        check_snapshot(mysql)
        mysql.execute("UPDATE rooms SET name='保留修改' WHERE id=1")
        mysql.execute("DELETE FROM members WHERE id=1")
    with client():
        mysql.execute("SELECT name FROM rooms WHERE id=1")
        assert mysql.fetchone()["name"] == "保留修改"
        mysql.execute("SELECT COUNT(*) AS n FROM members")
        assert mysql.fetchone()["n"] == (57 if migration.CLEAN_INSTALL else 66)


def test_failed_seed_preserves_empty_ddl_then_retries(mysql, monkeypatch):
    import pymysql

    with monkeypatch.context() as patch:
        patch.setattr(
            migration, "INITIAL_ROWS", [*migration.INITIAL_ROWS, migration.INITIAL_ROWS[0]]
        )
        with pytest.raises(pymysql.IntegrityError), client():
            pytest.fail("duplicate seed was accepted")
    for table in ("users", "rooms", "members", "messages"):
        mysql.execute(f"SELECT COUNT(*) AS n FROM `{table}`")
        assert mysql.fetchone()["n"] == 0
    with client():
        check_snapshot(mysql)


def test_existing_history_and_restarts(mysql):
    mysql.execute(
        "CREATE TABLE rooms(id INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,"
        "name VARCHAR(64) NOT NULL, updated BIGINT NOT NULL) ENGINE=InnoDB"
    )
    for name in ("members", "messages"):
        mysql.execute(MYSQL_TABLES[name])
    mysql.execute("INSERT INTO rooms(name,updated) VALUES ('private',200)")
    mysql.execute(
        "INSERT INTO members(id,room,name,role,avatar,prompt) VALUES(1,1,'甲','测试',0,'仅自己可见')"
    )
    mysql.execute(
        "INSERT INTO messages(room,batch,step,member,name,role,avatar,content,status,created)"
        " VALUES(1,'previous',1,1,'甲','测试',0,'proprietary','running',100)"
    )
    with client() as c:
        code = api.store.setup_path.read_text()
        assert c.get("/api/rooms").status_code == 401
        (backup,) = list((api.store.setup_path.parent / "backups").glob("*.sql"))
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600 and "proprietary" in backup.read_text()
    with client() as c:
        assert code == api.store.setup_path.read_text()
        setup(c)
        assert len(c.get("/api/rooms").json()) == 8
        room = c.get("/api/rooms/1").json()
        assert room["members"][0]["prompt"] == "仅自己可见"
        assert room["messages"][0]["content"] == "proprietary"
        assert room["messages"][0]["status"] == "stopped"
        assert c.post("/api/auth/create", json=OTHER).status_code == 200
    with client() as c:
        assert not api.store.setup_path.exists()
        assert c.post("/api/auth/login", json=OTHER).status_code == 200
        assert len(c.get("/api/rooms").json()) == 7
        assert c.get("/api/rooms/1").status_code == 404
        assert c.post("/api/auth/login", json=OWNER).status_code == 200
        assert len(c.get("/api/rooms").json()) == 8
        assert len(list(backup.parent.glob("*.sql"))) == 1
    mysql.execute("SELECT COUNT(*) n FROM rooms WHERE owner_id IS NULL")
    assert mysql.fetchone()["n"] == 0


def test_private_rooms_and_streams(mysql):
    with client() as c:
        for path in (
            "/api/rooms",
            "/api/rooms/1",
            "/api/rooms/1/history?before=90",
            "/api/scenarios",
            "/api/account",
        ):
            assert c.get(path).status_code == 401
        with (
            pytest.raises(WebSocketDisconnect),
            c.websocket_connect("ws://127.0.0.1:8080/ws", headers=HEADERS),
        ):
            pytest.fail("anonymous connection")
        first = setup(c)
        scenarios = c.get("/api/scenarios").json()
        assert len(scenarios) == 7
        rooms = c.get("/api/rooms").json()
        assert {r["scenario"] for r in rooms if r["scenario"]} == {s["key"] for s in scenarios}
        ceo = next(r for r in rooms if r["scenario"] == "ceo")
        assert ceo["size"] == 10
        rid = ceo["id"]
        base = f"/api/rooms/{rid}"
        member = c.get(base).json()["members"][0]
        assert c.post("/api/auth/create", json=OTHER).status_code == 200
        assert c.post("/api/auth/create", json=OTHER).status_code == 409
        with c.websocket_connect(
            "ws://127.0.0.1:8080/ws", headers=HEADERS | {"Cookie": f"{COOKIE}={first}"}
        ) as a:
            c.cookies.clear()
            assert c.post("/api/auth/login", json=OTHER).status_code == 200
            assert c.post("/api/auth/create", json=OWNER).status_code == 403
            second = c.cookies.get(COOKIE)
            assert first != second
            assert c.get("/api/rooms", headers={"X-Swarm-User": "1"}).status_code == 401
            theirs = c.get("/api/rooms").json()
            assert not {r["id"] for r in rooms} & {r["id"] for r in theirs}
            data = {"name": "other", "role": "other", "avatar": 0}
            members = base + "/members"
            message = {
                "request_id": str(uuid4()),
                "mode": "native",
                "text": "hi",
                "native_count": 10,
            }
            for method, path, body in [
                ("GET", base, None),
                ("GET", base + "/history?before=21", None),
                ("PUT", base, {"name": "rename"}),
                ("POST", members, data),
                ("PUT", members + "/" + str(member["id"]), data),
                ("DELETE", members + "/" + str(member["id"]), None),
                ("POST", base + "/messages", message),
                ("POST", base + "/stop?message=1", None),
            ]:
                assert c.request(method, path, json=body).status_code == 404, path
            own_base = "/api/rooms/" + str(theirs[0]["id"])
            assert (
                c.post(
                    own_base + "/messages", json=message | {"members": [member["id"]]}
                ).status_code
                == 409
            )
            assert (
                c.post(own_base + "/messages", json=message | {"native_count": 11}).status_code
                == 422
            )
            with c.websocket_connect(
                "ws://127.0.0.1:8080/ws", headers=HEADERS | {"Cookie": f"{COOKIE}={second}"}
            ) as b:
                c.cookies.clear()
                c.cookies.set(COOKIE, first)
                private = c.post("/api/rooms", json={"name": "only one", "scenario": "qa"}).json()[
                    "id"
                ]
                assert a.receive_json() == {"room": private, "type": "rooms"}
                assert len(c.get("/api/rooms/" + str(private)).json()["members"]) == 8
                c.cookies.clear()
                c.cookies.set(COOKIE, second)
                other = c.post("/api/rooms", json={"name": "only two", "seed": False}).json()["id"]
                assert b.receive_json() == {"room": other, "type": "rooms"}
                assert c.post("/api/auth/logout").status_code == 200
                assert b.receive()["code"] == 4401
            c.cookies.clear()
            c.cookies.set(COOKIE, second)
            assert c.get("/api/rooms").status_code == 401
            c.cookies.clear()
            c.cookies.set(COOKIE, first)
            assert c.put(base, json={"name": "updated"}).status_code == 200
            assert a.receive_json() == {"room": rid, "type": "rooms"}
            c.cookies.clear()
            assert c.post("/api/auth/login", json=OWNER).status_code == 200
            new_pass = secrets.token_urlsafe(20)
            assert (
                c.post(
                    "/api/auth/password", json={"previous": OWNER["password"], "password": new_pass}
                ).status_code
                == 200
            )
            assert a.receive()["code"] == 4401
            assert c.post("/api/auth/login", json=OWNER).status_code == 401
            assert c.post("/api/auth/login", json=OWNER | {"password": new_pass}).status_code == 200
            mysql.execute("SELECT password_hash FROM users WHERE id=1")
            assert mysql.fetchone()["password_hash"].startswith("$argon2id$")
            mysql.execute("UPDATE sessions SET expires=0")
            assert c.get("/api/rooms").status_code == 401


def test_upgrade_resumes_after_partial_ddl(mysql):
    mysql.execute(MYSQL_TABLES["users"])
    mysql.execute("INSERT INTO users(id,username,created) VALUES (1,'owner',0),(2,'other',0)")
    mysql.execute(
        "CREATE TABLE rooms(id INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,"
        "name VARCHAR(64) NOT NULL, updated BIGINT NOT NULL,owner_id INT UNSIGNED NULL) ENGINE=InnoDB"
    )
    mysql.execute(
        "INSERT INTO rooms(name,updated,owner_id) VALUES ('legacy',200,NULL),('second',201,2)"
    )
    with client() as c:
        setup(c)
        personal = c.get("/api/rooms").json()
        assert personal[0]["name"] == "legacy" and len(personal) == 8
        assert c.get("/api/rooms/2").status_code == 404
    mysql.execute("SELECT owner_id FROM rooms WHERE id<=2 ORDER BY id")
    assert [row["owner_id"] for row in mysql.fetchall()] == [1, 2]
    mysql.execute("SHOW COLUMNS FROM rooms LIKE 'owner_id'")
    assert mysql.fetchone()["Null"] == "NO"
    mysql.execute("SHOW INDEX FROM rooms WHERE Key_name='by_owner'")
    assert [row["Column_name"] for row in mysql.fetchall()] == ["owner_id", "updated", "id"]
    mysql.execute("SELECT COUNT(*) AS n FROM rooms")
    assert mysql.fetchone()["n"] == 16


def test_secret_errors_and_throttling(mysql):
    with client() as c:
        setup(c)
        short = secrets.token_hex(3)
        bad = c.post("/api/auth/login", json={"username": "test", "password": short})
        assert bad.status_code == 422 and short not in bad.text
        data = {"username": "invalid", "password": secrets.token_hex(12)}
        for _ in range(8):
            assert c.post("/api/auth/login", json=data).status_code == 401
        assert c.post("/api/auth/login", json=data).status_code == 429
        assert c.post("/api/auth/login", json=OWNER).status_code == 200
        assert c.post("/api/rooms", json={"name": "恶意归属", "owner_id": 42}).status_code == 422
        assert c.post("/api/rooms", json={"name": "未知", "scenario": "unknown"}).status_code == 422


def test_live_messages_only_reach_room_owner(mysql, monkeypatch):
    """Pause a round after the first partial answer, then try a foreign stop."""
    import asyncio
    import threading

    started = threading.Event()
    release = threading.Event()
    seen = {}

    async def local_round(batch, gate):
        batch.entered = True
        seen.update(count=batch.native_count, context=batch.context)
        batch.root.update(status="running", detail="子代理已进入")
        try:
            batch.root["content"] = "私有增量"
            await batch.flush(batch.root, True)
            started.set()
            await asyncio.to_thread(release.wait, 5)
            await batch.end(batch.root, "done", "结束")
        except asyncio.CancelledError:
            await batch.end(batch.root, "stopped")

    monkeypatch.setattr(api.Batch, "run", local_round)
    with client() as c:
        first = setup(c)
        assert c.post("/api/auth/create", json=OTHER).status_code == 200
        c.cookies.clear()
        assert c.post("/api/auth/login", json=OTHER).status_code == 200
        second = c.cookies.get(COOKIE)
        theirs = c.get("/api/rooms").json()[0]["id"]
        c.cookies.clear()
        c.cookies.set(COOKIE, first)
        room = next(r["id"] for r in c.get("/api/rooms").json() if r["scenario"] == "ceo")
        with (
            c.websocket_connect(
                "ws://127.0.0.1:8080/ws", headers=HEADERS | {"Cookie": f"{COOKIE}={first}"}
            ) as a,
            c.websocket_connect(
                "ws://127.0.0.1:8080/ws", headers=HEADERS | {"Cookie": f"{COOKIE}={second}"}
            ) as b,
        ):
            body = {
                "request_id": str(uuid4()),
                "mode": "native",
                "text": "私有提问",
                "native_count": 10,
            }
            base = f"/api/rooms/{room}"
            try:
                assert c.post(base + "/messages", json=body).status_code == 200
                assert started.wait(3) and seen["count"] == 10 and "CEO" in seen["context"]
                assert c.post(base + "/messages", json=body).status_code == 200
                assert a.receive_json()["data"]["content"] == "私有提问"
                c.cookies.clear()
                c.cookies.set(COOKIE, second)
                assert c.post(base + "/stop").status_code == 404
                assert c.get(base).status_code == 404
                assert c.put(f"/api/rooms/{theirs}", json={"name": "B"}).status_code == 200
                # Any leaked user message, partial reply, or busy event would precede this frame.
                assert b.receive_json() == {"room": theirs, "type": "rooms"}
            finally:
                release.set()
            partial = False
            while True:
                frame = a.receive_json()
                assert frame["room"] == room
                if frame["type"] == "message" and frame["data"]["content"] == "私有增量":
                    partial |= frame["data"]["status"] == "running"
                if frame["type"] == "busy" and not frame["data"]:
                    break
            assert partial
            c.cookies.clear()
            c.cookies.set(COOKIE, first)
            history = c.get(base).json()["messages"]
            assert len(history) == 2 and history[-1]["status"] == "done"
            # Close both sessions through the application and await their final frames.
            assert c.post("/api/auth/logout").status_code == 200
            assert a.receive()["code"] == 4401
            c.cookies.clear()
            c.cookies.set(COOKIE, second)
            assert c.post("/api/auth/logout").status_code == 200
            assert b.receive()["code"] == 4401
