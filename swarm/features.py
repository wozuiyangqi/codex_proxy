"""Authenticated endpoints for capabilities, projects, attachments, reviews and Word output."""

import asyncio
import json
import re
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from . import (
    catalog,
    changes,
    delivery,
    files,
    intent,
    maven,
    mysql_work,
    office,
    patches,
    reports,
    screen,
    workspace,
)
from .db import encode

Kind = Literal["agents", "skills"]


class Share(BaseModel):
    revision: str = Field(pattern="^[0-9a-f]{64}$")
    shared: bool


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    path: str = Field(max_length=1600)


class Review(BaseModel):
    approve: bool


class BrowserDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject", "takeover"]


class CommandDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approve: bool


def file_key(value):
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        raise HTTPException(404, "记录不存在")
    return value


def routes(store, Current, Owner, jobs, mutate, send):
    router = APIRouter(prefix="/api")
    retrying = set()

    def screen_hub(user):
        catalog.admin(user)
        if not store.screen or not store.screen.host.available:
            raise HTTPException(409, screen.UNAVAILABLE)
        return store.screen

    def shared_window(rid, user, key):
        try:
            return screen_hub(user).require(rid, user, file_key(key))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.get("/rooms/{rid}/screen")
    async def screen_state(user: Owner, rid: int):
        catalog.admin(user)
        return store.screen.state(rid, user) if store.screen else {"available": False}

    @router.post("/rooms/{rid}/screen")
    async def choose_window(user: Owner, rid: int, data: screen.Selection):
        hub = screen_hub(user)
        if rid in jobs:
            raise HTTPException(409, "本群正在执行任务，请结束后再选窗口")
        person = next((p for p in await store.members(rid) if p["id"] == data.member), None)
        if not person:
            raise HTTPException(404, "请选择本群成员")
        try:
            state = await hub.choose(rid, user, person, data.mode, data.seconds)
            if rid in jobs:
                hub.revoke(room=rid, session=user.digest)
                raise ValueError("已有任务开始，请在下轮重新共享窗口")
            return state
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (OSError, TimeoutError) as exc:
            raise HTTPException(409, "未选定窗口或应用无响应，请重试") from exc

    @router.delete("/rooms/{rid}/screen/{key}")
    async def stop_window(user: Owner, rid: int, key: str):
        shared_window(rid, user, key).close()
        return {"available": True}

    @router.get("/rooms/{rid}/screen/{key}/frame")
    async def window_frame(user: Owner, rid: int, key: str):
        try:
            return Response(shared_window(rid, user, key).frame(), media_type="image/jpeg")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/rooms/{rid}/screen/{key}/decision/{token}")
    async def decide_window(user: Owner, rid: int, key: str, token: str, data: CommandDecision):
        try:
            shared_window(rid, user, key).decide(file_key(token), data.approve)
            return {"ok": True}
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/rooms/{rid}/maven/check")
    async def check_maven(user: Owner, rid: int, data: maven.Grant):
        catalog.admin(user)
        try:
            return await asyncio.to_thread(maven.inspect_project, await store.workspace(rid), data)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(409, "请核对本机的 Maven 安装路径及项目目录") from exc

    @router.get("/rooms/{rid}/database")
    async def database_state(user: Owner, rid: int):
        catalog.admin(user)
        link = mysql_work.connection(store, rid, user.digest)
        return link.public() if link else {"connected": False}

    @router.put("/rooms/{rid}/database")
    async def database_connect(user: Owner, rid: int, data: mysql_work.Login):
        catalog.admin(user)
        async with mutate:
            if rid in jobs:
                raise HTTPException(409, "请先等待本群任务结束，再切换数据库")
            try:
                return await mysql_work.bind(store, rid, user.digest, data, user.expires)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

    @router.delete("/rooms/{rid}/database")
    async def database_disconnect(user: Owner, rid: int):
        catalog.admin(user)
        if mysql_work.connection(store, rid, user.digest):
            store.database_links.pop(rid, None)
            if (job := jobs.get(rid)) and job.tools and job.session_id == user.digest:
                job.tools.commands.revoke(database_only=True)
        return {"connected": False}

    @router.post("/rooms/{rid}/commands/{token}")
    async def approve_command(user: Owner, rid: int, token: str, data: CommandDecision):
        catalog.admin(user)
        job = jobs.get(rid)
        if not job or not job.tools or job.session_id != user.digest:
            raise HTTPException(409, "申请已过期或不属于当前登录")
        try:
            job.tools.commands.decide(file_key(token), data.approve)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    def session(rid):
        job = jobs.get(rid)
        if not job or not job.tools:
            raise HTTPException(409, "本次浏览已结束")
        return job.tools.browser

    @router.post("/rooms/{rid}/browser/{token}")
    async def browser_action(user: Owner, rid: int, token: str, data: BrowserDecision):
        try:
            await session(rid).decide(file_key(token), data.decision)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @router.get("/rooms/{rid}/browser/live/{mid}")
    async def live_screen(user: Owner, rid: int, mid: int):
        try:
            frame = await session(rid).shot(mid)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (TimeoutError, OSError) as exc:
            raise HTTPException(409, "暂时无法获取画面") from exc
        return Response(frame, media_type="image/jpeg")

    @router.get("/rooms/{rid}/browser/shots/{key}")
    async def saved_screen(user: Owner, rid: int, key: str):
        path = store.private / "browser-shots" / file_key(key)
        matches = await store.all(
            "SELECT t.steps FROM swarm_traces t JOIN messages m ON m.id=t.msg "
            "WHERE m.room=%s AND t.steps LIKE %s",
            (rid, f"%{key}%"),
        )
        if (
            not any(
                s.get("shot") == key and s.get("status") == "done"
                for t in matches
                for s in json.loads(t["steps"])
            )
            or not path.is_file()
        ):
            raise HTTPException(404, "截图不存在")
        return FileResponse(path, media_type="image/jpeg")

    @router.get("/library")
    async def library(user: Current):
        return (await catalog.library(store, user.id))[0]

    @router.get("/library/{kind}/{name}")
    async def definition(user: Current, kind: Kind, name: str):
        data, profiles = await catalog.library(store, user.id)
        if not (profile := profiles[kind].get(name)):
            raise HTTPException(404, "本地配置不存在或未共享")
        info = next(item for item in data[kind] if item["name"] == name)
        return info | {
            "instructions": profile.instructions,
            "source": (
                (
                    "~/.codex/"
                    + kind
                    + "/"
                    + (name + ".toml" if kind == "agents" else name + "/SKILL.md")
                )
                if data["editable"]
                else "管理员共享"
            ),
        }

    @router.post("/library/agents")
    async def save(user: Current, data: catalog.Definition):
        catalog.admin(user)
        async with mutate:
            if jobs:
                raise HTTPException(409, "请等待正在运行的任务结束后修改本机 Agent")
            try:
                return await asyncio.to_thread(catalog.save_agent, data, store.private)
            except OSError as e:
                raise HTTPException(409, "无法写入本机 Agent，请检查目录权限") from e

    @router.put("/library/{kind}/{name}/sharing")
    async def share(user: Current, kind: Kind, name: str, data: Share):
        catalog.admin(user)
        async with mutate:
            _, items = await catalog.library(store, user.id)
            if name not in items[kind] or items[kind][name].revision != data.revision:
                raise HTTPException(409, "本地文件已变化，请刷新后重新选择")
            key = kind + "/" + name
            if data.shared:
                await store.execute(
                    "REPLACE INTO swarm_shared(profile,revision) VALUES(%s,%s)",
                    (key, data.revision),
                )
            else:
                await store.execute("DELETE FROM swarm_shared WHERE profile=%s", (key,))
            return {"shared": data.shared}

    @router.put("/rooms/{rid}/workspace")
    async def bind_project(user: Owner, rid: int, data: Project):
        catalog.admin(user)
        async with mutate, store.change_lock:
            if rid in jobs:
                raise HTTPException(409, "请在本轮结束后切换项目")
            try:
                project = (
                    await asyncio.to_thread(workspace.identify, data.path) if data.path else None
                )
            except ValueError as e:
                raise HTTPException(422, str(e)) from e
            except OSError as e:
                raise HTTPException(422, "目录不存在或无法访问") from e
            if project != await store.workspace(rid):
                await store.change_workspace(rid, project)
                send(
                    user.id, rid, {"type": "workspace", "data": project["path"] if project else ""}
                )
                send(user.id, rid, {"type": "members", "data": await store.members(rid)})
            return {"path": project["path"] if project else ""}

    @router.post("/rooms/{rid}/attachments")
    async def upload(
        user: Owner, rid: int, file: UploadFile, path: Annotated[str, Form(max_length=500)] = ""
    ):
        name = path or file.filename or "附件"
        if file.size and file.size > files.FILE_LIMIT:
            raise HTTPException(413, "单个文件不能超过 20 MiB")
        return await files.stage(store, rid, name, await file.read(files.FILE_LIMIT + 1))

    @router.delete("/rooms/{rid}/attachments/{fid}")
    async def discard(user: Owner, rid: int, fid: str):
        async with mutate, store.transaction() as cur:
            await cur.execute(
                "DELETE FROM swarm_uploads WHERE room=%s AND file_id=%s AND msg IS NULL",
                (rid, file_key(fid)),
            )
            if cur.rowcount != 1:
                raise HTTPException(404, "未找到待发送的附件")
        await asyncio.to_thread(files.discard, store.uploads, fid)
        return {"ok": True}

    @router.get("/rooms/{rid}/attachments/{fid}")
    async def download(user: Owner, rid: int, fid: str, preview: bool = False):
        rows = await store.all(
            "SELECT info FROM swarm_uploads WHERE room=%s AND file_id=%s", (rid, file_key(fid))
        )
        if not rows:
            raise HTTPException(404, "未找到附件")
        info = json.loads(rows[0]["info"])
        path = store.uploads / fid
        if not await asyncio.to_thread(path.is_file):
            raise HTTPException(404, "原始文件已被移除")
        if preview:
            if info["kind"] == "image":
                image = path.with_suffix(".jpg")
                if not await asyncio.to_thread(image.is_file):
                    raise HTTPException(404, "图片预览不存在")
                return FileResponse(image, media_type="image/jpeg")
            if info["kind"] == "text":
                return FileResponse(path.with_suffix(".txt"), media_type="text/plain")
            raise HTTPException(422, "该文件不支持预览")
        return FileResponse(
            path, filename=Path(info["path"]).name, media_type="application/octet-stream"
        )

    @router.get("/rooms/{rid}/messages/{mid}/files.zip")
    async def archive(user: Owner, rid: int, mid: int):
        rows = await store.all(
            "SELECT info FROM swarm_uploads WHERE room=%s AND msg=%s ORDER BY created", (rid, mid)
        )
        if not rows:
            raise HTTPException(404, "本消息没有附件")
        try:
            data = await asyncio.to_thread(
                files.folder_zip, store.uploads, [json.loads(r["info"]) for r in rows]
            )
        except OSError as e:
            raise HTTPException(404, "部分文件已被移除") from e
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="attachments-{mid}.zip"'},
        )

    @router.get("/rooms/{rid}/reports/{batch}.docx")
    async def word(user: Owner, rid: int, batch: UUID):
        if (
            rid in jobs
            and jobs[rid].batch == str(batch)
            and jobs[rid].rows[0].get("report", {}).get("status") != "ready"
        ):
            raise HTTPException(409, "本轮仍在整理，请稍后下载")
        try:
            path = await reports.materialize(store, rid, str(batch))
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
        return FileResponse(
            path,
            filename=f"GPTBot-讨论-{str(batch)[:8]}.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    async def saved_export(rid, batch, kind, revision=None):
        key = (rid, str(batch))
        rows = await store.all(
            "SELECT m.*,s.info FROM messages m JOIN swarm_reports s "
            "ON m.room=s.room AND m.batch=s.batch WHERE m.room=%s AND m.batch=%s AND m.step=0",
            key,
        )
        if not rows or kind not in intent.requests(rows[0]["content"]):
            raise HTTPException(404, "没有请求这种文件")
        user = rows[0]
        plan = json.loads(user.pop("info"))
        if revision is not None and plan.get("revision", 1) != revision:
            if not 1 <= revision < 2**63 - 1:
                raise HTTPException(404, "文件版本不存在")
            previous = await store.all(
                "SELECT previous_report FROM swarm_retry_requests WHERE room=%s AND batch=%s AND revision=%s",
                (*key, revision + 1),
            )
            if not previous:
                raise HTTPException(404, "文件版本不存在")
            plan = json.loads(previous[0]["previous_report"])
        if kind not in plan.get("exports", {}):
            raise HTTPException(404, "没有请求这种文件")
        user["report"] = plan
        return user, plan["exports"][kind]

    @router.get("/rooms/{rid}/reports/{batch}.{kind}")
    async def export(
        user: Owner,
        rid: int,
        batch: UUID,
        kind: Literal["pptx", "xlsx"],
        revision: int | None = None,
    ):
        origin, info = await saved_export(rid, batch, kind, revision)
        if info["status"] != "ready":
            raise HTTPException(409, "文件尚未准备好")
        dest = delivery.path(store, rid, str(batch), kind, origin["report"].get("revision", 1))
        try:
            await asyncio.to_thread(delivery.rebuild, store, dest, kind)
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(409, "文件不可用，请重新生成") from exc
        return FileResponse(
            dest, filename=f"GPTBot-{str(batch)[:8]}.{kind}", media_type=office.MIME[kind]
        )

    @router.post("/rooms/{rid}/reports/{batch}.{kind}/retry")
    async def retry_file(user: Owner, rid: int, batch: UUID, kind: Literal["pptx", "xlsx"]):
        key = (rid, str(batch))
        async with mutate:
            origin, info = await saved_export(rid, batch, kind)
            if rid in jobs or key in retrying or info["status"] != "error":
                raise HTTPException(409, "仅能重试生成失败的文件")
            retrying.add(key)
        try:
            rows = await store.all(
                "SELECT * FROM messages WHERE room=%s AND batch=%s ORDER BY id", key
            )
            origin["attachments"] = [
                json.loads(f["info"])
                for f in await store.all(
                    "SELECT info FROM swarm_uploads WHERE room=%s AND msg=%s ORDER BY created,file_id",
                    (rid, origin["id"]),
                )
            ]
            rows[0] = origin
            from .engine import history_text

            context = history_text(
                await store.history(rid, before=origin["id"], limit=60, completed=True)
            )
            await delivery.generate(
                store, rows, lambda room, ev: send(user.id, room, ev), context, only=kind
            )
            return origin["report"]
        finally:
            retrying.discard(key)

    @router.get("/rooms/{rid}/changes")
    async def change_list(user: Owner, rid: int, before: str = ""):
        catalog.admin(user)
        return await changes.history(store, rid, file_key(before) if before else "")

    async def change(rid, key):
        try:
            return await changes.get(store, rid, file_key(key))
        except LookupError as exc:
            raise HTTPException(404, "找不到修改记录") from exc

    @router.get("/rooms/{rid}/changes/{key}")
    async def change_detail(user: Owner, rid: int, key: str):
        catalog.admin(user)
        row, data = await change(rid, key)
        return changes.summary(row) | dict(
            preview=data.get("preview", ""),
            parents=[d["path"] for d in data.get("made", [])],
            bound=await store.workspace(rid) == data["project"],
        )

    @router.get("/rooms/{rid}/changes/{key}/backup")
    async def backup(user: Owner, rid: int, key: str):
        catalog.admin(user)
        row, data = await change(rid, key)
        headers = {"Content-Disposition": f'attachment; filename="backup-{key}.txt"'}
        if data.get("kind") == "patch" and json.loads(row["info"]).get("has_backup"):
            try:
                handle = await asyncio.to_thread(patches.open_backup, store.private, key, data)
            except (ValueError, OSError) as exc:
                raise HTTPException(409, "原文件备份缺失或校验失败") from exc

            def stream():
                with handle:
                    while chunk := handle.read(256 * 1024):
                        yield chunk

            return StreamingResponse(
                stream(),
                media_type="application/octet-stream",
                headers=headers | {"Content-Length": str(data["size_before"])},
                background=BackgroundTask(handle.close),
            )
        if data.get("before") is None:
            raise HTTPException(404, "此操作没有旧文件")
        if workspace.digest(data["before"]) != data["base"]:
            raise HTTPException(409, "备份内容校验失败")
        return Response(
            data["before"].encode(),
            media_type="application/octet-stream",
            headers=headers,
        )

    @router.post("/rooms/{rid}/changes/{key}/rollback")
    async def rollback(user: Owner, rid: int, key: str):
        catalog.admin(user)
        async with store.change_lock:
            try:
                return await changes.finish(changes.rollback(store, rid, file_key(key)))
            except LookupError as exc:
                raise HTTPException(404, "找不到修改记录") from exc
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

    async def proposal(rid, aid):
        rows = await store.all(
            "SELECT a.*,m.step AS source_step,m.status AS source_status FROM swarm_actions a "
            "LEFT JOIN messages m ON m.id=a.msg AND m.room=a.room "
            "WHERE a.room=%s AND a.action_id=%s AND (a.msg=0 OR m.id IS NOT NULL)",
            (rid, file_key(aid)),
        )
        if not rows:
            raise HTTPException(404, "申请不存在")
        row = rows[0]
        if row["status"] == "pending" and row["source_step"] in (5, 6):
            # A proposed change belongs to its attempt, including across a restart.
            if row["source_status"] in ("running", "queued"):
                row["status"] = "reviewing"
            elif row["source_status"] != "done":
                row["status"] = "expired"
        return row, json.loads(row["data"])

    @router.get("/rooms/{rid}/actions/{aid}")
    async def action(user: Owner, rid: int, aid: str):
        catalog.admin(user)
        row, data = await proposal(rid, aid)
        return dict(
            status=row["status"],
            kind=data["kind"],
            root=data["project"]["path"],
            path=data.get("path", ""),
            preview=data["preview"],
            content=data.get("content", ""),
            edit_count=len(data.get("edits", [])),
            result=data.get("result", ""),
            parents=data.get("parents", []),
            change=data.get("change"),
            automatic=bool(data.get("automatic")),
        )

    @router.post("/rooms/{rid}/actions/{aid}")
    async def review(user: Owner, rid: int, aid: str, decision: Review):
        catalog.admin(user)
        async with mutate:
            row, data = await proposal(rid, aid)
            if row["status"] == "reviewing":
                raise HTTPException(409, "请等执行人通过本轮监督后再审阅")
            if row["status"] != "pending":
                raise HTTPException(409, "该申请已处理或已过期")
            if not decision.approve:
                await store.execute(
                    "UPDATE swarm_actions SET status='rejected' WHERE action_id=%s", (aid,)
                )
                return {"status": "rejected"}
            person = next((p for p in await store.members(rid) if p["id"] == row["member_id"]), {})
            permitted = (
                person.get("access") == "propose"
                if data["kind"] in {"write", "patch"}
                else person.get("tests")
            )
            if not permitted or await store.workspace(rid) != data["project"]:
                raise HTTPException(409, "项目或成员权限已变更，请重新申请")
            await store.execute(
                "UPDATE swarm_actions SET status='running' WHERE action_id=%s", (aid,)
            )
        try:
            if data["kind"] in {"write", "patch"}:
                async with store.change_lock:
                    record = await changes.finish(
                        changes.write(
                            store,
                            rid,
                            row["member_id"],
                            row["msg"],
                            data["project"],
                            data["path"],
                            reviewed=data,
                        )
                    )
                data["change"] = record["id"]
                output = record["result"]
                status = "approved" if record["status"] == "applied" else "failed"
            else:
                code, output = await asyncio.to_thread(workspace.run_test, data)
                status = "failed" if code else "approved"
        except (ValueError, OSError) as e:
            status = "failed"
            output = str(e) if isinstance(e, ValueError) else "项目文件无法访问或隔离工具不可用"
        data["result"] = output
        await store.execute(
            "UPDATE swarm_actions SET status=%s,data=%s WHERE action_id=%s",
            (status, encode(data), aid),
        )
        return {"status": status, "result": output, "change": data.get("change")}

    return router
