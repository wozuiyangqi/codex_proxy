"""Exercise real local files under a temporary project root, without MySQL or Codex."""

import asyncio
import secrets
import sqlite3
import stat
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from swarm import api, db, migration, sqlite_store
from swarm.auth import COOKIE
from swarm.engine import Batch

HOST = "http://127.0.0.1:8080"
HEADERS = {"X-Swarm-Local": "1", "Origin": HOST}
ADMIN = {"username": "管理员", "password": secrets.token_urlsafe(16)}


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "ROOT", tmp_path)
    for key in ("SWARM_STORAGE", "MYSQL_PASSWORD", "MYSQL_HOST", "MYSQL_PORT", "MYSQL_DATABASE"):
        monkeypatch.delenv(key, raising=False)
    api.accounts.failures.clear()


def client():
    return TestClient(api.app, base_url=HOST, headers=HEADERS)


def test_no_configuration_seeds_file_and_restarts(tmp_path):
    path = tmp_path / ".runtime/local-db/codex_swarm.sqlite3"
    with client() as c:
        assert path.is_file() and stat.S_IMODE(path.stat().st_mode) == 0o600
        status = c.get("/api/auth/status").json()
        assert status["setup"] and status["user"] is None
        code = tmp_path / status["setup_path"]
        assert code == path.with_name("owner-setup.txt")
        assert stat.S_IMODE(code.stat().st_mode) == 0o600
        assert c.get("/api/rooms").status_code == 401
        data = ADMIN | {"code": code.read_text().strip()}
        assert c.post("/api/auth/setup", json=data).json()["owner"]
        assert not code.exists()
        rooms = c.get("/api/rooms").json()
        if migration.CLEAN_INSTALL:
            assert len(rooms) == 7 and sum(r["size"] for r in rooms) == 58
            assert all(r["scenario"] and r["preview"] is None for r in rooms)
            assert all(not c.get(f"/api/rooms/{r['id']}").json()["messages"] for r in rooms)
        else:
            assert len(rooms) == 10 and sum(r["size"] for r in rooms) == 67
            assert {r["id"] for r in rooms if r["preview"]} == {1, 2, 3}
            messages = [m for i in (1, 2, 3) for m in c.get(f"/api/rooms/{i}").json()["messages"]]
            assert len(messages) == 16
            assert sum(len(m["content"].encode()) for m in messages) == 11647
        old_size = next(r["size"] for r in rooms if r["id"] == 1)
        count = len(rooms)
        assert c.put("/api/rooms/1", json={"name": "本地改名"}).status_code == 200
        assert c.delete("/api/rooms/1/members/1").status_code == 200
        token = c.cookies.get(COOKIE)
    with client() as c:
        assert not code.exists()
        c.cookies.set(COOKIE, token)
        rooms = c.get("/api/rooms").json()
        assert len(rooms) == count
        changed = next(r for r in rooms if r["id"] == 1)
        assert changed["name"] == "本地改名" and changed["size"] == old_size - 1
        assert c.post("/api/auth/logout").status_code == 200
        assert c.get("/api/rooms").status_code == 401
        assert c.post("/api/auth/login", json=ADMIN).status_code == 200
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()


def test_explicit_file_mode_isolates_users_and_handles_duplicates(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("MYSQL_PASSWORD=unused\nMYSQL_HOST=invalid\n")
    monkeypatch.setenv("SWARM_STORAGE", "sqlite")
    other = {"username": "Second", "password": secrets.token_urlsafe(16)}
    with client() as c:
        data = ADMIN | {"code": api.store.setup_path.read_text().strip()}
        assert c.post("/api/auth/setup", json=data).status_code == 200
        assert c.post("/api/auth/create", json=other).status_code == 200
        assert c.post("/api/auth/create", json=other | {"username": "second"}).status_code == 409
        room = c.post("/api/rooms", json={"name": "我的小组", "seed": False}).json()["id"]
        assert room > 10
        url = f"/api/rooms/{room}/members"
        person = {"name": "Test", "avatar": 2, "role": "测试", "prompt": "a'b %s :name 🧪"}
        mid = c.post(url, json=person).json()["id"]
        assert mid > 68
        assert c.post(url, json=person | {"name": "TEST"}).status_code == 409
        assert c.put(f"{url}/{mid}", json=person | {"role": "编辑"}).status_code == 200
        saved = c.get(f"/api/rooms/{room}").json()["members"][0]
        assert saved["role"] == "编辑" and saved["prompt"] == person["prompt"]
        assert c.post("/api/auth/login", json=other).status_code == 200
        assert len(c.get("/api/rooms").json()) == 7
        assert c.get(f"/api/rooms/{room}").status_code == 404
        assert c.get("/api/rooms/1/history?before=101").status_code == 404


async def test_file_exclusive_transactions_and_interrupted_messages():
    store = db.Store()
    await store.open()
    try:
        with pytest.raises(RuntimeError, match="另一个 GPTBot 实例"):
            await db.Store().open()
        original = await store.all("SELECT name FROM rooms WHERE id=1")
        assert len(original) == 1
        with pytest.raises(sqlite3.IntegrityError):
            async with store.transaction() as cur:
                await cur.execute("UPDATE rooms SET name='回滚' WHERE id=1")
                await cur.execute("INSERT INTO rooms(name,owner_id,updated) VALUES('x',500,1)")
        assert await store.all("SELECT name FROM rooms WHERE id=1") == original
        rooms = await asyncio.gather(*(store.create_room(1, f"并发{i}") for i in range(6)))
        assert len(set(rooms)) == 6
        members = await store.members(rooms[0])
        assert len(members) == 3
        job = Batch(store, lambda *_: None, rooms[0], "parallel", "百分比 10%\n🧪", members, "")
        await job.prepare()
        answer = job.rows[1]
        answer.update(status="running", content="已写入的部分回复", chunks=5)
        await store.save(answer)
    finally:
        await store.close()
    await store.open()
    try:
        history = await store.history(rooms[0])
        assert history[0]["content"] == "百分比 10%\n🧪"
        assert history[1]["content"] == "已写入的部分回复" and history[1]["chunks"] == 5
        assert [m["status"] for m in history] == ["done", "stopped", "stopped", "stopped"]
        assert await store.history(rooms[0], before=history[1]["id"]) == history[:1]
        assert await store.history(rooms[0], completed=True) == history[:1]
    finally:
        await store.close()


async def test_configured_mysql_does_not_silently_change_storage(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("MYSQL_PASSWORD=unused\nMYSQL_HOST=invalid\n")
    with pytest.raises(ValueError, match="MySQL"):
        await db.Store().open()
    monkeypatch.setenv("SWARM_STORAGE", "typo")
    with pytest.raises(ValueError, match="SWARM_STORAGE"):
        await db.Store().open()
    assert not (tmp_path / ".runtime").exists()


def test_public_schema_starts_without_private_data():
    _, inserts = migration.read_snapshot(migration.SCHEMA_SQL, clean=True)
    with closing(sqlite3.connect(":memory:")) as conn:
        for sql in (*sqlite_store.SCHEMA, *inserts):
            conn.execute(sql)
        assert conn.execute("SELECT * FROM users").fetchall() == [(1, "owner", None, 0, 0)]
        for table in ("rooms", "members", "messages", "sessions"):
            assert not conn.execute(f"SELECT * FROM {table}").fetchall()


def test_incomplete_snapshot_is_rejected_before_loading(tmp_path):
    truncated = tmp_path / migration.INIT_SQL.name
    source = migration.INIT_SQL.read_text(encoding="utf-8")
    truncated.write_text(source.rpartition("COMMIT;")[0], encoding="utf-8")
    with pytest.raises(ValueError, match=truncated.name):
        migration.read_snapshot(truncated, clean=migration.CLEAN_INSTALL)


async def test_failed_setup_rolls_back_tables_and_retries(tmp_path, monkeypatch):
    store = db.Store()
    with monkeypatch.context() as patch:
        patch.setattr(
            sqlite_store, "INITIAL_ROWS", [*migration.INITIAL_ROWS, migration.INITIAL_ROWS[0]]
        )
        with pytest.raises(sqlite3.IntegrityError):
            await store.open()
    path = tmp_path / ".runtime/local-db/codex_swarm.sqlite3"
    assert not path.with_name("owner-setup.txt").exists()
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (0,)
        assert not conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    await store.open()
    try:
        expected = 0 if migration.CLEAN_INSTALL else 16
        assert await store.all("SELECT COUNT(*) AS n FROM messages") == [{"n": expected}]
        assert await store.all("SELECT COUNT(*) AS n FROM users") == [{"n": 1}]
    finally:
        await store.close()
