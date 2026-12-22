"""Loopback-only UI and API. Run one worker; accounts stay in Codex."""

import asyncio
import logging
import re
from contextlib import asynccontextmanager, suppress
from functools import partial
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import catalog, features, files, reports
from .auth import Accounts, Session
from .codex import MAX_NATIVE, Codex
from .db import ASSETS, BINDING, DuplicateKey, Store, UploadConflict, encode, now
from .engine import Batch, failure, history_text
from .scenarios import SCENARIOS

logger = logging.getLogger(__name__)
store = Store()
accounts = Accounts(store)
Current = Annotated[Session, Depends(accounts.require)]
jobs = {}
mutate = asyncio.Lock()
gate = asyncio.Lock()


def send(uid, room, event):
    frame = dict(event, room=room)
    for queue, session in accounts.subscribers.copy().items():
        if session.id != uid:
            continue
        if queue.full() or session.expires <= now():
            accounts.subscribers.pop(queue)
            accounts.terminate(queue, 1013 if queue.full() else 4401)
        else:
            queue.put_nowait(frame)


@asynccontextmanager
async def lifespan(app):
    await store.open()
    try:
        yield
    finally:
        tasks = list(jobs.values())
        for job in tasks:
            job.cancel()
        await asyncio.gather(*(j.task for j in tasks), return_exceptions=True)
        await store.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(accounts.router)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/api/auth/"):
        # The default validation response includes the rejected input.
        return JSONResponse(
            {"detail": "用户名限 1–32 位中文、字母、数字或 _ . -，密码需 8–128 位"},
            status_code=422,
        )
    return await request_validation_exception_handler(request, exc)


def local(headers, ws=False):
    host = headers.get("host", "")
    origin = headers.get("origin")
    return bool(
        re.fullmatch(r"(127\.0\.0\.1|localhost)(:\d{1,5})?", host)
        and (origin == f"http://{host}" or (not ws and origin is None))
    )


@app.middleware("http")
async def restrict(request: Request, call_next):
    if not local(request.headers) or (
        request.url.path.startswith("/api/") and request.headers.get("x-swarm-local") != "1"
    ):
        return JSONResponse({"detail": "只允许从本机群聊页面访问"}, status_code=403)
    if request.method == "POST" and request.url.path.endswith("/attachments"):
        length = request.headers.get("content-length", "")
        if not length.isdigit() or int(length) > files.FILE_LIMIT + 65536:
            return JSONResponse({"detail": "单个文件不能超过 20 MiB"}, status_code=413)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; connect-src 'self' ws://127.0.0.1:* ws://localhost:*; "
        "script-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; img-src 'self' data: blob:"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class Room(Input):
    name: str = Field(min_length=1, max_length=64)
    seed: bool = True
    scenario: str = Field(default="", max_length=32)


ProfileName = Annotated[str, Field(pattern=catalog.IDENTIFIER)]
Uploaded = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class Person(Input):
    name: str = Field(min_length=1, max_length=32, pattern=r"^[^\s@,，]+$")
    role: str = Field(min_length=1, max_length=48)
    avatar: int = Field(ge=0, le=7)
    prompt: str = Field(max_length=4000, default="")
    model: str = Field(max_length=100, pattern=r"^[a-zA-Z0-9._-]*$", default="")
    effort: Literal["", "none", "minimal", "low", "medium", "high", "xhigh", "ultra"] = ""

    agent: ProfileName | Literal[""] = ""
    skills: list[ProfileName] = Field(default_factory=list, max_length=12)
    access: Literal["none", "read", "propose", "auto", "develop"] = "none"
    tests: bool = False


class Preferences(Input):
    limit: int = Field(default=3, ge=1, le=10)
    single_limit: int = Field(default=reports.ONE_LIMIT, ge=200, le=20000)
    round_limit: int = Field(default=reports.ROUND_LIMIT, ge=400, le=100000)


class Question(Preferences):
    request_id: UUID
    text: str = Field(default="", max_length=12000)
    attachments: list[Uploaded] = Field(default_factory=list, max_length=files.MAX_FILES)
    output: Literal["auto", "inline", "word"] = "auto"
    mode: Literal["parallel", "review", "debate", "native", "supervise"] = "parallel"
    supervisor_id: int | None = Field(default=None, gt=0, strict=True)
    members: list[int] = Field(default_factory=list, max_length=50)
    native_count: int = Field(default=3, ge=1, le=MAX_NATIVE)


async def check_room(rid: int, user: Current, request: Request):
    rows = await store.all("SELECT scenario FROM rooms WHERE id=%s AND owner_id=%s", (rid, user.id))
    if not rows:
        raise HTTPException(404, "群聊不存在")
    request.state.scenario = SCENARIOS.get(rows[0]["scenario"])
    return user


Owner = Annotated[Session, Depends(check_room)]
app.include_router(features.routes(store, Current, Owner, jobs, mutate, send))


@app.get("/api/scenarios")
async def scenarios(user: Current):
    return [scenario.public(key) for key, scenario in SCENARIOS.items()]


@app.get("/api/account")
async def account(user: Current):
    try:
        async with Codex() as c:
            models = (await c.rpc("model/list", {}))["data"]
            choices = [
                dict(
                    id=m["model"],
                    label=m["displayName"],
                    default=m["isDefault"],
                    efforts=[e["reasoningEffort"] for e in m["supportedReasoningEfforts"]],
                )
                for m in models
                if not m.get("hidden")
            ]
            data = {"plan": c.plan, "models": choices, "limits": []}
            with suppress(Exception):
                rate = (await c.rpc("account/rateLimits/read", {}, timeout=7))["rateLimits"]
                data["limits"] = [x for x in (rate.get("primary"), rate.get("secondary")) if x]
            return data
    except Exception as exc:
        raise HTTPException(503, failure(exc)) from exc


@app.get("/api/preferences")
async def preferences(user: Current):
    rows = await store.all("SELECT config FROM swarm_preferences WHERE user_id=%s", (user.id,))
    return Preferences.model_validate_json(rows[0]["config"]) if rows else None


@app.put("/api/preferences")
async def save_preferences(user: Current, data: Preferences):
    await store.execute(
        "REPLACE INTO swarm_preferences(user_id,config) VALUES(%s,%s)",
        (user.id, data.model_dump_json()),
    )
    return data


@app.get("/api/rooms")
async def rooms(user: Current):
    items = await store.all(
        """SELECT r.id,r.name,r.updated,r.scenario, (SELECT COUNT(*) FROM members m WHERE m.room=r.id) AS size,
                              (SELECT SUBSTR(content,1,80) FROM messages msg WHERE msg.room=r.id AND step=0
                               ORDER BY id DESC LIMIT 1) AS preview
                             FROM rooms r WHERE r.owner_id=%s ORDER BY updated DESC,id DESC""",
        (user.id,),
    )
    for item in items:
        item["busy"] = item["id"] in jobs
    return items


@app.post("/api/rooms")
async def new_room(data: Room, user: Current):
    if data.scenario and data.scenario not in SCENARIOS:
        raise HTTPException(422, "未知岗位场景")
    room = await store.create_room(user.id, data.name, data.seed, data.scenario)
    send(user.id, room, {"type": "rooms"})
    return {"id": room}


@app.put("/api/rooms/{rid}")
async def rename(user: Owner, rid: int, data: Room):
    await store.execute("UPDATE rooms SET name=%s,updated=%s WHERE id=%s", (data.name, now(), rid))
    send(user.id, rid, {"type": "rooms"})
    return {"id": rid}


@app.get("/api/rooms/{rid}")
async def get_room(user: Owner, rid: int):
    members = await store.members(rid)
    rows = await store.history(rid)
    job = jobs.get(rid)
    if job:
        by_id = {m["id"]: m for m in rows}
        by_id.update({m["id"]: m.copy() for m in job.rows})
        rows = list(by_id.values())
    project = await store.workspace(rid)
    return dict(
        members=members, messages=rows, busy=bool(job), workspace=project["path"] if project else ""
    )


@app.get("/api/rooms/{rid}/history")
async def older(user: Owner, rid: int, before: int):
    return await store.history(rid, before)


async def write_person(user, rid, data, mid=None):
    async with mutate, store.change_lock:
        members = await store.members(rid)
        if data.name in ("全员", "所有人", "总指挥", "我"):
            raise HTTPException(422, "此昵称已被保留")
        if data.tests and data.access == "none":
            raise HTTPException(422, "需要先允许成员访问项目才能申请测试")
        if mid is not None and not any(m["id"] == mid for m in members):
            raise HTTPException(404, "找不到这位成员")
        if mid is None and len(members) >= 50:
            raise HTTPException(409, "每个群最多 50 位成员")
        if mid and rid in jobs and any(p.get("id") == mid for p in jobs[rid].people):
            raise HTTPException(409, "该成员仍在回复，请先停止本轮或等待结束")
        values = data.model_dump()
        await catalog.bind(store, user.id, rid, [values.copy()])
        opts = {k: values.pop(k) for k in BINDING}
        values.update(room=rid, id=mid)
        try:
            async with store.transaction() as cur:
                if mid is None:
                    await cur.execute(
                        """INSERT INTO members(room,name,role,avatar,prompt,model,effort)
                            VALUES(%(room)s,%(name)s,%(role)s,%(avatar)s,%(prompt)s,%(model)s,%(effort)s)""",
                        values,
                    )
                    mid = cur.lastrowid
                else:
                    await cur.execute(
                        """UPDATE members SET name=%(name)s,role=%(role)s,avatar=%(avatar)s,
                            prompt=%(prompt)s,model=%(model)s,effort=%(effort)s
                            WHERE id=%(id)s AND room=%(room)s""",
                        values,
                    )
                    await cur.execute(
                        "UPDATE swarm_actions SET status='expired' WHERE member_id=%s AND room=%s AND status='pending'",
                        (mid, rid),
                    )
                await cur.execute(
                    "REPLACE INTO swarm_bindings(member_id,config) VALUES(%s,%s)",
                    (mid, encode(opts)),
                )
        except DuplicateKey as e:
            raise HTTPException(409, "群里已有同名成员") from e
        send(user.id, rid, {"type": "members", "data": await store.members(rid)})
        return {"id": mid}


@app.post("/api/rooms/{rid}/members")
async def add_person(user: Owner, rid: int, data: Person):
    return await write_person(user, rid, data)


@app.put("/api/rooms/{rid}/members/{mid}")
async def edit_person(user: Owner, rid: int, mid: int, data: Person):
    return await write_person(user, rid, data, mid)


@app.delete("/api/rooms/{rid}/members/{mid}")
async def remove_person(user: Owner, rid: int, mid: int):
    async with mutate, store.change_lock:
        async with store.transaction() as cur:
            await cur.execute("DELETE FROM members WHERE room=%s AND id=%s", (rid, mid))
            if cur.rowcount:
                await cur.execute("DELETE FROM swarm_bindings WHERE member_id=%s", (mid,))
                await cur.execute(
                    "UPDATE swarm_actions SET status='expired' WHERE member_id=%s AND room=%s AND status='pending'",
                    (mid, rid),
                )
        if job := jobs.get(rid):
            await job.remove(member=mid)
        send(user.id, rid, {"type": "members", "data": await store.members(rid)})
        return {"ok": True}


def finished(job, task):
    if jobs.get(job.room) is job:
        jobs.pop(job.room)
    if not task.cancelled() and (err := task.exception()):
        logger.error("后台任务异常", exc_info=err)
        job.send(job.room, {"type": "error", "detail": "保存消息失败，请检查本机存储"})
    job.send(job.room, {"type": "busy", "data": False})


@app.post("/api/rooms/{rid}/messages")
async def ask(user: Owner, rid: int, data: Question, request: Request):
    async with mutate:
        request_id = str(data.request_id)
        if await store.all(
            "SELECT 1 FROM messages WHERE room=%s AND batch=%s LIMIT 1",
            (rid, request_id),
        ):
            return {"batch": request_id}
        if rid in jobs:
            raise HTTPException(409, "本群仍在回复，请等待或停止本轮")
        people = await store.members(rid)
        selected = set(data.members)
        if data.mode == "supervise":
            if len(data.members) != 2 or len(selected) != 2 or data.supervisor_id not in selected:
                raise HTTPException(422, "请选择两位不同的成员担任监督人和执行人")
        elif data.supervisor_id is not None:
            raise HTTPException(422, "只有实时监督模式可以指定监督人")
        if data.mode == "native" and len(selected) > MAX_NATIVE:
            raise HTTPException(422, f"原生蜂群一次最多点名 {MAX_NATIVE} 位成员")
        if data.mode == "native" and not selected:
            people = []
        else:
            people = [p for p in people if p["id"] in selected]
            if not people or len(people) != len(selected):
                raise HTTPException(409, "请重新选择发言成员")
            if data.mode == "supervise":
                people.sort(key=lambda p: p["id"] != data.supervisor_id)
            if data.mode in ("debate", "review") and len(people) < 2:
                raise HTTPException(422, "此模式至少需要两位成员")
        if not data.text and not data.attachments:
            raise HTTPException(422, "请输入问题或选择附件")
        attachments = await files.selected_files(store, rid, data.attachments)
        project = await catalog.bind(store, user.id, rid, people)
        context = history_text(await store.history(rid, limit=60, completed=True))
        if scenario := request.state.scenario:
            context = f"当前群聊中，提问者担任本公司的{scenario.role}。\n" + context
        job = Batch(
            store,
            partial(send, user.id),
            rid,
            data.mode,
            data.text or "请查看本轮附件，概括可读取的内容并给出建议。",
            people,
            context,
            data.limit,
            data.native_count,
        )
        job.batch = request_id
        job.project = project
        job.files = attachments
        job.output = data.output
        job.single_limit = data.single_limit
        job.round_limit = data.round_limit
        try:
            await job.prepare()
        except UploadConflict as exc:
            raise HTTPException(409, "附件已过期或已被发送，请重新选择") from exc
        jobs[rid] = job
        send(user.id, rid, {"type": "busy", "data": True})
        job.task = asyncio.create_task(job.run(gate))
        job.task.add_done_callback(lambda task: finished(job, task))
        return {"batch": request_id}


@app.post("/api/rooms/{rid}/stop")
async def stop(user: Owner, rid: int, message: int | None = None):
    if job := jobs.get(rid):
        if message is None:
            job.cancel()
        else:
            await job.remove(message=message)
    return {"ok": True}


@app.websocket("/ws")
async def channel(ws: WebSocket):
    if not local(ws.headers, True):
        await ws.close(code=1008)
        return
    session = await accounts.identify(ws)
    if session is None:
        await ws.close(code=4401)
        return
    queue = asyncio.Queue(256)
    accounts.subscribers[queue] = session

    async def read():
        while True:
            await ws.receive_text()

    reader = task = None
    try:
        # Register before rechecking, so logout cannot miss a connecting client.
        if session != await accounts.identify(ws):
            await ws.close(code=4401)
            return
        await ws.accept()
        reader = asyncio.create_task(read())
        while True:
            task = asyncio.create_task(queue.get())
            ready, _ = await asyncio.wait(
                (reader, task),
                return_when=asyncio.FIRST_COMPLETED,
                timeout=max(0, (session.expires - now()) / 1000),
            )
            if reader in ready:
                break
            if not ready or session.expires <= now() or queue not in accounts.subscribers:
                await ws.close(code=4401 if not task.done() or task.result() != 1013 else 1013)
                break
            if isinstance(frame := task.result(), int):
                await ws.close(code=frame)
                break
            await ws.send_json(frame)
    except WebSocketDisconnect, OSError:
        pass
    finally:
        accounts.subscribers.pop(queue, None)
        tasks = [x for x in (reader, task) if x]
        for x in tasks:
            x.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app.mount(
    "/",
    StaticFiles(directory=ASSETS / "frontend" / "dist", html=True, check_dir=False),
    name="web",
)
