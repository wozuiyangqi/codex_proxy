"""Local speech pipeline. A block of PCM never leaves the Mac.

Workers have a fixed executable, model directory, arguments and output protocol.
No file name from a request is passed to a shell or loaded as a model.
"""

import asyncio
import io
import json
import math
import os
import re
import sys
import wave
from array import array
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEECH = ROOT / "speech" if (ROOT / "speech").is_dir() else ROOT / ".runtime/speech"
EXTENSIONS = {".wav", ".mp3", ".m4a"}
MAX_BYTES = 1024**3
RATE = 16000
MAX_SECONDS = 6 * 3600
MAX_SPEAKERS = 64
MAX_ROWS = 24000
BLOCK_SECONDS = 300
VOICE_THRESHOLD = 0.47


class RecordingError(ValueError):
    """A short, path-free explanation suitable for the meeting UI."""


def available():
    return sys.platform == "darwin" and all(
        (SPEECH / file).is_file()
        for file in ("meeting-audio", "asr.onnx", "segment.onnx", "voice.onnx", "tokens.txt")
    )


def duration(path):
    try:
        with wave.open(str(path), "rb") as wav:
            if (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) != (1, RATE, 2):
                raise RecordingError("音频声道或采样率异常")
            n = wav.getnframes()
    except (OSError, EOFError, wave.Error) as exc:
        raise RecordingError("无法读取转码后的录音，请重新导入") from exc
    if n > RATE * MAX_SECONDS:
        raise RecordingError("录音超过 6 小时，请分开导入")
    if n < RATE // 2:
        raise RecordingError("录音过短，请至少保留半秒内容")
    return n // 16


async def stop(child):
    if child.returncode is None:
        try:
            child.kill()
        except ProcessLookupError:
            pass
        await child.wait()


def check_format(path):
    with path.open("rb") as f:
        head = f.read(16)
    if not (
        (head[:4] in {b"RIFF", b"RF64"} and head[8:12] == b"WAVE")
        or head[4:8] == b"ftyp"
        or head.startswith(b"ID3")
        or (len(head) >= 2 and head[0] == 255 and head[1] & 0xE0 == 0xE0)
    ):
        raise RecordingError("无法识别录音格式。请选 M4A、MP3、WAV，苹果录音可共享为“已渲染”。")


async def normalize(source, dest):
    """Use the system decoder for AAC/ALAC M4A, MP3, and multichannel WAV."""
    check_format(source)
    partial = dest.with_suffix(".part.wav")
    partial.unlink(missing_ok=True)
    if sys.platform != "darwin":
        raise RecordingError("请使用含本地语音引擎的 Mac 版 GPTBot")
    # A source that's already mono may have no mixing converter, so Core Audio
    # rejects --mix. Prefer a real downmix to dropping the right channel.
    for options in (("--mix",), ()):
        length = await _decode(source, partial, dest, options)
        if length:
            return length
    raise RecordingError("Mac 无法解码此录音。请导出为已渲染的 M4A 或标准 WAV。")


async def _decode(source, partial, dest, options):
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/afconvert",
        "-f",
        "WAVE",
        "-d",
        "LEI16@16000",
        "-c",
        "1",
        *options,
        source,
        partial,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(900):
            while proc.returncode is None:
                if partial.exists() and partial.stat().st_size > 2 * RATE * MAX_SECONDS + 65536:
                    raise RecordingError("录音超过 6 小时，请分开导入")
                try:
                    await asyncio.wait_for(proc.wait(), 0.2)
                except TimeoutError:
                    continue
        if proc.returncode:
            return None
        length = duration(partial)
        partial.replace(dest)
        return length
    except TimeoutError as exc:
        raise RecordingError("录音转码超时，请分开导入") from exc
    finally:
        await stop(proc)
        partial.unlink(missing_ok=True)


def clip(folder, start_ms, end_ms):
    if start_ms < 0 or not 0 < end_ms - start_ms <= 60000:
        raise RecordingError("试听范围应在 60 秒以内")
    try:
        with wave.open(str(folder / "audio.wav"), "rb") as wav:
            if start_ms * 16 >= wav.getnframes():
                raise RecordingError("试听位置超出了录音")
            wav.setpos(start_ms * 16)
            data = wav.readframes((end_ms - start_ms) * 16)
    except (OSError, EOFError, wave.Error) as exc:
        raise RecordingError("无法读取该段录音") from exc
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        out.writeframes(data)
    return buf.getvalue()


async def recognize(pcm, hint, progress):
    """A None hint means we need cross-block voice matching, not a fixed count."""
    if not available():
        raise RecordingError("未找到本机语音引擎，请使用完整 GPTBot.app")
    proc = await asyncio.create_subprocess_exec(
        SPEECH / "meeting-audio",
        str(hint or 0),
        str(int(hint is None)),
        cwd=SPEECH,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LANG": "zh_CN.UTF-8"},
    )
    rows, voices = [], {}
    try:
        async with asyncio.timeout(900):
            proc.stdin.write(pcm)
            await proc.stdin.drain()
            proc.stdin.close()
            async for line in proc.stdout:
                item = json.loads(line)
                if "progress" in item:
                    await progress(item["progress"])
                elif "vector" in item:
                    voices[item["speaker"]] = item["vector"]
                else:
                    item["text"] = re.sub(r"<\|[^|>]{1,64}\|>", "", item["text"]).strip()
                    rows.append(item)
            if await proc.wait():
                raise RecordingError("语音引擎未能完成识别，请重试或改为自动估算人数")
    except (TimeoutError, BrokenPipeError, ConnectionResetError, json.JSONDecodeError) as exc:
        raise RecordingError("本地语音引擎中断，可从上次完成的分段继续") from exc
    finally:
        await stop(proc)
    return rows, voices


def unit(vector):
    length = math.hypot(*vector) or 1
    return [x / length for x in vector]


def similarity(vec, ref):
    if not vec or len(vec) != len(ref):
        return -2.0
    return sum(x * y for x, y in zip(vec, ref, strict=True))


def voice_pairs(scores):
    """Maximum total similarity gain over leaving a voice unmatched.

    Rectangular Hungarian assignment. Each existing person can match at most
    one local cluster. Padding with zero-gain edges also permits new speakers.
    At most MAX_SPEAKERS rows; no extra numeric runtime in the Mac bundle.
    """
    if not scores or not scores[0]:
        return {}
    n, local = len(scores), len(scores[0])
    m = max(n, local)
    costs = [
        [min(0.0, VOICE_THRESHOLD - value) for value in row] + [0.0] * (m - local) for row in scores
    ]
    row_price, col_price = [0.0] * (n + 1), [0.0] * (m + 1)
    owner, prev = [0] * (m + 1), [0] * (m + 1)
    for row in range(1, n + 1):
        # Column zero is the start of this augmenting path.
        owner[0] = row
        col = 0
        slack = [math.inf] * (m + 1)
        seen = [False] * (m + 1)
        while owner[col]:
            seen[col] = True
            i = owner[col]
            delta, next_col = math.inf, 0
            for j in range(1, m + 1):
                if seen[j]:
                    continue
                cost = costs[i - 1][j - 1] - row_price[i] - col_price[j]
                if cost < slack[j]:
                    slack[j], prev[j] = cost, col
                if slack[j] < delta:
                    delta, next_col = slack[j], j
            for j in range(m + 1):
                if seen[j]:
                    row_price[owner[j]] += delta
                    col_price[j] -= delta
                else:
                    slack[j] -= delta
            col = next_col
        while col:
            owner[col] = owner[prev[col]]
            col = prev[col]
    return {
        j - 1: owner[j] - 1
        for j in range(1, local + 1)
        if owner[j] and scores[owner[j] - 1][j - 1] >= VOICE_THRESHOLD
    }


def match(anchors, vectors, hint, *, uncertain=None):
    """Resolve all assignments together before updating any voice reference."""
    vectors = {key: unit(vec) for key, vec in vectors.items()}
    keys = list(vectors)
    scores = [[similarity(vectors[key], ref) for key in keys] for ref in anchors]
    ids = {}
    for j, i in voice_pairs(scores).items():
        key = keys[j]
        ids[key] = i + 1
        alternative = max((s[j] for k, s in enumerate(scores) if k != i), default=-2.0)
        # Never train the next block's reference on an ambiguous utterance.
        if alternative >= VOICE_THRESHOLD and scores[i][j] - alternative < 0.1:
            if uncertain is not None:
                uncertain.add(key)
            continue
        anchors[i] = unit([a * 3 + b for a, b in zip(anchors[i], vectors[key], strict=True)])
    limit = hint or MAX_SPEAKERS
    pending = {key: vec for key, vec in vectors.items() if key not in ids}
    # An automatic local split can yield more clusters than people. Give
    # distinct voices priority over near duplicates, even in the first block.
    nearest = {
        key: max((similarity(vec, ref) for ref in anchors), default=-2.0)
        for key, vec in pending.items()
    }
    while pending and len(anchors) < limit:
        if len(anchors) + len(pending) > limit:
            key = min(pending, key=lambda k: (not pending[k], nearest[k]))
        else:
            key = next(iter(pending))
        vec = pending.pop(key)
        anchors.append(vec)
        ids[key] = len(anchors)
        if len(anchors) + len(pending) > limit:
            for k, v in pending.items():
                nearest[k] = max(nearest[k], similarity(v, vec))
    for key, vec in pending.items():
        # Include anchors that were created or adjusted during this block.
        options = range(1, len(anchors) + 1)
        ids[key] = max(
            options, key=lambda i: (similarity(vec, anchors[i - 1]), i not in ids.values())
        )
        if uncertain is not None:
            uncertain.add(key)
    return ids


def read_block(wav, begin, seconds):
    left = wav.getnframes() - begin
    frames = seconds * RATE
    wav.setpos(begin)
    if left <= frames + RATE * 5:
        return wav.readframes(left)
    pcm = wav.readframes(frames)
    # Look for quiet audio near the end rather than splitting in the middle of a word.
    n = min(frames // 4, RATE * 7)
    tail = array("h", pcm[-2 * n :])
    hop = RATE // 10
    cut = min(
        range(n - hop, hop, -hop),
        key=lambda i: sum(map(abs, tail[i - hop : i + hop : 4])),
    )
    return pcm[: (frames - n + cut) * 2]


def checkpoint(path, state):
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


async def transcribe(folder, hint, progress, *, block_seconds=BLOCK_SECONDS, legacy_hint=None):
    saved = folder / "checkpoint.json"
    rows, anchors, begin = [], [], 0
    if saved.is_file():
        state = await asyncio.to_thread(lambda: json.loads(saved.read_text()))
        # Before the recording-wide pass, checkpoints could already have a
        # user-selected limit. Only resume those with the original setting.
        if legacy_hint and state["hint"] == legacy_hint:
            hint = legacy_hint
        if state["hint"] == hint:
            rows, anchors, begin = state["rows"], state["anchors"], state["offset"]
    with wave.open(str(folder / "audio.wav"), "rb") as wav:
        total = wav.getnframes()
        multi = total > RATE * (block_seconds + 5)
        while begin < total:
            pcm = await asyncio.to_thread(read_block, wav, begin, block_seconds)
            if not pcm:
                raise RecordingError("录音未完整读取，请重新导入")
            size = len(pcm) // 2

            async def notify(value, offset=begin, frames=size):
                phase = "区分讲话人" if value < 68 else "识别文字"
                await progress(phase, int(100 * (offset + frames * value / 100) / total))

            turns, vectors = await recognize(pcm, None if multi else hint, notify)
            # One long turn can be split into several slices before a short
            # interjection in the middle of that turn is emitted by the worker.
            turns.sort(key=lambda t: t["start"])
            local = {t["speaker"]: vectors.get(t["speaker"], []) for t in turns}
            uncertain = {k for k, v in local.items() if multi and not v}
            ids = match(anchors, local, hint, uncertain=uncertain)
            active = []
            for t in turns:
                speaker = ids[t["speaker"]]
                start = begin // 16 + t["start"]
                end = min(total // 16, begin // 16 + t["end"])
                if start >= end:
                    continue
                if len(rows) >= MAX_ROWS:
                    raise RecordingError("录音片段过多，请拆分文件后导入")
                flags = []
                if end - start < 1000 or not t["text"]:
                    flags.append("短句" if t["text"] else "未听清")
                if t["speaker"] in uncertain:
                    flags.append("核对讲话人")
                active = [r for r in active if r["end"] > start + 100]
                for prior in active:
                    if speaker == prior["speaker"] or end - start <= 100:
                        continue
                    if "重叠" not in flags:
                        flags.append("重叠")
                    if "重叠" not in prior["flags"]:
                        prior["flags"].append("重叠")
                rows.append(
                    {
                        "id": len(rows) + 1,
                        "start": start,
                        "end": end,
                        "speaker": speaker,
                        "text": t["text"],
                        "flags": flags,
                    }
                )
                active.append(rows[-1])
            begin += size
            if multi:
                # A final checkpoint needs the transcript only. It is deleted
                # by the caller AFTER the database has committed the result.
                writing = asyncio.create_task(
                    asyncio.to_thread(
                        checkpoint,
                        saved,
                        {
                            "hint": hint,
                            "rows": rows,
                            "anchors": anchors if begin < total else [],
                            "offset": begin,
                        },
                    )
                )
                try:
                    await asyncio.shield(writing)
                except asyncio.CancelledError:
                    # Pausing or deleting must not race a still-running rename.
                    await writing
                    raise
    if not rows or not any(t["text"] for t in rows):
        raise RecordingError("没有识别到清晰的发言。请检查录音或尝试指定讲话人数。")
    return rows
