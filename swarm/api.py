"""Loopback-only UI and API. Run one worker; accounts stay in Codex."""

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager, suppress
from functools import partial
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import (
    catalog,
    devtools,
    features,
    files,
    meeting_notes,
    meetings,
    mysql_work,
    reports,
    routing,
    screen,
)
from .auth import Accounts, Session
from .browser import Grant, local_site
from .codex import MAX_NATIVE, Codex
from .db import ASSETS, BINDING, DuplicateKey, Store, UploadConflict, encode, now
from .engine import Batch, failure, history_text
from .maven import Grant as MavenGrant
from .scenarios import SCENARIOS
from .screen import Mode as ScreenMode
from .supervision import MAX_MEMBERS, Dependency, Rule, validate_dependencies, validate_rules

logger = logging.getLogger(__name__)
store = Store()
jobs = {}
accounts = Accounts(store, jobs)
Current = Annotated[Session, Depends(accounts.require)]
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
    store.meetings = meetings.Library(store, send)
    try:
        await store.meetings.open()
        yield
    finally:
        await store.meetings.close()
        tasks = list(jobs.values())
        for job in tasks:
            job.cancel()
        await asyncio.gather(*(j.task for j in tasks), return_exceptions=True)
        await store.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(accounts.router)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    if request.url.path.endswith("/database"):
        return JSONResponse(
            {"detail": "请核对 MySQL 主机、库名、账号、端口和密码，不支持系统库或应用库"},
            status_code=422,
        )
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
        "object-src 'none'; base-uri 'none'; form-action 'self'; img-src 'self' data: blob:; "
        "media-src 'self' blob:"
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
    browser: Grant = Field(default_factory=Grant)
    screen: ScreenMode = "none"
    shell: Literal["none", "read", "confirm"] = "none"
    maven: MavenGrant = Field(default_factory=MavenGrant)
    conda: devtools.CondaGrant = Field(default_factory=devtools.CondaGrant)
    ssh: devtools.SshGrant = Field(default_factory=devtools.SshGrant)
    database: mysql_work.Grant = Field(default_factory=mysql_work.Grant)

    @model_validator(mode="after")
    def check_terminal(self):
        if self.shell != "none" and self.access == "none":
            raise ValueError("请先授予项目读取权限")
        if self.maven.mode != "none" and self.access == "none":
            raise ValueError("执行 Maven 需要先授予项目读取权限")
        if self.maven.mode == "auto" and self.access not in {"auto", "develop"}:
            raise ValueError("Maven 无人值守需要项目自动写入权限")
        if self.conda.mode != "none" and self.access == "none":
            raise ValueError("执行 Conda 需要先授予项目读取权限")
        return self


class Preferences(Input):
    limit: int = Field(default=3, ge=1, le=10)
    single_limit: int = Field(default=reports.ONE_LIMIT, ge=200, le=20000)
    round_limit: int = Field(default=reports.ROUND_LIMIT, ge=400, le=100000)


class Question(Preferences):
    request_id: UUID
    screen_id: Uploaded | None = None
    text: str = Field(default="", max_length=12000)
    attachments: list[Uploaded] = Field(default_factory=list, max_length=files.MAX_FILES)
    output: Literal["auto", "inline", "word"] = "auto"
    maven_change: bool = False
    maven_diagnostics: bool = False
    mode: Literal[
        "parallel", "review", "debate", "native", "supervise", "workflow", "auto", "maven"
    ] = "parallel"
    dependencies: list[Dependency] = Field(default_factory=list, max_length=90)
    supervisor_id: int | None = Field(default=None, gt=0, strict=True)
    rules: list[Rule] | None = Field(default=None, min_length=1, max_length=90)
    supervision_revision: int | None = Field(default=None, ge=0, strict=True)
    members: list[int] = Field(default_factory=list, max_length=50)
    native_count: int = Field(default=3, ge=1, le=MAX_NATIVE)


class SupervisionSettings(Input):
    revision: int = Field(ge=0, strict=True)
    rules: list[Rule] = Field(max_length=90)


def checked_graph(rules, people, *, exact=True):
    try:
        return [r.model_dump() for r in validate_rules(rules, people, exact=exact)]
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def check_room(rid: int, user: Current, request: Request):
    rows = await store.all("SELECT scenario FROM rooms WHERE id=%s AND owner_id=%s", (rid, user.id))
    if not rows:
        raise HTTPException(404, "群聊不存在")
    request.state.scenario = SCENARIOS.get(rows[0]["scenario"])
    return user


Owner = Annotated[Session, Depends(check_room)]
app.include_router(features.routes(store, Current, Owner, jobs, mutate, send))
app.include_router(meetings.routes(store, Owner))
app.include_router(meeting_notes.routes(store, Owner))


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
    link = mysql_work.connection(store, rid, user.digest)
    return dict(
        screen=store.screen.state(rid, user) if store.screen else {"available": False},
        database=link.public() if link else {"connected": False},
        members=members,
        messages=rows,
        busy=bool(job),
        workspace=project["path"] if project else "",
        supervision=await store.supervision(rid),
    )


@app.get("/api/rooms/{rid}/supervision")
async def get_supervision(user: Owner, rid: int):
    return await store.supervision(rid)


@app.put("/api/rooms/{rid}/supervision")
async def save_supervision(user: Owner, rid: int, data: SupervisionSettings):
    async with mutate:
        if rid in jobs:
            raise HTTPException(409, "请等本轮结束再修改监督关系")
        rules = (
            checked_graph(data.rules, await store.members(rid), exact=False) if data.rules else []
        )
        config = dict(rules=rules, needs_review=False)
        async with store.transaction() as cur:
            await cur.execute(
                "SELECT revision FROM swarm_supervision WHERE room=%s FOR UPDATE", (rid,)
            )
            row = await cur.fetchone()
            if data.revision != (row["revision"] if row else 0):
                raise HTTPException(409, "监督关系已变化，请重新打开设置")
            if row:
                await cur.execute(
                    "UPDATE swarm_supervision SET revision=revision+1,config=%s WHERE room=%s",
                    (encode(config), rid),
                )
            else:
                await cur.execute(
                    "INSERT INTO swarm_supervision(room,revision,config) VALUES(%s,1,%s)",
                    (rid, encode(config)),
                )
        saved = dict(revision=data.revision + 1, **config)
        send(user.id, rid, {"type": "supervision", "data": saved})
        return saved


@app.get("/api/rooms/{rid}/history")
async def older(user: Owner, rid: int, before: int):
    return await store.history(rid, before)


def check_browser(user, request, sites):
    for site in sites:
        if local_site(site):
            catalog.admin(user)
            if urlsplit(site).port == request.url.port:
                raise HTTPException(422, "不能将 GPTBot 本机服务设为浏览器目标")


async def write_person(user, rid, data, request, mid=None):
    async with mutate, store.change_lock:
        members = await store.members(rid)
        if data.name in ("全员", "所有人", "总指挥", "我"):
            raise HTTPException(422, "此昵称已被保留")
        if data.tests and data.access == "none":
            raise HTTPException(422, "需要先允许成员访问项目才能申请测试")
        check_browser(user, request, data.browser.sites)
        if (
            data.shell != "none"
            or data.database.mode != "none"
            or data.screen != "none"
            or data.maven.mode != "none"
            or data.conda.mode != "none"
            or data.ssh.mode != "none"
        ):
            catalog.admin(user)
        if data.database.mode != "none":
            link = mysql_work.connection(store, rid, user.digest)
            existing = next((p for p in members if p["id"] == mid), {})
            if (not link or not link.matches(data.database)) and (
                mysql_work.Grant.model_validate(existing.get("database") or {}) != data.database
            ):
                raise HTTPException(409, "请先在本群连接对应授权库，再授予成员数据库权限")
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
        if store.screen:
            store.screen.revoke(room=rid, member=mid)
        send(user.id, rid, {"type": "members", "data": await store.members(rid)})
        return {"id": mid}


@app.post("/api/rooms/{rid}/members")
async def add_person(user: Owner, rid: int, data: Person, request: Request):
    return await write_person(user, rid, data, request)


@app.put("/api/rooms/{rid}/members/{mid}")
async def edit_person(user: Owner, rid: int, mid: int, data: Person, request: Request):
    return await write_person(user, rid, data, request, mid)


@app.delete("/api/rooms/{rid}/members/{mid}")
async def remove_person(user: Owner, rid: int, mid: int):
    async with mutate, store.change_lock:
        if store.screen:
            store.screen.revoke(room=rid, member=mid)
        pruned = False
        async with store.transaction() as cur:
            await cur.execute("DELETE FROM members WHERE room=%s AND id=%s", (rid, mid))
            if cur.rowcount:
                pruned = await store.prune_supervision(cur, rid, mid)
                await cur.execute("DELETE FROM swarm_bindings WHERE member_id=%s", (mid,))
                await cur.execute(
                    "UPDATE swarm_actions SET status='expired' WHERE member_id=%s AND room=%s AND status='pending'",
                    (mid, rid),
                )
        if job := jobs.get(rid):
            await job.remove(member=mid)
        if pruned:
            send(user.id, rid, {"type": "supervision", "data": await store.supervision(rid)})
        send(user.id, rid, {"type": "members", "data": await store.members(rid)})
        return {"ok": True}


def finished(job, task):
    if job.window_share:
        job.window_share.close()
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
        if (data.maven_change or data.maven_diagnostics) and data.mode != "maven":
            raise HTTPException(422, "仅 Maven 无人值守支持逐模块修改和只读诊断选项")
        if data.mode == "maven":
            catalog.admin(user)
            if len(data.members) != 1 or data.screen_id:
                raise HTTPException(422, "请选择一位 Maven 执行成员并结束窗口共享")
            worker = next((p for p in people if p["id"] in selected), {})
            if worker.get("maven", {}).get("mode") != "auto" or worker.get("access") not in {
                "auto",
                "develop",
            }:
                raise HTTPException(422, "请先为本成员授权项目自动写入和 Maven 无人值守")
            if not data.text.strip() and not data.maven_change:
                data.text = (
                    "逐模块执行 Maven 验证，修复编译和测试失败，保持对外接口及入参出参不变。"
                )
        sharing = None
        if data.screen_id:
            catalog.admin(user)
            if not store.screen:
                raise HTTPException(409, screen.UNAVAILABLE)
            try:
                sharing = store.screen.require(rid, user, data.screen_id)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
        if data.mode == "auto":
            if not selected:
                try:
                    selected = set(routing.mentions(data.text, people))
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
            if not selected and sharing:
                selected = {sharing.member}
            if selected:
                data.mode = "parallel"  # Explicit recipients always take priority.
            else:
                selected = {p["id"] for p in people}
        if data.dependencies and data.mode != "workflow":
            raise HTTPException(422, "只有任务编排支持设置执行顺序")
        if data.mode == "workflow":
            if (
                data.supervisor_id is not None
                or len(data.members) != len(selected)
                or data.supervision_revision is not None
                or len(selected) > MAX_MEMBERS
            ):
                raise HTTPException(
                    422, f"任务编排请指定本轮关系，并选择不超过 {MAX_MEMBERS} 位不同的成员"
                )
        elif data.mode == "supervise":
            if data.rules is not None:
                if data.supervisor_id is not None or len(data.members) != len(selected):
                    raise HTTPException(422, "请使用唯一的成员与监督关系")
            elif (
                data.supervision_revision is not None
                or len(data.members) != 2
                or len(selected) != 2
                or data.supervisor_id not in selected
            ):
                raise HTTPException(422, "请选择两位不同的成员担任监督人和执行人")
        elif (
            data.supervisor_id is not None
            or data.rules is not None
            or data.supervision_revision is not None
        ):
            raise HTTPException(422, "请在实时监督或任务编排中指定监督关系")
        if data.mode == "native" and len(selected) > MAX_NATIVE:
            raise HTTPException(422, f"原生蜂群一次最多点名 {MAX_NATIVE} 位成员")
        if data.mode == "native" and not selected:
            people = []
        else:
            people = [p for p in people if p["id"] in selected]
            if not people or len(people) != len(selected):
                raise HTTPException(409, "请重新选择发言成员")
            if data.mode == "supervise" and data.rules is None:
                people.sort(key=lambda p: p["id"] != data.supervisor_id)
            if data.rules is not None:
                rules = checked_graph(data.rules, people, exact=data.mode != "workflow")
                if data.supervision_revision is not None:
                    saved = await store.supervision(rid)
                    if (
                        saved["revision"] != data.supervision_revision
                        or saved["needs_review"]
                        or (saved["revision"] and saved["rules"] != rules)
                    ):
                        raise HTTPException(409, "监督关系已变更，请核对后再发送")
            if data.mode in ("debate", "review") and len(people) < 2:
                raise HTTPException(422, "此模式至少需要两位成员")
        if not data.text and not data.attachments:
            raise HTTPException(422, "请输入问题或选择附件")
        attachments = await files.selected_files(store, rid, data.attachments)
        for person in people:
            check_browser(user, request, (person.get("browser") or {}).get("sites", []))
        roster = {str(p["id"]): encode(p) for p in people} if data.mode == "parallel" else {}
        project = None if data.mode == "auto" else await catalog.bind(store, user.id, rid, people)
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
        job.maven_change = data.maven_change
        if data.maven_diagnostics and job.maven_run:
            job.maven_run.enable_diagnostics()
        job.owner_id = user.id
        job.session_id = user.digest
        if data.mode == "workflow":
            try:
                job.dependencies = validate_dependencies(data.dependencies, people)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        if job.supervision:
            job.supervision.rules = data.rules
        if data.mode == "parallel":
            job.snapshot = dict(
                roster=roster,
                context=context,
                limit=data.limit,
                attachments=data.attachments,
                workspace=await store.workspace(rid),
                profiles={
                    str(p["id"]): p["_profile"].revision for p in people if p.get("_profile")
                },
            )
        job.project = project
        job.files = attachments
        job.output = data.output
        job.single_limit = data.single_limit
        job.round_limit = data.round_limit
        if sharing:
            try:
                await store.screen.attach(job, data.screen_id)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            except (TimeoutError, OSError) as exc:
                raise HTTPException(409, "窗口未能连接，请重新选择") from exc
        try:
            await job.prepare()
        except UploadConflict as exc:
            if sharing:
                sharing.close()
            raise HTTPException(409, "附件已过期或已被发送，请重新选择") from exc
        except BaseException:
            if sharing:
                sharing.close()
            raise
        jobs[rid] = job
        send(user.id, rid, {"type": "busy", "data": True})
        job.task = asyncio.create_task(job.run(gate))
        job.task.add_done_callback(lambda task: finished(job, task))
        return {"batch": request_id}


class Retry(Input):
    request_id: UUID
    revision: int = Field(ge=1, strict=True)
    members: list[Annotated[int, Field(gt=0, strict=True)]] = Field(min_length=1, max_length=50)


@app.get("/api/rooms/{rid}/batches/{batch}/reports/{revision}")
async def batch_report(user: Owner, rid: int, batch: UUID, revision: int):
    if not 1 <= revision < 2**63:
        raise HTTPException(404, "报告版本不存在")
    key = (rid, str(batch))
    records = await store.all(
        "SELECT s.info FROM swarm_rounds r JOIN swarm_reports s "
        "ON s.room=r.room AND s.batch=r.batch "
        "WHERE r.room=%s AND r.batch=%s AND r.revision=%s "
        "UNION ALL SELECT previous_report AS info FROM swarm_retry_requests "
        "WHERE room=%s AND batch=%s AND revision-1=%s",
        (*key, revision, *key, revision),
    )
    if not records:
        raise HTTPException(404, "报告版本不存在")
    rows = await store.all(
        "SELECT m.id,m.member,m.name,m.status,m.content,m.detail FROM swarm_attempts a "
        "JOIN messages m ON m.id=a.msg AND m.room=a.room AND m.batch=a.batch "
        "WHERE a.room=%s AND a.batch=%s AND a.revision<=%s ORDER BY a.revision,m.id",
        (*key, revision),
    )
    latest = {row["member"]: row for row in rows}
    if not latest or any(row["status"] in ("running", "queued") for row in latest.values()):
        raise HTTPException(409, "报告尚未完成")
    return dict(
        batch=key[1],
        revision=revision,
        report=json.loads(records[0]["info"]),
        answers=list(latest.values()),
    )


@app.post("/api/rooms/{rid}/batches/{batch}/retry")
async def retry_batch(user: Owner, rid: int, batch: UUID, data: Retry, request: Request):
    key = (rid, str(batch))
    token = str(data.request_id)
    selected = set(data.members)
    if len(selected) != len(data.members):
        raise HTTPException(422, "成员重复")
    selection = encode(sorted(selected))
    revision = data.revision + 1
    result = dict(batch=key[1], revision=revision, members=sorted(selected))
    async with mutate:
        seen = await store.all(
            "SELECT revision,selection FROM swarm_retry_requests WHERE room=%s AND batch=%s AND request_id=%s",
            (*key, token),
        )
        if seen:
            if seen[0]["revision"] != revision or seen[0]["selection"] != selection:
                raise HTTPException(409, "请求编号已用于其他参数")
            return result
        if rid in jobs:
            raise HTTPException(409, "本群仍在回复")
        rounds = await store.all(
            "SELECT r.revision,r.snapshot,s.info FROM swarm_rounds r JOIN swarm_reports s "
            "ON s.room=r.room AND s.batch=r.batch WHERE r.room=%s AND r.batch=%s",
            key,
        )
        if not rounds:
            raise HTTPException(404, "未找到可重试的并行轮次")
        record = rounds[0]
        if record["revision"] != data.revision:
            raise HTTPException(409, "轮次版本已变化")
        snap = json.loads(record["snapshot"])
        plan = json.loads(record["info"])
        rows = await store.all(
            "SELECT * FROM messages WHERE room=%s AND batch=%s ORDER BY id",
            key,
        )
        states = {m["member"]: m["status"] for m in rows if m["step"] == 1}
        if (
            not rows
            or rows[0]["step"]
            or any(states.get(i) not in ("failed", "interrupted") for i in selected)
        ):
            raise HTTPException(409, "仅能重试失败或中断的成员")
        people = [p for p in await store.members(rid) if p["id"] in selected]
        if (
            len(people) != len(selected)
            or any(
                (BINDING | json.loads(snap["roster"].get(str(p["id"]), "{}"))) != p for p in people
            )
            or await store.workspace(rid) != snap["workspace"]
        ):
            raise HTTPException(409, "成员或项目配置已变化")
        project = await catalog.bind(store, user.id, rid, people)
        for p in people:
            check_browser(user, request, (p.get("browser") or {}).get("sites", []))
            profile = p.get("_profile")
            if (profile.revision if profile else None) != snap["profiles"].get(str(p["id"])):
                raise HTTPException(409, "成员指令已变化")
        uploads = await store.all(
            "SELECT file_id,info FROM swarm_uploads WHERE room=%s AND msg=%s",
            (rid, rows[0]["id"]),
        )
        by_id = {u["file_id"]: json.loads(u["info"]) for u in uploads}
        if set(by_id) != set(snap["attachments"]):
            raise HTTPException(409, "原附件不可用")
        try:
            async with Codex() as client:
                rate = (await client.rpc("account/rateLimits/read", {}, timeout=7))["rateLimits"]
            usage = [rate[k]["usedPercent"] for k in ("primary", "secondary") if rate.get(k)]
            if not usage or not all(isinstance(x, (int, float)) for x in usage):
                raise ValueError
        except Exception as exc:
            raise HTTPException(503, "无法核实额度") from exc
        if max(usage) >= 100:
            raise HTTPException(429, "可用额度不足")
        prefs = await preferences(user)
        limit = min(snap["limit"], prefs.limit) if prefs else snap["limit"]
        job = Batch(
            store,
            partial(send, user.id),
            rid,
            "parallel",
            rows[0]["content"],
            people,
            snap["context"],
            limit,
        )
        job.batch = key[1]
        job.owner_id = user.id
        job.session_id = user.digest
        job.project = project
        job.files = [by_id[i] for i in snap["attachments"]]
        job.report = reports.plan(
            job.question,
            "parallel",
            len(states),
            job.files,
            plan["output"],
            plan["single"],
            plan["total"],
        )
        if "chain" in plan:
            job.report["chain"] = plan["chain"] | {"limit": limit}
        try:
            await job.prepare_retry(rows[0], token, revision, selection)
        except UploadConflict as exc:
            raise HTTPException(409, "轮次版本已变化") from exc
        jobs[rid] = job
        send(user.id, rid, {"type": "busy", "data": True})
        job.task = asyncio.create_task(job.run(gate))
        job.task.add_done_callback(lambda task: finished(job, task))
        return result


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
