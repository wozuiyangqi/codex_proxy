"""Local web identities. These sessions are unrelated to the Codex login."""

import asyncio
import hashlib
import secrets
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from typing import Annotated

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints
from starlette.requests import HTTPConnection

from .db import DuplicateKey, now
from .migration import OWNER

COOKIE = "swarm_session"
LIFETIME = 12 * 3600
Username = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=32, pattern=r"^[\p{L}\p{N}_.-]+$"
    ),
]
Password = Annotated[SecretStr, Field(min_length=8, max_length=128)]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Username
    password: Password


class Setup(Credentials):
    code: SecretStr = Field(max_length=100)


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    previous: Password
    password: Password


def hash_password(password):
    return Argon2id(
        salt=secrets.token_bytes(16), length=32, iterations=3, lanes=1, memory_cost=32768
    ).derive_phc_encoded(password.encode())


def matches(password, encoded):
    try:
        Argon2id.verify_phc_encoded(password.encode(), encoded)
    except ValueError, InvalidKey:
        return False
    return True


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Session:
    id: int
    username: str
    expires: int
    digest: str

    def public(self):
        return {"id": self.id, "username": self.username, "owner": self.id == OWNER}


class Accounts:
    def __init__(self, store, jobs=None):
        self.store = store
        self.jobs = jobs if jobs is not None else {}
        self.router = APIRouter(prefix="/api/auth")
        self.router.get("/status")(self.status)
        for name in ("setup", "login", "logout", "create", "password"):
            self.router.post("/" + name)(getattr(self, name))
        self.subscribers: dict[asyncio.Queue, Session] = {}
        self.hash_slots = asyncio.Semaphore(2)
        self.failures = deque()
        self.dummy = hash_password(secrets.token_hex(24))

    async def compute(self, fn, *args):
        async with self.hash_slots:
            return await asyncio.to_thread(fn, *args)

    def throttle(self, name):
        tick = time.monotonic()
        while self.failures and self.failures[0][0] < tick - 60:
            self.failures.popleft()
        key = name.casefold()
        if len(self.failures) >= 40 or sum(n == key for _, n in self.failures) >= 8:
            raise HTTPException(429, "尝试过于频繁，请稍后再试")
        self.failures.append((tick, key))

    def success(self, name):
        self.failures = deque((t, n) for t, n in self.failures if n != name.casefold())

    async def identify(self, conn: HTTPConnection):
        token = conn.cookies.get(COOKIE)
        if not token:
            return None
        rows = await self.store.all(
            "SELECT u.id,u.username,s.expires FROM sessions s JOIN users u ON s.user_id=u.id "
            "WHERE s.digest=%s AND s.expires>%s",
            (digest(token), now()),
        )
        if not rows:
            return None
        expected = conn.headers.get("x-swarm-user") or conn.query_params.get("user")
        if expected is not None and expected != str(rows[0]["id"]):
            return None
        return Session(**rows[0], digest=digest(token))

    async def require(self, request: Request):
        user = await self.identify(request)
        if user is None:
            raise HTTPException(401, "请重新登录")
        return user

    @staticmethod
    def terminate(queue, code):
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(code)

    def disconnect(self, *, uid=None, key=None):
        if (hub := getattr(self.store, "screen", None)) and (uid == OWNER or key):
            hub.revoke(session=None if uid == OWNER else key)
        for job in list(self.jobs.values()):
            if uid == OWNER or key and getattr(job, "session_id", None) == key:
                if command_gate := getattr(getattr(job, "tools", None), "commands", None):
                    command_gate.revoke()
        for room, link in list(getattr(self.store, "database_links", {}).items()):
            if uid == OWNER or link.session == key:
                self.store.database_links.pop(room, None)
        for queue, session in self.subscribers.copy().items():
            if session.id == uid or session.digest == key:
                self.subscribers.pop(queue)
                self.terminate(queue, 4401)

    async def status(self, request: Request):
        user = await self.identify(request)
        pending = not user and bool(
            await self.store.all(
                "SELECT 1 FROM users WHERE id=%s AND password_hash IS NULL", (OWNER,)
            )
        )
        result = {"user": user.public() if user else None, "setup": pending}
        if pending:
            result["setup_path"] = self.store.setup_file
        return result

    async def issue(self, user, request, response):
        token = secrets.token_urlsafe(32)
        expires = now() + LIFETIME * 1000
        previous = digest(request.cookies.get(COOKIE, ""))
        async with self.store.transaction() as cur:
            # A password reset racing a successful verification must invalidate that login.
            await cur.execute(
                "SELECT password_hash FROM users WHERE id=%s FOR UPDATE", (user["id"],)
            )
            if (await cur.fetchone())["password_hash"] != user["password_hash"]:
                raise HTTPException(401, "密码已更改，请重新登录")
            await cur.execute(
                "DELETE FROM sessions WHERE digest=%s OR expires<=%s", (previous, now())
            )
            await cur.execute(
                "INSERT INTO sessions(digest,user_id,expires) VALUES(%s,%s,%s)",
                (digest(token), user["id"], expires),
            )
        self.disconnect(key=previous)
        response.set_cookie(
            COOKIE, token, httponly=True, samesite="strict", max_age=LIFETIME, path="/"
        )
        self.success(user["username"])
        return Session(user["id"], user["username"], expires, digest(token)).public()

    async def setup(self, data: Setup, request: Request, response: Response):
        self.throttle("!setup")
        try:
            expected = await asyncio.to_thread(self.store.setup_path.read_text)
        except FileNotFoundError:
            raise HTTPException(409, "已完成首次设置，请登录") from None
        code = data.code.get_secret_value().strip().encode()
        if not code or not secrets.compare_digest(expected.strip().encode(), code):
            raise HTTPException(403, "初始化码有误，请查看本机文件")
        encoded = await self.compute(hash_password, data.password.get_secret_value())
        async with self.store.transaction() as cur:
            await cur.execute(
                "UPDATE users SET username=%s,password_hash=%s WHERE id=%s AND password_hash IS NULL",
                (data.username, encoded, OWNER),
            )
            if cur.rowcount != 1:
                raise HTTPException(409, "已完成首次设置，请登录")
        self.success("!setup")
        with suppress(OSError):
            await asyncio.to_thread(self.store.setup_path.unlink, missing_ok=True)
        return await self.issue(
            dict(id=OWNER, username=data.username, password_hash=encoded), request, response
        )

    async def login(self, data: Credentials, request: Request, response: Response):
        self.throttle(data.username)
        rows = await self.store.all(
            "SELECT id,username,password_hash FROM users WHERE username=%s", (data.username,)
        )
        encoded = rows[0]["password_hash"] if rows else None
        verified = await self.compute(
            matches, data.password.get_secret_value(), encoded or self.dummy
        )
        if not verified or not encoded:
            raise HTTPException(401, "用户名或密码不正确")
        return await self.issue(rows[0], request, response)

    async def logout(self, request: Request, response: Response):
        await self.require(request)
        key = digest(request.cookies.get(COOKIE, ""))
        await self.store.execute("DELETE FROM sessions WHERE digest=%s", (key,))
        self.disconnect(key=key)
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
        return {"ok": True}

    async def create(self, data: Credentials, request: Request):
        actor = await self.require(request)
        if actor.id != OWNER:
            raise HTTPException(403, "只有本机管理员可以创建用户")
        encoded = await self.compute(hash_password, data.password.get_secret_value())
        try:
            uid = await self.store.create_user(data.username, encoded)
        except DuplicateKey as exc:
            raise HTTPException(409, "用户名已存在") from exc
        return {"id": uid, "username": data.username}

    async def password(self, data: Change, request: Request, response: Response):
        actor = await self.require(request)
        self.throttle(actor.username)
        row = (await self.store.all("SELECT password_hash FROM users WHERE id=%s", (actor.id,)))[0]
        if not await self.compute(matches, data.previous.get_secret_value(), row["password_hash"]):
            raise HTTPException(400, "当前密码不正确")
        encoded = await self.compute(hash_password, data.password.get_secret_value())
        async with self.store.transaction() as cur:
            await cur.execute(
                "UPDATE users SET password_hash=%s WHERE id=%s AND password_hash=%s",
                (encoded, actor.id, row["password_hash"]),
            )
            if cur.rowcount != 1:
                raise HTTPException(409, "密码已更改，请重新登录")
            await cur.execute("DELETE FROM sessions WHERE user_id=%s", (actor.id,))
        self.disconnect(uid=actor.id)
        self.success(actor.username)
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
        return {"ok": True}
