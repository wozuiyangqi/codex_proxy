"""One private SQLite file per installation. No database server or extra driver."""

import asyncio
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from .migration import INITIAL_ROWS

# Keep the same column names as init.sql. AUTOINCREMENT prevents reuse of a removed
# member's ID while older messages can still refer to it.
SCHEMA = (
    """CREATE TABLE users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL COLLATE NOCASE UNIQUE,
        password_hash TEXT,
        templates_version INTEGER NOT NULL DEFAULT 0,
        created INTEGER NOT NULL
    )""",
    """CREATE TABLE sessions (
        digest TEXT PRIMARY KEY NOT NULL,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        expires INTEGER NOT NULL
    )""",
    "CREATE INDEX by_user ON sessions(user_id)",
    "CREATE INDEX by_expiry ON sessions(expires)",
    """CREATE TABLE rooms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        updated INTEGER NOT NULL,
        scenario TEXT NOT NULL DEFAULT '',
        owner_id INTEGER NOT NULL REFERENCES users(id)
    )""",
    "CREATE INDEX by_owner ON rooms(owner_id, updated, id)",
    """CREATE TABLE members (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room INTEGER NOT NULL REFERENCES rooms(id),
        name TEXT NOT NULL COLLATE NOCASE,
        role TEXT NOT NULL,
        avatar INTEGER NOT NULL,
        prompt TEXT NOT NULL,
        model TEXT NOT NULL DEFAULT '',
        effort TEXT NOT NULL DEFAULT '',
        UNIQUE(room, name)
    )""",
    """CREATE TABLE messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        room INTEGER NOT NULL REFERENCES rooms(id),
        batch TEXT NOT NULL,
        step INTEGER NOT NULL,
        member INTEGER,
        name TEXT NOT NULL,
        role TEXT NOT NULL,
        avatar INTEGER NOT NULL,
        content TEXT NOT NULL,
        status TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        created INTEGER NOT NULL,
        model TEXT NOT NULL DEFAULT '',
        thread_id TEXT,
        turn_id TEXT,
        chunks INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX by_room ON messages(room, id)",
    "CREATE INDEX by_batch ON messages(room, batch)",
)


class Cursor:
    """Adapt the application's parameterized SQL. Values always stay bound separately."""

    def __init__(self, database):
        self.database = database

    def _execute(self, sql, args, many):
        # The enclosing BEGIN IMMEDIATE already holds SQLite's write lock.
        sql = sql.removesuffix(" FOR UPDATE").replace("%s", "?")
        sql = re.sub(r"%\((\w+)\)s", r":\1", sql)
        connection = self.database.connection
        cursor = connection.executemany(sql, args) if many else connection.execute(sql, args)
        self.lastrowid = cursor.lastrowid
        self.rowcount = cursor.rowcount
        self.rows = iter(map(dict, cursor.fetchall()))

    async def execute(self, sql, args=()):
        await self.database.run(self._execute, sql, args, False)

    async def executemany(self, sql, args):
        await self.database.run(self._execute, sql, args, True)

    async def fetchone(self):
        return next(self.rows, None)

    async def fetchall(self):
        return list(self.rows)


class SQLiteFile:
    def __init__(self, path):
        self.path = path
        self.connection = None
        self.lock = asyncio.Lock()
        # All I/O, including rollback after cancellation, runs in submission order.
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="swarm-sqlite")

    async def run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self.worker, fn, *args)

    def _open(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600)
        self.path.chmod(0o600)
        conn = self.connection = sqlite3.connect(self.path, timeout=0, autocommit=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        # Retain the instance lock between commits until this connection closes.
        conn.execute("PRAGMA locking_mode=EXCLUSIVE")
        try:
            conn.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise RuntimeError("本地文件已被另一个 GPTBot 实例或程序使用") from exc
            raise
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            for sql in (*SCHEMA, *INITIAL_ROWS):
                conn.execute(sql)
            conn.execute("PRAGMA user_version=1")
        elif version != 1:
            raise RuntimeError("本地文件版本不兼容，请使用对应版本的 GPTBot")
        conn.execute("COMMIT")

    async def open(self):
        await self.run(self._open)

    def _close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    async def close(self):
        try:
            await self.run(self._close)
        finally:
            self.worker.shutdown()

    def _rollback(self):
        if self.connection.in_transaction:
            self.connection.execute("ROLLBACK")

    @asynccontextmanager
    async def cursor(self, atomic):
        async with self.lock:
            try:
                if atomic:
                    await self.run(self.connection.execute, "BEGIN IMMEDIATE")
                yield Cursor(self)
                if atomic:
                    await self.run(self.connection.execute, "COMMIT")
            except BaseException:
                if atomic:
                    await self.run(self._rollback)
                raise
