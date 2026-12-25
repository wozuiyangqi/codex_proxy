"""Room-scoped recordings, offline transcription jobs and versioned corrections."""

import asyncio
import json
import logging
import re
import shutil
import stat
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from . import meeting_audio as audio
from . import meeting_clips, meeting_voices
from .db import encode, now

log = logging.getLogger(__name__)
Key = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Count = Annotated[int, Query(ge=0, le=audio.MAX_SPEAKERS)]
ID = Annotated[int, Field(ge=1, le=1000000, strict=True)]
HEADER = (
    "id,title,ext,created,updated,revision,hint,duration_ms AS duration,size_bytes AS size,"
    "status,phase,percent_done AS progress,last_error AS error,confirmed"
)
ACTIVE = ("queued", "processing")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Speaker(Input):
    id: ID
    name: str = Field(min_length=1, max_length=40, pattern=r"^[^\x00-\x1f]+$")
    role: str = Field(default="", max_length=60, pattern=r"^[^\x00-\x1f]*$")
    kind: Literal["person", "review", "background"] = "person"


class Calibration(Input):
    revision: int = Field(ge=1, strict=True)
    references: list[ID] = Field(min_length=1, max_length=audio.MAX_SPEAKERS)


class Edit(Input):
    id: ID
    speaker: ID
    text: str = Field(max_length=2400)


class Annotation(Input):
    revision: int = Field(ge=1, strict=True)
    title: str = Field(min_length=1, max_length=120, pattern=r"^[^/\\\x00-\x1f]+$")
    speakers: list[Speaker] = Field(min_length=1, max_length=audio.MAX_SPEAKERS)
    edits: list[Edit] = Field(default_factory=list, max_length=audio.MAX_ROWS)
    confirmed: bool = Field(strict=True)


def timestamp(ms, srt=False):
    seconds, millis = divmod(ms, 1000)
    minutes, sec = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02}:{minute:02}:{sec:02}" + (f",{millis:03}" if srt else "")


def transcript(record, srt):
    speakers = {s["id"]: s["name"] for s in record["speakers"]}
    chunks = [] if srt else [record["title"]]
    for s in record["segments"]:
        content = f"{speakers[s['speaker']]}　{s['text'] or '（未听清）'}"
        if srt:
            chunks.append(
                f"{s['id']}\n{timestamp(s['start'], True)} --> {timestamp(s['end'], True)}\n{content}"
            )
        else:
            chunks.append(f"[{timestamp(s['start'])}] {content}")
    return ("\n\n".join(chunks) + "\n").encode("utf-8-sig")


def revise(record, data):
    speakers = {
        s.id: s.model_dump(exclude={"kind"} if s.kind == "person" else set()) for s in data.speakers
    }
    if len(speakers) != len(data.speakers) or (
        data.confirmed and len({p.name.casefold() for p in data.speakers}) != len(speakers)
    ):
        raise HTTPException(422, "讲话人重复，请合并或用不同的名字区分")
    rows = {s["id"]: dict(s, flags=list(s["flags"])) for s in record["segments"]}
    original = {s["id"]: s["speaker"] for s in record["segments"]}
    previous = {s["id"]: s.get("kind", "person") for s in record["speakers"]}
    for row in rows.values():
        # Preserve the original groups of older recordings across manual corrections.
        row.setdefault("voice", row["speaker"])
    if len({e.id for e in data.edits}) != len(data.edits):
        raise HTTPException(422, "请勿重复提交同一片段")
    for edit in data.edits:
        if edit.id not in rows:
            raise HTTPException(422, "未找到发言片段")
        rows[edit.id].update(speaker=edit.speaker, text=edit.text)
    if {s["speaker"] for s in rows.values()} != speakers.keys():
        raise HTTPException(422, "请给每段发言分配讲话人，移除没有发言的空分组")
    for row in rows.values():
        group = speakers[row["speaker"]]
        if group.get("kind") == "review" and "核对讲话人" not in row["flags"]:
            row["flags"].append("核对讲话人")
        if group.get("kind") != "review" and (
            row["speaker"] != original[row["id"]] or previous.get(row["speaker"]) == "review"
        ):
            row["flags"] = [flag for flag in row["flags"] if flag != "核对讲话人"]
    if data.confirmed and not any(not s.get("kind") for s in speakers.values()):
        raise HTTPException(422, "请至少确认一位讲话人，再进入整理范围")
    payload = encode({"speakers": list(speakers.values()), "segments": list(rows.values())})
    if len(payload.encode()) > 12 * 1024**2:
        raise HTTPException(413, "转写内容过长，请拆分录音")
    return payload


def header(row):
    return {**row, "confirmed": bool(row["confirmed"])}


class Library:
    def __init__(self, store, send):
        self.store = store
        self.send = send
        self.root = store.private / "meetings"
        self.inbox = store.private / "meeting-inbox"
        self.guard = asyncio.Lock()
        self.decoder = asyncio.Semaphore(1)
        self.audio_exports = asyncio.Semaphore(1)
        self.calibration = asyncio.Semaphore(1)
        self.writer_slots = asyncio.Semaphore(4)
        self.tasks = {}
        self.notes = {}

    @staticmethod
    def clear_checkpoint(folder):
        for suffix in ("json", "part"):
            try:
                (folder / ("checkpoint." + suffix)).unlink(missing_ok=True)
            except OSError:
                log.warning("无法清理会议断点，下次启动将重试")

    async def open(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.inbox.mkdir(mode=0o700, exist_ok=True)
        if self.inbox.is_symlink() or self.root.is_symlink():
            raise RuntimeError("会议存储不能指向符号链接")
        # A native ticket lives only for this process. Never pick an older
        # session's selection up implicitly on the next login.
        for p in self.inbox.iterdir():
            if (
                re.fullmatch(r"[0-9]+-[0-9]+-[0-9a-f]{32}\.(m4a|wav|mp3)", p.name)
                and not p.is_dir()
            ):
                p.unlink(missing_ok=True)
        # Never send text to Codex automatically after a restart.
        await self.store.execute(
            "UPDATE swarm_meetings SET status='paused',phase='上次处理已中断' "
            "WHERE status IN ('processing','queued')"
        )
        await self.store.execute(
            "UPDATE swarm_meeting_notes SET status='interrupted' WHERE status='running'"
        )
        # A committed recording awaiting deletion outranks a partial import.
        for folder in sorted(self.root.iterdir(), key=lambda p: p.suffix):
            if re.fullmatch(r"[0-9a-f]{32}\.exporting", folder.name):
                await asyncio.to_thread(shutil.rmtree, folder, True)
                continue
            if re.fullmatch(r"[0-9a-f]{32}\.(incoming|deleting)", folder.name):
                rows = await self.store.all(
                    "SELECT id FROM swarm_meetings WHERE id=%s", (folder.stem,)
                )
                target = self.root / folder.stem
                if rows and not target.exists():
                    folder.replace(target)
                else:
                    await asyncio.to_thread(shutil.rmtree, folder, True)
        # The app may have exited between the durable save and file cleanup.
        for row in await self.store.all("SELECT id FROM swarm_meetings WHERE status='ready'"):
            if re.fullmatch(r"[0-9a-f]{32}", row["id"]):
                folder = self.root / row["id"]
                if not folder.is_symlink():
                    self.clear_checkpoint(folder)

    async def close(self):
        tasks = list(self.tasks.values()) + list(self.notes.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def get(self, room, key, *, detail=False):
        columns = HEADER + (",payload" if detail else "")
        rows = await self.store.all(
            f"SELECT {columns} FROM swarm_meetings WHERE room=%s AND id=%s", (room, key)
        )
        if not rows:
            raise HTTPException(404, "找不到这场会议")
        row = header(rows[0])
        if detail:
            row.update(json.loads(row.pop("payload")))
        return row

    async def detail(self, room, key):
        row = await self.get(room, key, detail=True)
        history = await self.store.all(
            "SELECT id,created,revision,status,summary FROM swarm_meeting_notes "
            "WHERE room=%s AND meeting_id=%s ORDER BY created DESC",
            (room, key),
        )
        for result in history:
            result.update(json.loads(result.pop("summary")))
        row["notes"] = history
        return row

    def changed(self, user, room, key, status):
        self.send(user.id, room, {"type": "meeting", "id": key, "status": status})

    def claim(self, user, room, ticket, ext, target):
        # Only the native host can stage a previously selected file. No
        # path supplied by the web view is ever opened.
        source = self.inbox / f"{user.id}-{room}-{ticket}{ext}"
        try:
            info = source.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise FileNotFoundError
            source.replace(target)
            moved = target.lstat()
            if not stat.S_ISREG(moved.st_mode) or not info.st_ino == moved.st_ino:
                raise FileNotFoundError
            if moved.st_size > audio.MAX_BYTES:
                raise HTTPException(413, "单段录音最多 1 GiB")
            target.chmod(0o600)
            return moved.st_size
        except FileNotFoundError as exc:
            raise HTTPException(404, "所选录音已失效，请重新选择") from exc

    async def import_audio(self, request, user, room, filename, hint, ticket):
        if not audio.available():
            raise HTTPException(503, "当前版本缺少语音引擎，请使用完整的 Mac 版 GPTBot")
        name = Path(filename)
        ext = name.suffix.lower()
        if (
            ext not in audio.EXTENSIONS
            or not name.stem.strip()
            or re.search(r"[/\\\x00-\x1f]", filename)
        ):
            raise HTTPException(422, "请选择 M4A、MP3 或 WAV 录音")
        if len(name.stem) > 120:
            raise HTTPException(422, "录音文件名请控制在 120 个字以内")
        size = request.headers.get("content-length", "")
        if size and (not size.isdigit() or len(size) > 12 or int(size) > audio.MAX_BYTES):
            raise HTTPException(413, "单段录音最多 1 GiB")
        key = uuid4().hex
        incoming = self.root / (key + ".incoming")
        folder = self.root / key
        incoming.mkdir(mode=0o700)
        received = 0
        saved = False
        try:
            source = incoming / ("source" + ext)
            if ticket:
                received = self.claim(user, room, ticket, ext, source)
            else:
                with source.open("xb") as out:
                    async for chunk in request.stream():
                        received += len(chunk)
                        if received > audio.MAX_BYTES:
                            raise HTTPException(413, "单段录音最多 1 GiB")
                        if chunk:
                            await asyncio.to_thread(out.write, chunk)
                if size and int(size) != received:
                    raise HTTPException(422, "录音上传不完整，请重试")
            audio.check_format(source)
            tick = now()
            await self.store.execute(
                "INSERT INTO swarm_meetings "
                "(room,id,title,ext,created,updated,revision,hint,duration_ms,size_bytes,status,"
                "phase,percent_done,last_error,confirmed,payload) "
                "VALUES (%s,%s,%s,%s,%s,%s,1,%s,0,%s,'queued','等待处理',0,'',0,%s)",
                (
                    room,
                    key,
                    name.stem.strip(),
                    ext,
                    tick,
                    tick,
                    hint,
                    received,
                    encode({"segments": [], "speakers": []}),
                ),
            )
            saved = True
            incoming.replace(folder)
            self.start(user, room, key, ext, hint)
            return {"id": key}
        except audio.RecordingError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(507, "无法保存录音，请检查可用磁盘空间") from exc
        finally:
            if not saved:
                for path in (incoming, folder):
                    if path.exists():
                        await asyncio.to_thread(shutil.rmtree, path, True)

    def start(self, user, room, key, ext, hint):
        task = asyncio.create_task(self.process(user, room, key, ext, hint))
        self.tasks[key] = task

        def finish(done):
            if self.tasks.get(key) is done:
                self.tasks.pop(key, None)
            if not done.cancelled() and done.exception():
                log.error("无法更新录音状态", exc_info=done.exception())

        task.add_done_callback(finish)
        self.changed(user, room, key, "queued")

    async def process(self, user, room, key, ext, hint):
        folder = self.root / key
        wav = folder / "audio.wav"
        last = -1

        async def update(phase, percent):
            nonlocal last
            value = min(99, 2 + int(percent * 0.97))
            if last != value:
                last = value
                await self.store.execute(
                    "UPDATE swarm_meetings SET phase=%s,percent_done=%s WHERE room=%s AND id=%s",
                    (phase, value, room, key),
                )

        try:
            async with self.decoder:
                await self.store.execute(
                    "UPDATE swarm_meetings SET status='processing',phase='准备录音' "
                    "WHERE room=%s AND id=%s",
                    (room, key),
                )
                if wav.is_file():
                    length = audio.duration(wav)
                else:
                    length = await audio.normalize(folder / ("source" + ext), wav)
                await self.store.execute(
                    "UPDATE swarm_meetings SET duration_ms=%s WHERE room=%s AND id=%s",
                    (length, room, key),
                )

                # Don't force the earliest blocks into the requested number of people.
                # Keep all candidates until we can compare the entire recording.
                async def transcribing(phase, percent):
                    await update(phase, int(percent * 0.95))

                segments = await audio.transcribe(folder, 0, transcribing, legacy_hint=hint)
                await update("核对全场声音", 97)
                speakers, segments = await meeting_voices.refine(folder, segments, hint)
                await self.store.execute(
                    "UPDATE swarm_meetings SET status='ready',phase='待校对',percent_done=100,"
                    "updated=%s,payload=%s WHERE room=%s AND id=%s",
                    (now(), encode({"speakers": speakers, "segments": segments}), room, key),
                )
                self.clear_checkpoint(folder)
                self.changed(user, room, key, "ready")
        except asyncio.CancelledError:
            await self.paused(room, key)
            raise
        except Exception as exc:
            error = (
                str(exc)
                if isinstance(exc, audio.RecordingError)
                else "本机识别中断，请检查磁盘空间并重试"
            )
            if not isinstance(exc, audio.RecordingError):
                log.warning("会议转写中断 %s", type(exc).__name__)
            await self.store.execute(
                "UPDATE swarm_meetings SET status='failed',phase='处理失败',last_error=%s "
                "WHERE room=%s AND id=%s",
                (error, room, key),
            )
            self.changed(user, room, key, "failed")

    async def paused(self, room, key):
        await self.store.execute(
            "UPDATE swarm_meetings SET status='paused',phase='已暂停' "
            "WHERE room=%s AND id=%s AND status IN ('queued','processing')",
            (room, key),
        )

    async def cancel(self, room, key):
        if task := self.tasks.get(key):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self.paused(room, key)

    async def save(self, room, key, data):
        async with self.guard:
            record = await self.get(room, key, detail=True)
            if record["status"] != "ready" or record["revision"] != data.revision:
                raise HTTPException(409, "发言记录已更新，请重新打开会议后再校对")
            if key in self.notes:
                raise HTTPException(409, "正在整理，请等成员完成后再修改")
            payload = revise(record, data)
            async with self.store.transaction() as cur:
                await cur.execute(
                    "UPDATE swarm_meetings SET title=%s,payload=%s,revision=revision+1,"
                    "confirmed=%s,phase=%s,updated=%s WHERE room=%s AND id=%s AND revision=%s",
                    (
                        data.title,
                        payload,
                        int(data.confirmed),
                        "已确认" if data.confirmed else "待校对",
                        now(),
                        room,
                        key,
                        data.revision,
                    ),
                )
                if not cur.rowcount:
                    raise HTTPException(409, "记录已变更，请重新打开会议")
            return await self.detail(room, key)

    @asynccontextmanager
    async def deleting(self, key):
        # Renaming first makes a failed database commit reversible. A crash on
        # either side of the commit is settled against the DB at next startup.
        folder = self.root / key
        pending = self.root / (key + ".deleting")
        if folder.exists():
            folder.replace(pending)
        try:
            async with self.store.transaction() as cur:
                yield cur
        except BaseException:
            if pending.exists():
                pending.replace(folder)
            raise
        if pending.exists():
            await asyncio.to_thread(shutil.rmtree, pending)

    async def delete(self, user, room, key):
        async with self.guard:
            await self.get(room, key)
            if key in self.notes:
                raise HTTPException(409, "请先停止生成纪要")
            await self.cancel(room, key)
            async with self.deleting(key) as cur:
                await cur.execute(
                    "SELECT id FROM swarm_meeting_notes WHERE room=%s AND meeting_id=%s",
                    (room, key),
                )
                for row in await cur.fetchall():
                    batch = "mtg-" + row["id"]
                    await cur.execute(
                        "DELETE FROM swarm_reports WHERE room=%s AND batch=%s", (room, batch)
                    )
                    await cur.execute(
                        "DELETE FROM messages WHERE room=%s AND batch=%s", (room, batch)
                    )
                await cur.execute(
                    "DELETE FROM swarm_meeting_notes WHERE room=%s AND meeting_id=%s", (room, key)
                )
                await cur.execute("DELETE FROM swarm_meetings WHERE room=%s AND id=%s", (room, key))
            self.changed(user, room, key, "deleted")
            return {"ok": True}


def routes(store, Owner):
    router = APIRouter(prefix="/api/rooms/{rid}/meetings")

    @router.get("")
    async def listing(user: Owner, rid: int):
        rows = await store.all(
            f"SELECT {HEADER} FROM swarm_meetings WHERE room=%s ORDER BY created DESC", (rid,)
        )
        return {"available": audio.available(), "items": [header(row) for row in rows]}

    @router.post("")
    async def upload(
        user: Owner,
        rid: int,
        request: Request,
        filename: str,
        speakers: Count = 0,
        ticket: Key | None = None,
    ):
        return await store.meetings.import_audio(request, user, rid, filename, speakers, ticket)

    @router.post("/export-audio")
    async def export_audio(user: Owner, rid: int, data: meeting_clips.Selection, request: Request):
        return await meeting_clips.download(store.meetings, rid, data, request)

    @router.get("/{key}")
    async def get(user: Owner, rid: int, key: Key):
        return await store.meetings.detail(rid, key)

    @router.post("/{key}/pause")
    async def pause(user: Owner, rid: int, key: Key):
        lib = store.meetings
        async with lib.guard:
            row = await lib.get(rid, key)
            if row["status"] not in ACTIVE:
                raise HTTPException(409, "当前没有进行中的转写")
            await lib.cancel(rid, key)
            lib.changed(user, rid, key, "paused")
            return await lib.detail(rid, key)

    @router.post("/{key}/resume")
    async def resume(
        user: Owner,
        rid: int,
        key: Key,
        speakers: int | None = Query(None, ge=0, le=audio.MAX_SPEAKERS),
    ):
        lib = store.meetings
        async with lib.guard:
            row = await lib.get(rid, key)
            if row["status"] not in ("paused", "failed") or key in lib.tasks:
                raise HTTPException(409, "仅已暂停或失败的录音可以重试")
            hint = row["hint"] if speakers is None else speakers
            await store.execute(
                "UPDATE swarm_meetings SET status='queued',phase='等待处理',hint=%s,last_error='' "
                "WHERE room=%s AND id=%s",
                (hint, rid, key),
            )
            lib.start(user, rid, key, row["ext"], hint)
            return {"id": key}

    @router.post("/{key}/voices")
    async def preview(user: Owner, rid: int, key: Key, data: Calibration, request: Request):
        lib = store.meetings
        if len(set(data.references)) != len(data.references):
            raise HTTPException(422, "请为每人选择不同的样本")

        async def current(detail=False):
            row = await lib.get(rid, key, detail=detail)
            if row["status"] != "ready" or row["revision"] != data.revision:
                raise HTTPException(409, "发言记录已更新，请重新打开会议")
            return row

        await current()
        async with lib.calibration:
            record = await current(detail=True)
            worker = asyncio.create_task(
                meeting_voices.analyze(
                    lib.root / key, record["segments"], references=data.references
                )
            )
            disconnect = asyncio.create_task(meeting_clips.disconnected(request))
            try:
                done, _ = await asyncio.wait(
                    (worker, disconnect), return_when=asyncio.FIRST_COMPLETED
                )
                if disconnect in done:
                    return Response(status_code=204)
                mapping = worker.result()
                await current()
                return {"revision": data.revision, "mapping": mapping}
            except audio.RecordingError as exc:
                raise HTTPException(422, str(exc)) from exc
            finally:
                disconnect.cancel()
                worker.cancel()
                await asyncio.gather(worker, disconnect, return_exceptions=True)

    @router.put("/{key}/transcript")
    async def annotate(user: Owner, rid: int, key: Key, data: Annotation):
        return await store.meetings.save(rid, key, data)

    @router.get("/{key}/clip")
    async def play(user: Owner, rid: int, key: Key, start: int, end: int):
        lib = store.meetings
        await lib.get(rid, key)
        try:
            data = await asyncio.to_thread(audio.clip, lib.root / key, start, end)
        except audio.RecordingError as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(data, media_type="audio/wav")

    @router.get("/{key}/source")
    async def source(user: Owner, rid: int, key: Key):
        lib = store.meetings
        row = await lib.get(rid, key)
        file = lib.root / key / ("source" + row["ext"])
        if not file.is_file():
            raise HTTPException(404, "本机找不到这段录音")
        return FileResponse(
            file, filename=row["title"] + row["ext"], media_type="application/octet-stream"
        )

    @router.get("/{key}/transcript.txt")
    @router.get("/{key}/transcript.srt")
    async def export(user: Owner, rid: int, key: Key, request: Request):
        row = await store.meetings.get(rid, key, detail=True)
        if row["status"] != "ready":
            raise HTTPException(409, "请等待转写完成")
        return Response(transcript(row, request.url.path.endswith(".srt")), media_type="text/plain")

    @router.delete("/{key}")
    async def delete(user: Owner, rid: int, key: Key):
        return await store.meetings.delete(user, rid, key)

    return router
