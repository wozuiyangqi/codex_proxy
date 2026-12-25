"""Local file or MySQL storage. Messages retain a snapshot of their speaker."""

import asyncio
import json
import os
import re
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import dotenv_values

from .migration import OWNER, backup_legacy, ensure_setup_code, migrate
from .scenarios import SCENARIOS
from .sqlite_store import SQLiteFile

ASSETS = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("SWARM_DATA_DIR", ASSETS)).resolve()
# Additional tables are additive. Both storage engines also accept the old snapshot.
EXTENSIONS = (
    """CREATE TABLE IF NOT EXISTS swarm_meetings (
        id CHAR(32) PRIMARY KEY, room BIGINT NOT NULL,
        title VARCHAR(120) NOT NULL, ext VARCHAR(8) NOT NULL,
        created BIGINT NOT NULL, updated BIGINT NOT NULL, revision BIGINT NOT NULL,
        hint INT NOT NULL, duration_ms BIGINT NOT NULL, size_bytes BIGINT NOT NULL,
        status VARCHAR(20) NOT NULL, phase VARCHAR(32) NOT NULL, percent_done INT NOT NULL,
        last_error TEXT NOT NULL, confirmed INT NOT NULL, payload MEDIUMTEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS swarm_meeting_notes (
        room BIGINT NOT NULL, meeting_id CHAR(32) NOT NULL, id CHAR(32) NOT NULL,
        created BIGINT NOT NULL, revision BIGINT NOT NULL, status VARCHAR(20) NOT NULL,
        summary TEXT NOT NULL, payload MEDIUMTEXT NOT NULL, PRIMARY KEY(room,meeting_id,id))""",
    """CREATE TABLE IF NOT EXISTS swarm_rounds (
        room BIGINT NOT NULL, batch CHAR(36) NOT NULL, revision BIGINT NOT NULL,
        snapshot MEDIUMTEXT NOT NULL, PRIMARY KEY(room,batch))""",
    """CREATE TABLE IF NOT EXISTS swarm_attempts (
        room BIGINT NOT NULL, batch CHAR(36) NOT NULL, revision BIGINT NOT NULL,
        member BIGINT NOT NULL, msg BIGINT NOT NULL UNIQUE,
        PRIMARY KEY(room,batch,revision,member))""",
    """CREATE TABLE IF NOT EXISTS swarm_retry_requests (
        room BIGINT NOT NULL, batch CHAR(36) NOT NULL, request_id CHAR(36) NOT NULL,
        revision BIGINT NOT NULL, selection TEXT NOT NULL, previous_report MEDIUMTEXT NOT NULL,
        PRIMARY KEY(room,batch,request_id), UNIQUE(room,batch,revision))""",
    """CREATE TABLE IF NOT EXISTS swarm_preferences (
        user_id BIGINT PRIMARY KEY, config TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS swarm_supervision (
        room BIGINT PRIMARY KEY, revision BIGINT NOT NULL, config MEDIUMTEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS swarm_bindings (
        member_id BIGINT PRIMARY KEY, config TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS swarm_projects (
        room BIGINT PRIMARY KEY, config TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS swarm_uploads (
        file_id CHAR(32) PRIMARY KEY, room BIGINT NOT NULL, msg BIGINT,
        created BIGINT NOT NULL, size_bytes BIGINT NOT NULL, info TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS swarm_reports (
        room BIGINT NOT NULL, batch VARCHAR(40) NOT NULL, info MEDIUMTEXT NOT NULL, PRIMARY KEY(room,batch))""",
    """CREATE TABLE IF NOT EXISTS swarm_traces (
        msg BIGINT PRIMARY KEY, steps MEDIUMTEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS swarm_actions (
        action_id CHAR(32) PRIMARY KEY, room BIGINT NOT NULL, msg BIGINT NOT NULL,
        member_id BIGINT NOT NULL, status VARCHAR(20) NOT NULL, data MEDIUMTEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS swarm_changes (
        change_id CHAR(32) PRIMARY KEY, room BIGINT NOT NULL, msg BIGINT NOT NULL,
        member_id BIGINT NOT NULL, target CHAR(64) NOT NULL, status VARCHAR(20) NOT NULL,
        info TEXT NOT NULL, data MEDIUMTEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS swarm_shared (
        profile VARCHAR(120) PRIMARY KEY, revision CHAR(64) NOT NULL)""",
)
BINDING = {
    "agent": "",
    "skills": [],
    "access": "none",
    "tests": False,
    "browser": {"mode": "none", "sites": [], "actions": [], "window": False},
    "screen": "none",
    "shell": "none",
    "maven": {"mode": "none"},
    "conda": {"mode": "none"},
    "ssh": {"mode": "none"},
    "database": {"mode": "none", "host": "127.0.0.1", "name": "", "port": 3306, "user": ""},
}


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class UploadConflict(Exception):
    """Attachment expired, removed or already claimed by another message."""


SEEDS = [
    ("阿拓", "架构师", 0, "分析系统边界、技术选型和关键取舍，优先给出可落地的方案。"),
    ("小栈", "后端工程师", 1, "关注接口、数据一致性与实现细节。必要时提供精简代码。"),
    (
        "阿梨",
        "测试工程师",
        2,
        "寻找失败场景、边界条件和验证方法，给出有针对性的测试建议。",
    ),
]


def now():
    return time.time_ns() // 1_000_000


def config():
    return dotenv_values(ROOT / ".env", interpolate=False) | os.environ


def settings(values=None):
    get = (values if values is not None else config()).get
    db = get("MYSQL_DATABASE", "codex_swarm")
    host = get("MYSQL_HOST", "localhost")
    if not re.fullmatch(r"[a-zA-Z0-9_]{1,60}", db) or host not in (
        "localhost",
        "127.0.0.1",
        "::1",
    ):
        raise ValueError("请使用本机 MySQL 和有效库名")
    if not get("MYSQL_PASSWORD"):
        raise ValueError("请在 .env 设置 MYSQL_PASSWORD")
    return db, dict(
        host=host,
        port=int(get("MYSQL_PORT", "3306")),
        user=get("MYSQL_USER", "root"),
        password=get("MYSQL_PASSWORD"),
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=5,
    )


class DuplicateKey(Exception):
    """A unique username or room member name is already taken."""


class Store:
    screen = None

    pool = None
    owner = None
    file = None

    @property
    def setup_file(self):
        return self.setup_path.relative_to(ROOT).as_posix()

    async def open(self):
        # Grant changes, file commits and rollbacks share a single, short critical section.
        self.change_lock = asyncio.Lock()
        values = config()
        self.database_links = {}
        self.ddl_lock = asyncio.Lock()
        self.internal_db = values.get("MYSQL_DATABASE") or "codex_swarm"
        mode = (values.get("SWARM_STORAGE") or "auto").strip().lower()
        if mode == "auto":
            mode = "mysql" if values.get("MYSQL_PASSWORD") else "sqlite"
        private = ROOT / ".runtime"
        try:
            if mode == "sqlite":
                private = private / "local-db"
                self.file = SQLiteFile(private / "codex_swarm.sqlite3")
                await self.file.open()
            elif mode == "mysql":
                db, opts = settings(values)
                if db != "codex_swarm":
                    private = private / db
                await self._open_mysql(private, db, opts)
            else:
                raise ValueError("SWARM_STORAGE 仅支持 auto、sqlite 或 mysql")
            self.private = private
            self.uploads = private / "uploads"
            await asyncio.to_thread(self.uploads.mkdir, mode=0o700, parents=True, exist_ok=True)
            self.setup_path = private / "owner-setup.txt"
            async with self._cursor() as cur:
                existing = set()
                if not self.file:
                    await cur.execute("SHOW TABLES")
                    existing = {next(iter(row.values())) for row in await cur.fetchall()}
                for statement in EXTENSIONS:
                    if statement.split()[5] not in existing:
                        await cur.execute(statement)
                for table, column in (
                    ("swarm_meetings", "room,created"),
                    ("swarm_uploads", "room,msg"),
                    ("swarm_uploads", "created"),
                    ("swarm_actions", "room,msg"),
                    ("swarm_changes", "room,change_id"),
                    ("swarm_changes", "target,status,change_id"),
                ):
                    index = table.removeprefix("swarm_") + "_" + column.replace(",", "_")
                    if self.file:
                        await cur.execute(
                            f"CREATE INDEX IF NOT EXISTS {index} ON {table}({column})"
                        )
                    else:
                        await cur.execute(f"SHOW INDEX FROM {table} WHERE Key_name=%s", (index,))
                        if not await cur.fetchone():
                            await cur.execute(f"CREATE INDEX {index} ON {table}({column})")
            await self.expire_pending()
            await self.execute(
                "UPDATE swarm_actions SET status='interrupted' WHERE status='running'"
            )
            await self.execute(
                "UPDATE swarm_changes SET status='interrupted' WHERE status IN ('writing','rolling_back')"
            )
            async with self.transaction() as cur:
                await cur.execute("DELETE FROM sessions WHERE expires<=%s", (now(),))
                await cur.execute(
                    "SELECT t.msg,t.steps FROM swarm_traces t JOIN messages m ON m.id=t.msg "
                    "WHERE m.status IN ('queued','running')"
                )
                for trace in await cur.fetchall():
                    steps = json.loads(trace["steps"])
                    for step in steps:
                        if step.get("status") == "running":
                            step.update(status="failed", detail="服务已重启，调用中断")
                    await cur.execute(
                        "UPDATE swarm_traces SET steps=%s WHERE msg=%s",
                        (encode(steps), trace["msg"]),
                    )
                await cur.execute(
                    "UPDATE messages SET status='interrupted', detail='服务已重启' "
                    "WHERE status IN ('queued','running') AND id IN (SELECT msg FROM swarm_attempts)"
                )
                await cur.execute(
                    "UPDATE messages SET status='stopped', detail='服务已重启' "
                    "WHERE status IN ('queued','running')"
                )
                await cur.execute("SELECT id FROM users WHERE templates_version=0 FOR UPDATE")
                for user in await cur.fetchall():
                    await self.seed_user(cur, user["id"])
                await cur.execute("SELECT password_hash FROM users WHERE id=%s", (OWNER,))
                pending = (await cur.fetchone())["password_hash"] is None
            if pending:
                await asyncio.to_thread(ensure_setup_code, self.setup_path)
            from . import delivery, reports

            await reports.recover(self)
            await delivery.recover(self)
        except BaseException:
            await self.close()
            raise

    async def _open_mysql(self, private, db, opts):
        import aiomysql

        opts["cursorclass"] = aiomysql.DictCursor
        self.owner = await aiomysql.connect(**opts)
        async with self.owner.cursor() as cur:
            await cur.execute("SELECT GET_LOCK(%s,0) AS ok", ("sw:" + db,))
            if (await cur.fetchone())["ok"] != 1:
                raise RuntimeError("此 MySQL 库已被另一个 GPTBot 实例使用")
            await cur.execute(
                "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s",
                (db,),
            )
            if not await cur.fetchone():
                await cur.execute(f"CREATE DATABASE `{db}` CHARACTER SET utf8mb4")
            await cur.execute(f"USE `{db}`")
            await cur.execute("SHOW TABLES")
            tables = {next(iter(row.values())) for row in await cur.fetchall()}
            if "rooms" in tables and "users" not in tables:
                await asyncio.to_thread(backup_legacy, private / "backups", db, opts)
            await migrate(cur, tables, now())
        self.pool = await aiomysql.create_pool(
            db=db, minsize=1, maxsize=6, pool_recycle=900, **opts
        )

    async def close(self):
        self.database_links = {}
        if self.file:
            await self.file.close()
            self.file = None
        if self.pool:
            self.pool.close()
            await self.pool.wait_closed()
            self.pool = None
        if self.owner:
            self.owner.close()
            self.owner = None

    @asynccontextmanager
    async def _cursor(self, atomic=False):
        if self.file:
            try:
                async with self.file.cursor(atomic) as cur:
                    yield cur
            except sqlite3.IntegrityError as exc:
                if exc.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                    raise DuplicateKey from exc
                raise
            return

        from pymysql.err import IntegrityError

        try:
            async with self.pool.acquire() as conn:
                if atomic:
                    await conn.begin()
                try:
                    async with conn.cursor() as cur:
                        yield cur
                    if atomic:
                        await conn.commit()
                except BaseException:
                    if atomic:
                        await conn.rollback()
                    raise
        except IntegrityError as exc:
            if exc.args[0] == 1062:
                raise DuplicateKey from exc
            raise

    def transaction(self):
        return self._cursor(atomic=True)

    async def all(self, sql, args=()):
        async with self._cursor() as cur:
            await cur.execute(sql, args)
            return list(await cur.fetchall())

    async def execute(self, sql, args=()):
        async with self._cursor() as cur:
            await cur.execute(sql, args)
            return cur.lastrowid

    async def insert_room(self, cur, owner, name, seed, scenario, updated):
        await cur.execute(
            "INSERT INTO rooms (owner_id,name,scenario,updated) VALUES(%s,%s,%s,%s)",
            (owner, name, scenario, updated),
        )
        room = cur.lastrowid
        people = list(SCENARIOS[scenario].members()) if scenario else SEEDS if seed else []
        if people:
            await cur.executemany(
                "INSERT INTO members(room,name,role,avatar,prompt) VALUES(%s,%s,%s,%s,%s)",
                [(room, *m) for m in people],
            )
        return room

    async def seed_user(self, cur, uid):
        await cur.execute("SELECT MIN(updated) AS first_date FROM rooms WHERE owner_id=%s", (uid,))
        previous = (await cur.fetchone())["first_date"]
        stamp = now() if previous is None else previous - 1
        for i, (key, scenario) in enumerate(SCENARIOS.items()):
            await self.insert_room(cur, uid, scenario.name, True, key, stamp - i)
        await cur.execute("UPDATE users SET templates_version=1 WHERE id=%s", (uid,))

    async def create_user(self, username, password_hash):
        async with self.transaction() as cur:
            await cur.execute(
                "INSERT INTO users (username,password_hash,created) VALUES(%s,%s,%s)",
                (username, password_hash, now()),
            )
            uid = cur.lastrowid
            await self.seed_user(cur, uid)
        return uid

    async def create_room(self, owner, name, seed=True, scenario=""):
        async with self.transaction() as cur:
            return await self.insert_room(cur, owner, name, seed, scenario, now())

    async def members(self, room):
        rows = await self.all(
            "SELECT m.*, b.config FROM members m LEFT JOIN swarm_bindings b ON b.member_id=m.id WHERE m.room=%s ORDER BY m.id",
            (room,),
        )
        for row in rows:
            row.update(BINDING | json.loads(row.pop("config") or "{}"))
        return rows

    async def workspace(self, room):
        rows = await self.all("SELECT config FROM swarm_projects WHERE room=%s", (room,))
        return json.loads(rows[0]["config"]) if rows else None

    async def supervision(self, room):
        rows = await self.all(
            "SELECT revision,config FROM swarm_supervision WHERE room=%s", (room,)
        )
        if not rows:
            return dict(revision=0, rules=[], needs_review=False)
        return dict(revision=rows[0]["revision"], **json.loads(rows[0]["config"]))

    @staticmethod
    async def prune_supervision(cur, room, member):
        await cur.execute("SELECT config FROM swarm_supervision WHERE room=%s FOR UPDATE", (room,))
        if saved := await cur.fetchone():
            rules = json.loads(saved["config"])["rules"]
            kept = [r for r in rules if member not in (r["supervisor"], r["executor"])]
            if len(kept) != len(rules):
                await cur.execute(
                    "UPDATE swarm_supervision SET revision=revision+1,config=%s WHERE room=%s",
                    (encode(dict(rules=kept, needs_review=True)), room),
                )
                return True
        return False

    async def change_workspace(self, room, project):
        async with self.transaction() as cur:
            await cur.execute("DELETE FROM swarm_projects WHERE room=%s", (room,))
            if project:
                await cur.execute(
                    "INSERT INTO swarm_projects(room, config) VALUES (%s,%s)",
                    (room, encode(project)),
                )
            await cur.execute(
                "SELECT m.id,b.config FROM members m JOIN swarm_bindings b ON b.member_id=m.id WHERE m.room=%s",
                (room,),
            )
            for r in await cur.fetchall():
                opts = json.loads(r["config"]) | {
                    k: BINDING[k] for k in ("access", "tests", "shell", "maven", "conda", "ssh")
                }
                await cur.execute(
                    "UPDATE swarm_bindings SET config=%s WHERE member_id=%s",
                    (encode(opts), r["id"]),
                )
            await cur.execute(
                "UPDATE swarm_actions SET status='expired' WHERE room=%s AND status='pending'",
                (room,),
            )

    async def expire_pending(self):
        self.next_upload_cleanup = now() + 3600000
        cutoff = now() - 86400000
        async with self.transaction() as cur:
            await cur.execute(
                "SELECT file_id FROM swarm_uploads WHERE msg IS NULL AND created<%s FOR UPDATE",
                (cutoff,),
            )
            expired = await cur.fetchall()
            await cur.execute(
                "DELETE FROM swarm_uploads WHERE msg IS NULL AND created<%s", (cutoff,)
            )
        from .files import discard

        for row in expired:
            await asyncio.to_thread(discard, self.uploads, row["file_id"])

    async def history(self, room, before=2**63 - 1, limit=100, completed=False):
        # Meeting link cards belong to the timeline, never to the prompt history.
        status = "AND status='done' AND substr(batch,1,4)<>'mtg-'" if completed else ""
        rows = await self.all(
            f"SELECT * FROM messages WHERE room=%s AND id<%s {status} ORDER BY id DESC LIMIT %s",
            (room, before, limit),
        )
        if not completed and rows and len(rows) == limit and rows[-1]["step"]:
            # Keep the question, attachment list and document with the oldest visible replies.
            tail = rows[-1]
            rows.extend(
                await self.all(
                    "SELECT * FROM messages WHERE room=%s AND batch=%s AND id<%s ORDER BY id DESC",
                    (room, tail["batch"], tail["id"]),
                )
            )
        if rows:
            lookup = {m["id"]: m for m in rows}
            marks = ",".join(["%s"] * len(lookup))
            for f in await self.all(
                f"SELECT msg,info FROM swarm_uploads WHERE room=%s AND msg IN ({marks}) ORDER BY created,file_id",
                (room, *lookup),
            ):
                lookup[f["msg"]].setdefault("attachments", []).append(json.loads(f["info"]))
            questions = {m["batch"]: m for m in rows if m["step"] == 0}
            if questions:
                tokens = ",".join(["%s"] * len(questions))
                for r in await self.all(
                    f"SELECT batch,info FROM swarm_reports WHERE room=%s AND batch IN ({tokens})",
                    (room, *questions),
                ):
                    questions[r["batch"]]["report"] = json.loads(r["info"])
            for t in await self.all(
                f"SELECT msg,steps FROM swarm_traces WHERE msg IN ({marks})", tuple(lookup)
            ):
                lookup[t["msg"]]["steps"] = json.loads(t["steps"])
        return rows[::-1]

    async def insert(self, rows, *, snapshot=None, retry=None):
        async with self.transaction() as cur:
            key = (rows[0]["room"], rows[0]["batch"])
            # Take the exclusive room lock before the child FK takes a shared lock.
            # Concurrent appends must never both upgrade an existing shared lock.
            await cur.execute("UPDATE rooms SET updated=%s WHERE id=%s", (now(), key[0]))
            revision = 1
            if snapshot is not None:
                await cur.execute(
                    "INSERT INTO swarm_rounds(room,batch,revision,snapshot) VALUES (%s,%s,1,%s)",
                    (*key, encode(snapshot)),
                )
            if retry:
                request_id, revision, selection, plan = retry
                await cur.execute(
                    "UPDATE swarm_rounds SET revision=%s WHERE room=%s AND batch=%s AND revision=%s",
                    (revision, *key, revision - 1),
                )
                if cur.rowcount != 1:
                    raise UploadConflict
                await cur.execute(
                    "INSERT INTO swarm_retry_requests(room,batch,request_id,revision,selection,previous_report) "
                    "SELECT room,batch,%s,%s,%s,info FROM swarm_reports WHERE room=%s AND batch=%s",
                    (request_id, revision, selection, *key),
                )
                if cur.rowcount != 1:
                    raise UploadConflict
                await cur.execute(
                    "UPDATE swarm_reports SET info=%s WHERE room=%s AND batch=%s",
                    (encode(plan), *key),
                )
            for m in rows:
                await cur.execute(
                    """INSERT INTO messages
                    (room,batch,step,member,name,role,avatar,content,status,detail,created)
                    VALUES(%(room)s,%(batch)s,%(step)s,%(member)s,%(name)s,%(role)s,%(avatar)s,
                           %(content)s,%(status)s,%(detail)s,%(created)s)""",
                    {k: v for k, v in m.items() if k not in ("steps", "attachments", "report")},
                )
                m["id"] = cur.lastrowid
                if (snapshot is not None or retry) and m["step"] == 1:
                    await cur.execute(
                        "INSERT INTO swarm_attempts(room,batch,revision,member,msg) VALUES (%s,%s,%s,%s,%s)",
                        (*key, revision, m["member"], m["id"]),
                    )
                if m.get("report"):
                    await cur.execute(
                        "INSERT INTO swarm_reports(room,batch,info) VALUES (%s,%s,%s)",
                        (m["room"], m["batch"], encode(m["report"])),
                    )
                for f in m.get("attachments", ()):
                    await cur.execute(
                        "UPDATE swarm_uploads SET msg=%s WHERE file_id=%s AND room=%s AND msg IS NULL",
                        (m["id"], f["id"], m["room"]),
                    )
                    if cur.rowcount != 1:
                        raise UploadConflict

    async def save(self, m):
        async with self.transaction() as cur:
            if m["step"] == 1:
                await cur.execute(
                    "SELECT m.status,a.revision,r.revision AS current_revision FROM messages m "
                    "JOIN swarm_attempts a ON a.msg=m.id JOIN swarm_rounds r "
                    "ON r.room=a.room AND r.batch=a.batch WHERE m.id=%s FOR UPDATE",
                    (m["id"],),
                )
                attempt = await cur.fetchone()
                if attempt and (
                    attempt["status"] not in ("queued", "running")
                    or attempt["revision"] != attempt["current_revision"]
                ):
                    return False
            await cur.execute(
                """UPDATE messages SET content=%(content)s, status=%(status)s, detail=%(detail)s,
                            model=%(model)s,thread_id=%(thread_id)s,turn_id=%(turn_id)s,chunks=%(chunks)s
                            WHERE id=%(id)s AND room=%(room)s""",
                {k: v for k, v in m.items() if k not in ("steps", "attachments", "report")},
            )
            if m.get("steps"):
                # An approval ticket and the proposed form input are live-only.
                # They must not outlive the operation in a trace or backup.
                steps = []
                for step in m["steps"]:
                    if "awaiting_screen" in step:
                        step = {k: v for k, v in step.items() if k != "awaiting_screen"}
                    if "browser_request" in step or "command_request" in step:
                        step = {
                            k: v
                            for k, v in step.items()
                            if k not in ("browser_request", "command_request", "expires", "handoff")
                        }
                        step["detail"] = "等待本次操作确认"
                    steps.append(step)
                await cur.execute(
                    "REPLACE INTO swarm_traces(msg,steps) VALUES(%s,%s)",
                    (m["id"], encode(steps)),
                )
