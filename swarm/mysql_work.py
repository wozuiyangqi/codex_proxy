"""Owner-bound, process-local MySQL targets for the restricted database tools."""

import asyncio
import json
import re
import ssl
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal

import aiomysql
import certifi
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pymysql import MySQLError
from pymysql.constants import CLIENT

from .db import now
from .devtools import hostname
from .schema_sql import parse as parse
from .schema_sql import quoted

BLOCKED = {"mysql", "sys", "information_schema", "performance_schema", "codex_swarm", "gptbot"}


def validate_target(name, user):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) or name.casefold() in BLOCKED:
        raise ValueError("请选择普通业务库，禁止系统库和 GPTBot 数据库")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", user):
        raise ValueError("请输入有效的数据库用户名")


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["none", "read", "confirm"] = "none"
    host: str = "127.0.0.1"
    name: str = ""
    port: int = Field(default=3306, ge=1024, le=65535)
    user: str = ""

    @model_validator(mode="after")
    def check(self):
        if self.mode == "none":
            self.host = "127.0.0.1"
            self.name = self.user = ""
            self.port = 3306
        else:
            self.host = hostname(self.host)
            validate_target(self.name, self.user)
        return self


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    host: str = "127.0.0.1"
    user: str
    name: str
    port: int = Field(default=3306, ge=1024, le=65535)
    password: SecretStr = Field(max_length=1024)

    @model_validator(mode="after")
    def check(self):
        self.host = hostname(self.host)
        validate_target(self.name, self.user)
        return self


class RemoteConnection(aiomysql.Connection):
    # aiomysql 0.3.2 otherwise falls back to plain auth if the greeting lacks CLIENT.SSL.
    async def _request_authentication(self):
        if not self._ssl_context or not self.server_capabilities & CLIENT.SSL:
            raise ValueError("远程 MySQL 不支持 TLS，未发送登录信息")
        await super()._request_authentication()


def remote_tls():
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    return context


async def connect(**options):
    if options["host"] in {"127.0.0.1", "::1"}:
        return await aiomysql.connect(**options)
    context = await asyncio.to_thread(remote_tls)
    conn = RemoteConnection(**options, ssl=context)
    try:
        await conn._connect()
        return conn
    except BaseException:
        conn.close()
        raise


@dataclass
class Target:
    login: Login = field(repr=False)
    session: str = field(repr=False)
    version: str = ""
    server: str = field(default="", repr=False)
    expires: int = 0

    def matches(self, g):
        c = self.login
        return (c.host, c.name, c.port, c.user) == (g.host, g.name, g.port, g.user)

    def public(self):
        c = self.login
        return dict(
            host=c.host, name=c.name, user=c.user, port=c.port, version=self.version, connected=True
        )

    @property
    def summary(self):
        c = self.login
        return f"{c.user}@{c.host}:{c.port}/{c.name}"

    @asynccontextmanager
    async def cursor(self):
        cfg = self.login
        conn = None
        try:
            async with asyncio.timeout(20):
                conn = await connect(
                    host=cfg.host,
                    port=cfg.port,
                    db=cfg.name,
                    user=cfg.user,
                    password=cfg.password.get_secret_value(),
                    charset="utf8mb4",
                    autocommit=True,
                    local_infile=False,
                    connect_timeout=5,
                    cursorclass=aiomysql.DictCursor,
                )
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SET SESSION lock_wait_timeout = 4, SESSION max_execution_time = 5000"
                    )
                    await cur.execute(
                        "SELECT DATABASE() AS db, @@server_uuid AS server_id, VERSION() AS version"
                    )
                    info = await cur.fetchone()
                    if info["db"].casefold() != cfg.name.casefold() or (
                        self.server and self.server != info["server_id"]
                    ):
                        raise ValueError("数据库实例已变化，请重新连接")
                    self.version = info["version"]
                    self.server = info["server_id"]
                    await cur.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema=DATABASE() AND table_name IN ('swarm_bindings','swarm_reports','swarm_rounds') LIMIT 1"
                    )
                    if await cur.fetchone():
                        raise ValueError("禁止将 GPTBot 数据库用于成员任务")
                    yield cur
        except ssl.SSLError:
            raise ValueError("MySQL TLS 验证失败，请核对证书和主机名") from None
        except (MySQLError, TimeoutError, OSError, RuntimeError) as exc:
            if isinstance(exc.__cause__, ssl.SSLError):
                raise ValueError("MySQL TLS 验证失败，请核对证书和主机名") from None
            # Driver exceptions may contain submitted SQL, login names, paths or data.
            code = (
                exc.args[0]
                if isinstance(exc, MySQLError) and exc.args and type(exc.args[0]) is int
                else 0
            )
            if code in (1044, 1045, 1049, 1142):
                raise ValueError(f"MySQL 拒绝访问或库不存在（{code}），请检查授权") from None
            if code in (1050, 1060, 1061, 1064, 1072, 1845, 1846, 4092):
                raise ValueError(f"MySQL 未接受这条结构变更（{code}），请核对结构与版本") from None
            raise ValueError(
                "数据库连接或操作未完成。若已批准变更，请先核实实际表结构，勿直接重试"
            ) from None
        finally:
            if conn is not None:
                conn.close()


def connection(store, rid, session):
    link = store.database_links.get(rid)
    if link and link.expires and link.expires <= now():
        store.database_links.pop(rid, None)
        return None
    return link if link and link.session == session else None


async def bind(store, rid, session, login, expires):
    if login.name.casefold() == store.internal_db.casefold():
        raise ValueError("禁止将 GPTBot 数据库用于成员任务")
    link = Target(login, session, expires=expires)
    async with link.cursor():
        pass
    # Authentication may have expired or been revoked while MySQL connected.
    if not await store.all(
        "SELECT 1 FROM sessions WHERE digest=%s AND expires>%s", (session, now())
    ):
        raise ValueError("本次登录已失效，请重新登录")
    store.database_links[rid] = link
    # A timer holds only the session digest. Revocation can release the password immediately.
    asyncio.get_running_loop().call_later(
        max(0, (expires - now()) / 1000) + 0.1, connection, store, rid, session
    )
    return link.public()


async def structure(cur, table):
    await cur.execute(
        "SELECT TABLE_TYPE AS kind, ENGINE AS engine FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",
        (table,),
    )
    info = await cur.fetchone()
    if not info:
        return None
    if info["kind"] != "BASE TABLE" or info["engine"] != "InnoDB":
        raise ValueError("仅允许访问 InnoDB 普通表")
    await cur.execute("SHOW CREATE TABLE " + quoted(table))
    return (await cur.fetchone())["Create Table"]


async def read(link, statement):
    if statement.write:
        raise ValueError("结构变更必须先审批")
    async with link.cursor() as cur:
        if statement.table and await structure(cur, statement.table) is None:
            raise ValueError("找不到指定的 InnoDB 表")
        if statement.kind == "tables":
            await cur.execute(
                "SELECT TABLE_NAME AS table_name FROM information_schema.tables "
                "WHERE table_schema=DATABASE() AND TABLE_TYPE='BASE TABLE' "
                "AND ENGINE='InnoDB' ORDER BY TABLE_NAME LIMIT 101"
            )
        else:
            await cur.execute(statement.sql)
        rows = await cur.fetchmany(101)
        output = json.dumps(list(rows[:100]), ensure_ascii=False, default=str)
        return output[:12000] + (
            "（仅返回前 100 行、12000 字）" if len(rows) > 100 or len(output) > 12000 else ""
        )


async def preflight(link, statement):
    if not statement.write:
        raise ValueError("当前 SQL 不是结构变更")
    async with link.cursor() as cur:
        before = await structure(cur, statement.table)
        if statement.kind == "create" and before is not None:
            raise ValueError("目标表已存在，未执行建表")
        if statement.kind != "create" and not before:
            raise ValueError("目标表不存在，未提交变更")
        return before


async def apply(link, statement, before, check):
    """Called only by a claimed, single-use ticket. Never retry an uncertain DDL."""
    if not statement.write or (statement.kind == "create") != (before is None):
        raise ValueError("变更与预检结果不一致")
    async with link.cursor() as cur:
        if await structure(cur, statement.table) != before:
            raise ValueError("审批期间表结构发生变化，已取消变更")
        await check()
        await cur.execute(statement.sql)
        after = await structure(cur, statement.table)
        if (
            not after
            or after == before
            or (statement.object_name and quoted(statement.object_name) not in after)
        ):
            raise ValueError("已发送语句，但未确认最终表结构，请核对后再操作")
        return "已执行一次并回读结构。\n" + after[:6500]
