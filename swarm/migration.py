"""Shared initial snapshot and upgrades for existing MySQL installations."""

import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

OWNER = 1
SCHEMA_SQL = Path(__file__).resolve().parents[1] / "schema.sql"
PRIVATE_SQL = SCHEMA_SQL.with_name("init.sql")
CLEAN_INSTALL = (
    getattr(sys, "frozen", False)
    or os.environ.get("SWARM_CLEAN_INSTALL") == "1"
    or not PRIVATE_SQL.is_file()
)
INIT_SQL = SCHEMA_SQL if CLEAN_INSTALL else PRIVATE_SQL


def read_snapshot(path, *, clean=False):
    """Read complete statements, including multiline message literals, from our seed file."""
    tables, inserts = {}, []
    seeded = set()
    committed = False
    statement = ""
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        if not statement and (not line.strip() or line.startswith("--")):
            continue
        statement += line
        if not line.rstrip().endswith(";") or not sqlite3.complete_statement(statement):
            continue
        sql = statement.strip()
        statement = ""
        if committed:
            raise ValueError(f"{path.name} 提交后仍有语句")
        if sql.startswith("CREATE TABLE `"):
            tables[sql.split("`", 2)[1]] = sql
        elif sql.startswith("INSERT INTO `"):
            inserts.append(sql)
            seeded.add(sql.split("`", 2)[1])
        elif sql == "COMMIT;":
            committed = True
        elif sql not in {"SET NAMES utf8mb4;", "START TRANSACTION;"}:
            raise ValueError(f"{path.name} 含有无法识别的语句")
    expected = {"users"} if clean else {"users", "rooms", "members", "messages"}
    if (
        statement
        or not committed
        or set(tables) != {"users", "sessions", "rooms", "members", "messages"}
        or seeded != expected
    ):
        raise ValueError(f"{path.name} 不完整")
    return tables, inserts


# Bundled macOS builds contain only the schema JSON. Source checkouts use schema.sql
# unless the developer has explicitly supplied a local, untracked init.sql.
schema = SCHEMA_SQL.with_name("mysql-schema.json")
if CLEAN_INSTALL and schema.is_file():
    MYSQL_TABLES = json.loads(schema.read_text(encoding="utf-8"))
    INITIAL_ROWS = ["INSERT INTO users(id,username,created) VALUES(1,'owner',0)"]
else:
    MYSQL_TABLES, INITIAL_ROWS = read_snapshot(INIT_SQL, clean=CLEAN_INSTALL)


def ensure_setup_code(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists() or path.stat().st_size == 0:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
            temp.write(secrets.token_urlsafe(24) + "\n")
        os.replace(temp.name, path)
    path.chmod(0o600)


def backup_legacy(directory, db, opts):
    """Save structure and data before the first ALTER. No password in argv or logs."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = directory / f"{db}-before-users-{stamp}.sql"
    escaped = (
        opts["password"]
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    with tempfile.NamedTemporaryFile(mode="w") as conf:
        conf.write(f'[client]\npassword="{escaped}"\n')
        conf.flush()
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
            try:
                subprocess.run(
                    [
                        "mysqldump",
                        "--defaults-extra-file=" + conf.name,
                        "--protocol=TCP",
                        "--host=" + opts["host"],
                        "--port=" + str(opts["port"]),
                        "--user=" + opts["user"],
                        "--single-transaction",
                        "--skip-lock-tables",
                        "--no-tablespaces",
                        "--set-gtid-purged=OFF",
                        "--hex-blob",
                        db,
                        "rooms",
                        "members",
                        "messages",
                    ],
                    stdout=output,
                    check=True,
                    timeout=120,
                )
                if os.fstat(output.fileno()).st_size == 0:
                    raise RuntimeError("备份文件为空，已取消升级")
                os.fsync(output.fileno())
            except BaseException:
                Path(output.name).unlink(missing_ok=True)
                raise
        os.replace(output.name, target)
    return target


async def migrate(cur, tables, created):
    # MySQL commits DDL implicitly. Each step checks its postcondition on the next run.
    for name, sql in MYSQL_TABLES.items():
        if name not in tables:
            await cur.execute(sql)
    await cur.execute("SHOW COLUMNS FROM rooms")
    fields = {row["Field"]: row for row in await cur.fetchall()}
    if "scenario" not in fields:
        await cur.execute("ALTER TABLE rooms ADD scenario VARCHAR(32) NOT NULL DEFAULT ''")
    if "owner_id" not in fields:
        await cur.execute("ALTER TABLE rooms ADD owner_id INT UNSIGNED NULL")
    await cur.execute("SELECT 1 FROM users WHERE id=%s", (OWNER,))
    owner = await cur.fetchone()
    if owner is None:
        # Empty tables can also mean a first boot interrupted after DDL.
        await cur.execute(
            "SELECT 1 FROM users UNION ALL SELECT 1 FROM rooms UNION ALL SELECT 1 FROM members "
            "UNION ALL SELECT 1 FROM messages UNION ALL SELECT 1 FROM sessions LIMIT 1"
        )
        if await cur.fetchone():
            await cur.execute(
                "INSERT INTO users(id,username,created) VALUES(%s,'owner',%s)",
                (OWNER, created),
            )
        else:
            await cur.execute("START TRANSACTION")
            try:
                for sql in INITIAL_ROWS:
                    await cur.execute(sql)
                await cur.execute("COMMIT")
            except BaseException:
                await cur.execute("ROLLBACK")
                raise
    if fields.get("owner_id", {}).get("Null") != "NO":
        await cur.execute("UPDATE rooms SET owner_id=%s WHERE owner_id IS NULL", (OWNER,))
        await cur.execute(
            "SELECT 1 FROM rooms r LEFT JOIN users u ON u.id=r.owner_id WHERE u.id IS NULL LIMIT 1"
        )
        if await cur.fetchone():
            raise RuntimeError("仍有无主会话，升级已停止")
        await cur.execute("ALTER TABLE rooms MODIFY owner_id INT UNSIGNED NOT NULL")
    await cur.execute("SHOW INDEX FROM rooms WHERE Key_name='by_owner'")
    if not await cur.fetchone():
        await cur.execute("ALTER TABLE rooms ADD INDEX by_owner(owner_id, updated, id)")
    await cur.execute(
        "SELECT 1 FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='rooms' AND COLUMN_NAME='owner_id' "
        "AND REFERENCED_TABLE_NAME='users' AND REFERENCED_COLUMN_NAME='id'"
    )
    if not await cur.fetchone():
        await cur.execute("ALTER TABLE rooms ADD FOREIGN KEY(owner_id) REFERENCES users(id)")
