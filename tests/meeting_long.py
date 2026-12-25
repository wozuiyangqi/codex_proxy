"""Opt-in restart check with >1 hour of repeated published speech, no Codex turn."""

import argparse
import asyncio
import hashlib
import secrets
import subprocess
import tempfile
import time
import wave
from collections import Counter
from pathlib import Path

from tests.desktop_live import server
from tests.meeting_live import DIGEST, SAMPLE
from tests.meeting_ui import development


def repeated(root, count, codec):
    assert hashlib.sha256(SAMPLE.read_bytes()).hexdigest() == DIGEST
    source = root / "一小时压力测试.wav"
    with wave.open(str(SAMPLE), "rb") as sample, wave.open(str(source), "wb") as out:
        out.setparams(sample.getparams())
        audio = sample.readframes(sample.getnframes())
        for _ in range(count):
            out.writeframes(audio)
    if codec == "wav":
        return source
    target = source.with_suffix(".m4a")
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            source,
            "-ar",
            "44100",
            "-ac",
            "1",
            "-c:a",
            codec,
            target,
        ],
        check=True,
    )
    return target


async def stream(path):
    with path.open("rb") as f:
        while data := await asyncio.to_thread(f.read, 1024**2):
            yield data


def fingerprint(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_export(source, joined, intervals):
    """Compare to the exact public PCM, including cuts from different pages."""
    with wave.open(str(source), "rb") as before, wave.open(str(joined), "rb") as after:
        assert before.getparams()[:3] == after.getparams()[:3]
        count = 0
        for start, end in intervals:
            before.setpos(start)
            left = end - start
            while left:
                n = min(16000 * 15, left)
                ref = before.readframes(n)
                assert len(ref) == n * 2 and after.readframes(n) == ref
                left -= n
                count += n
        assert after.getnframes() == count and not after.readframes(1)
    return count


async def verify_download(c, url, row, folder, root):
    out = root / "合并片段.wav"
    source = folder / "audio.wav"
    segments = row["segments"]
    picks = [segments[i] for i in range(0, len(segments), 40)]
    if picks[-1] != segments[-1]:
        picks.append(segments[-1])
    # Adjacent turns at the end of the recording can include simultaneous
    # speech. Compare each requested sample once, including in that case.
    expected = []
    through = 0
    for turn in picks:
        begin = max(through, turn["start"])
        if turn["end"] > begin:
            expected.append((begin * 16, turn["end"] * 16))
            through = turn["end"]
    item = {"key": row["id"], "revision": row["revision"]}
    whole_frames = await asyncio.to_thread(frame_count, source)
    for case, choice, intervals in [
        (
            "pages",
            {"segments": [s["id"] for s in reversed(picks)]},
            expected,
        ),
        ("whole", {"whole": True}, [(0, whole_frames)]),
    ]:
        begin = time.monotonic()
        async with c.stream(
            "POST",
            url + "/export-audio",
            json={"items": [item | choice], "format": "wav"},
            timeout=180,
        ) as response:
            response.raise_for_status()
            with out.open("wb") as file:
                async for block in response.aiter_bytes(chunk_size=1024**2):
                    await asyncio.to_thread(file.write, block)
        elapsed = round(time.monotonic() - begin, 2)
        size = await asyncio.to_thread(check_export, source, out, intervals)
        assert not list(folder.parent.glob("*.exporting"))
        print(
            "PASS export",
            case,
            "spans",
            len(intervals),
            "seconds",
            size / 16000,
            "bytes",
            out.stat().st_size,
            "transfer",
            elapsed,
            "s",
            flush=True,
        )


def frame_count(path):
    with wave.open(str(path), "rb") as f:
        return f.getnframes()


async def run(bundle, count, codec):
    service = server if bundle else development
    auth = {"username": "长录音测试", "password": secrets.token_urlsafe(20)}
    with tempfile.TemporaryDirectory(prefix="gptbot-hour-") as tmp:
        root = await asyncio.to_thread(Path(tmp).resolve)
        if not 6 <= count <= 379:
            raise ValueError("分段恢复验证需要超过五分钟且不超过六小时的样本")
        file = await asyncio.to_thread(repeated, root, count, codec)
        size = file.stat().st_size
        original = await asyncio.to_thread(fingerprint, file)
        start = time.monotonic()
        async with service(root) as (info, _, c):
            code = await asyncio.to_thread(Path(info["setup"]).read_text)
            (await c.post("/api/auth/setup", json=auth | {"code": code.strip()})).raise_for_status()
            rid = (
                (await c.post("/api/rooms", json={"name": "长录音测试"}))
                .raise_for_status()
                .json()["id"]
            )
            url = f"/api/rooms/{rid}/meetings"
            post = await c.post(
                url,
                params={"filename": file.name},
                headers={"Content-Length": str(size)},
                content=stream(file),
            )
            key = post.raise_for_status().json()["id"]
            dest = url + "/" + key
            folder = Path(info["data"]) / "meetings" / key
            check = folder / "checkpoint.json"
            print("upload", codec, size, "bytes", original, flush=True)
            async with asyncio.timeout(300):
                while not check.exists():
                    row = (await c.get(dest)).raise_for_status().json()
                    assert row["status"] != "failed", row.get("error")
                    await asyncio.sleep(0.8)
            paused = (await c.post(dest + "/pause")).raise_for_status().json()
            assert paused["status"] == "paused" and check.is_file()
            print("saved", paused["progress"], "percent. Restarting service", flush=True)
        async with service(root) as (info, _, c):
            (await c.post("/api/auth/login", json=auth)).raise_for_status()
            row = (await c.get(dest)).raise_for_status().json()
            assert row["status"] == "paused" and check.is_file()
            (await c.post(dest + "/resume")).raise_for_status()
            prior = 0
            async with asyncio.timeout(max(1800, 12 * count)):
                while True:
                    row = (await c.get(dest)).raise_for_status().json()
                    if row["status"] == "ready":
                        break
                    assert row["status"] in ("processing", "queued"), row.get("error")
                    if row["progress"] >= prior + 10:
                        prior = row["progress"]
                        print(
                            prior,
                            "percent",
                            row["phase"],
                            int(time.monotonic() - start),
                            "s",
                            flush=True,
                        )
                    await asyncio.sleep(1)
            assert not check.exists()
            segments = row["segments"]
            assert len(segments) > count * 5
            assert abs(row["duration"] - 56861 * count) < count + (100 if codec == "aac" else 0)
            assert segments[-1]["end"] > row["duration"] - 10000
            assert [s["id"] for s in segments] == list(range(1, len(segments) + 1))
            sample = [s["speaker"] for s in segments if "下面我们" in s["text"]]
            print(
                "duration",
                row["duration"],
                "ms, segments",
                len(segments),
                "speaker groups",
                len(row["speakers"]),
                "opener groups",
                dict(Counter(sample)),
                flush=True,
            )
            assert len(row["speakers"]) == 4, Counter(s["speaker"] for s in segments)
            assert len(sample) >= count * 0.9 and len(set(sample)) == 1, Counter(sample)
            assert [s["start"] for s in segments] == sorted(s["start"] for s in segments)
            anchor = segments[-1]
            clip = await c.get(
                dest + "/clip", params={"start": anchor["start"], "end": anchor["end"]}
            )
            assert clip.content.startswith(b"RIFF")
            await verify_download(c, url, row, folder, root)
            (await c.delete(dest)).raise_for_status()
            assert not folder.exists() and file.stat().st_size == size
            assert await asyncio.to_thread(fingerprint, file) == original
            print("PASS restart, last clip, cleanup", round(time.monotonic() - start, 1), "s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", action="store_true")
    parser.add_argument("--count", type=int, default=64)
    parser.add_argument("--codec", choices=("wav", "aac", "alac"), default="wav")
    args = parser.parse_args()
    asyncio.run(run(args.bundle, args.count, args.codec))
