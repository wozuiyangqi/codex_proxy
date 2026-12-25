"""Local audio cuts. Only stored meeting keys, segment IDs and time ranges are accepted."""

import asyncio
import errno
import os
import shutil
import stat
import sys
import threading
import wave
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import meeting_audio as audio

MAX_MS = audio.MAX_SECONDS * 1000
FRAMES_PER_MS = audio.RATE // 1000
MAX_FILES = 64
CHUNK = audio.RATE * 8
Number = Annotated[int, Field(strict=True, ge=1, le=audio.MAX_ROWS)]


class Bounds(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start: int = Field(ge=0, lt=MAX_MS)
    end: int = Field(gt=0, le=MAX_MS)


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(pattern=r"^[0-9a-f]{32}$")
    revision: int = Field(ge=1)
    whole: bool = False
    segments: list[Number] = Field(default_factory=list, max_length=audio.MAX_ROWS)
    ranges: list[Bounds] = Field(default_factory=list, max_length=audio.MAX_ROWS)

    @model_validator(mode="after")
    def check_selection(self):
        if self.whole == bool(self.segments or self.ranges):
            raise ValueError("请明确选择整份录音或具体片段")
        if len(set(self.segments)) != len(self.segments):
            raise ValueError("请勿重复选择同一段发言")
        return self


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[Part] = Field(min_length=1, max_length=MAX_FILES)
    format: Literal["wav", "m4a"]

    @model_validator(mode="after")
    def check_items(self):
        if len({i.key for i in self.items}) != len(self.items):
            raise ValueError("请合并同一录音中的选择")
        if sum(len(i.segments) + len(i.ranges) for i in self.items) > audio.MAX_ROWS:
            raise ValueError("所选片段过多")
        return self


def intervals(item, record):
    """Return independent, chronological, half-open intervals in milliseconds."""
    times = [(r.start, r.end) for r in item.ranges]
    if item.segments:
        selected = set(item.segments)
        rows = [s for s in record["segments"] if s["id"] in selected]
        if len(rows) != len(selected):
            raise HTTPException(422, "找不到所选发言，请重新进入会议")
        times.extend((s["start"], s["end"]) for s in rows)
    result = []
    for start, end in sorted(times):
        if not 0 <= start < end <= record["duration"]:
            raise HTTPException(422, "请检查片段的起止时间，不能超出录音范围")
        if result and result[-1][1] >= start:
            start_prev, end_prev = result[-1]
            result[-1] = start_prev, max(end_prev, end)
        else:
            result.append((start, end))
    return result


async def plan(library, room, data):
    total = 0
    sources = []
    for item in data.items:
        record = await library.get(room, item.key, detail=bool(item.segments))
        if record["status"] != "ready" or record["revision"] != item.revision:
            raise HTTPException(409, "录音尚未就绪或校对已更新，请重新打开录音")
        spans = None if item.whole else intervals(item, record)
        length = record["duration"]
        total += length if item.whole else sum(end - start for start, end in spans)
        if total > MAX_MS:
            raise HTTPException(413, "一次合并最长 6 小时，请分次下载")
        sources.append((library.root / item.key, length, spans))
    return sources


def open_audio(folder):
    # No externally supplied filesystem path. Refuse a substituted link or
    # non-regular file even if it happens to be a valid WAV from another room.
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open("audio.wav", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise audio.RecordingError("回放文件不可用，请重新导入录音")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def assemble(sources, dest, cancelled):
    """Bounded PCM copies. Playback padding and gaps outside the cuts are never used."""
    with wave.open(str(dest), "wb") as output:
        output.setparams((1, 2, audio.RATE, 0, "NONE", ""))
        for folder, length, spans in sources:
            with open_audio(folder) as stream, wave.open(stream, "rb") as src:
                frames = src.getnframes()
                if (
                    not frames
                    or frames // FRAMES_PER_MS != length
                    or src.getframerate() != audio.RATE
                    or src.getnchannels() != 1
                    or src.getsampwidth() != 2
                    or src.getcomptype() != "NONE"
                    or stream.tell() + frames * 2 > os.fstat(stream.fileno()).st_size
                ):
                    raise audio.RecordingError("回放音频不完整，请重新导入录音")
                cuts = (
                    [(0, frames)]
                    if spans is None
                    else [(a * FRAMES_PER_MS, b * FRAMES_PER_MS) for a, b in spans]
                )
                for first, last in cuts:
                    remaining = last - first
                    src.setpos(first)
                    while remaining > 0:
                        if cancelled.is_set():
                            return
                        count = min(remaining, CHUNK)
                        buf = src.readframes(count)
                        if len(buf) != count * 2:
                            raise audio.RecordingError("回放音频不完整，请重新导入录音")
                        output.writeframesraw(buf)
                        remaining -= count


async def encode_m4a(source, dest):
    if sys.platform != "darwin":
        raise audio.RecordingError("当前系统不支持 M4A 编码，请选择 WAV")
    child = await asyncio.create_subprocess_exec(
        "/usr/bin/afconvert",
        "-f",
        "m4af",
        "-d",
        "aac",
        "-b",
        "48000",
        source,
        dest,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(900):
            status = await child.wait()
        if status or not dest.is_file() or dest.stat().st_size < 24:
            raise audio.RecordingError("无法转换 M4A，请检查磁盘空间或改选 WAV")
    except TimeoutError as exc:
        raise audio.RecordingError("M4A 编码用时过长，请改选 WAV 或分次下载") from exc
    finally:
        await audio.stop(child)


class Download(FileResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # This directory is private to the response. Also run for disconnects.
            shutil.rmtree(self.path.parent, ignore_errors=True)


async def render(sources, target, fmt):
    wav = target / "selection.wav"
    cancelled = threading.Event()
    task = asyncio.create_task(asyncio.to_thread(assemble, sources, wav, cancelled))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        cancelled.set()
        await asyncio.gather(task, return_exceptions=True)
        raise
    if fmt == "m4a":
        dest = target / "selection.m4a"
        await encode_m4a(wav, dest)
        wav.unlink()
        return dest
    return wav


async def disconnected(request):
    # FastAPI has consumed the JSON body. A cancelled fetch must also cancel
    # the local encoder rather than keep the export slot for a long recording.
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def download(library, room, data, request):
    async with library.audio_exports:
        sources = await plan(library, room, data)
        target = library.root / (uuid4().hex + ".exporting")
        try:
            target.mkdir(mode=0o700)
        except OSError as exc:
            raise HTTPException(507, "无法创建临时目录，请检查磁盘空间和文件权限") from exc
        complete = False
        worker = asyncio.create_task(render(sources, target, data.format))
        disconnect = asyncio.create_task(disconnected(request))
        try:
            done, _ = await asyncio.wait((worker, disconnect), return_when=asyncio.FIRST_COMPLETED)
            if disconnect in done:
                return Response(status_code=204)
            dest = worker.result()
            result = Download(
                dest,
                media_type="audio/mp4" if data.format == "m4a" else "audio/wav",
                filename="所选录音." + data.format,
            )
            complete = True
            return result
        except FileNotFoundError as exc:
            raise HTTPException(404, "未找到本机回放文件，请重新导入录音") from exc
        except audio.RecordingError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (EOFError, wave.Error, NotADirectoryError) as exc:
            raise HTTPException(422, "回放音频不可用，请重新导入录音") from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise HTTPException(422, "不能导出替身文件") from exc
            raise HTTPException(507, "无法合并录音，请检查可用磁盘空间和文件权限") from exc
        finally:
            disconnect.cancel()
            worker.cancel()
            try:
                await asyncio.gather(worker, disconnect, return_exceptions=True)
            finally:
                if not complete:
                    shutil.rmtree(target, ignore_errors=True)
