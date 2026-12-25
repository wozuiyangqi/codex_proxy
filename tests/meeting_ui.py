"""Native WKWebView acceptance. Uses a private account, not the user's live app."""

import argparse
import asyncio
import hashlib
import io
import json
import os
import secrets
import socket
import subprocess
import tempfile
import wave
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn

from tests.desktop_live import server
from tests.meeting_live import DIGEST, ROOT, SAMPLE, wait

QA = ROOT / ".runtime/meeting-qa"


@asynccontextmanager
async def development(folder):
    os.environ.update(SWARM_CLEAN_INSTALL="1", SWARM_STORAGE="sqlite", SWARM_DATA_DIR=str(folder))
    from swarm import api

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        service = uvicorn.Server(
            uvicorn.Config(
                api.app,
                access_log=False,
                log_level="error",
                ws="websockets-sansio",
                loop="asyncio",
                http="h11",
            )
        )
        task = asyncio.create_task(service.serve(sockets=[sock]))
        try:
            while not service.started:
                if task.done():
                    await task
                await asyncio.sleep(0.02)
            host = f"http://127.0.0.1:{port}"
            info = {
                "setup": str(api.store.setup_path),
                "port": port,
                "data": str(api.store.private),
            }
            async with httpx.AsyncClient(
                base_url=host,
                headers={"X-Swarm-Local": "1", "Origin": host},
                timeout=60,
                trust_env=False,
            ) as c:
                yield info, host, c
        finally:
            service.should_exit = True
            await task


def pcm(data):
    with wave.open(io.BytesIO(data), "rb") as source:
        assert (source.getframerate(), source.getnchannels(), source.getsampwidth()) == (
            16000,
            1,
            2,
        )
        return source.readframes(source.getnframes())


def verify_clips(root, data, first, second):
    def track(record):
        return pcm((Path(data) / "meetings" / record["id"] / "audio.wav").read_bytes())

    raw = track(second)

    def portion(index):
        row = second["segments"][index - 1]
        return raw[row["start"] * 32 : row["end"] * 32]

    assert pcm((root / "cut-1.wav").read_bytes()) == portion(3)
    encoded = root / "cut-2.m4a"
    assert encoded.read_bytes()[4:8] == b"ftyp"
    decoded = root / "decoded.wav"
    subprocess.run(
        ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", encoded, decoded], check=True
    )
    expected = portion(1) + portion(3)
    actual = pcm(decoded.read_bytes())
    assert abs(len(actual) - len(expected)) <= 32
    from array import array
    from math import sqrt

    left, right = array("h", expected), array("h", actual)
    pairs = zip(left, right, strict=False)
    similarity = sum(a * b for a, b in pairs) / sqrt(
        sum(a * a for a in left) * sum(b * b for b in right)
    )
    assert similarity > 0.88, similarity
    assert (
        pcm((root / "cut-3.wav").read_bytes())
        == raw[200 * 32 : 1200 * 32] + raw[3000 * 32 : 4237 * 32]
    )
    assert pcm((root / "cut-4.wav").read_bytes()) == track(first) + raw
    assert not list((Path(data) / "meetings").glob("*.exporting"))
    print(
        "PASS exact WAV, M4A correlation", round(similarity, 4), "manual cuts, two whole recordings"
    )


async def exercise(bundle, small, layout, clips=False, voices=False):
    layout = layout or clips or voices
    assert hashlib.sha256(SAMPLE.read_bytes()).hexdigest() == DIGEST
    folder_name = "small" if small else "screens"
    if clips:
        folder_name = "clips-" + folder_name
    if voices:
        folder_name = "voices-" + folder_name
    if bundle:
        folder_name = "packaged-" + folder_name
    previews = QA / folder_name
    previews.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="gptbot-private-meeting-ui-") as dirname:
        root = await asyncio.to_thread(Path(dirname).resolve)
        sound = root / "项目周会（示例）.m4a"
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-i",
                SAMPLE,
                "-ac",
                "2",
                "-ar",
                "48000",
                sound,
            ],
            check=True,
        )
        credentials = {"username": "会议演示", "password": secrets.token_urlsafe(20)}
        async with (server if bundle else development)(root) as (info, _, c):
            code = await asyncio.to_thread(Path(info["setup"]).read_text)
            (
                await c.post("/api/auth/setup", json=credentials | {"code": code.strip()})
            ).raise_for_status()
            rid = (
                (await c.post("/api/rooms", json={"name": "产品讨论组"}))
                .raise_for_status()
                .json()["id"]
            )
            room = f"/api/rooms/{rid}"
            if clips:
                first = (
                    (
                        await c.post(
                            room + "/meetings",
                            params={"filename": "上午访谈.wav"},
                            content=SAMPLE.read_bytes(),
                        )
                    )
                    .raise_for_status()
                    .json()
                )
                first = await wait(c, room + "/meetings/" + first["id"], {"ready", "failed"}, 100)
                assert first["status"] == "ready"
            args = credentials | {
                "port": info["port"],
                "sample": str(sound),
                "folder": info["data"],
                "previews": str(previews),
                "small": small,
                "layout": layout,
                "clips": clips,
                "voices": voices,
                "downloads": str(root),
            }
            ui = await asyncio.create_subprocess_exec(
                QA / "MeetingUI", stdin=asyncio.subprocess.PIPE
            )
            try:
                await asyncio.wait_for(ui.communicate(json.dumps(args).encode()), 240)
            finally:
                if ui.returncode is None:
                    ui.terminate()
                    await ui.wait()
            assert ui.returncode == 0, ui.returncode
            rows = (await c.get(room)).raise_for_status().json()["messages"]
            if not layout:
                assert len(rows) == 1 and "meeting" in rows[0]["report"]
                for ext in ("docx", "xlsx", "pptx"):
                    path = root / ("meeting." + ext)
                    with zipfile.ZipFile(path) as z:
                        assert z.testzip() is None
            else:
                assert not rows
            recordings = (await c.get(room + "/meetings")).raise_for_status().json()["items"]
            assert len(recordings) == (2 if clips else 1)
            if voices:
                path = room + "/meetings/" + recordings[0]["id"]
                result = (await c.get(path)).raise_for_status().json()
                assert result["revision"] == 3 and result["confirmed"]
                speakers = {s["id"]: s for s in result["speakers"]}
                assert len(speakers) == 4
                assert speakers[1]["name"] == "林悦" and speakers[2]["role"] == "后端研发"
                turns = result["segments"]
                assert {s["voice"] for s in turns} == {1, 2, 3, 4}
                assert "今天确认导出功能" in turns[0]["text"]
                for s in turns:
                    kind = speakers[s["speaker"]].get("kind", "person")
                    assert kind == {3: "review", 4: "background"}.get(s["voice"], "person")
                    if kind == "review":
                        assert "核对讲话人" in s["flags"]
                assert result["notes"] == [] and "vector" not in json.dumps(turns)
                assert (
                    Path(info["data"]) / "meetings" / result["id"] / "source.m4a"
                ).read_bytes() == sound.read_bytes()
                print("PASS persisted original group IDs, speaker scope, prior edits and source")
            if clips:
                second = (
                    (await c.get(room + "/meetings/" + recordings[0]["id"]))
                    .raise_for_status()
                    .json()
                )
                assert second["revision"] > 1 and not second["confirmed"]
                await asyncio.to_thread(verify_clips, root, info["data"], first, second)
                (await c.delete(room + "/meetings/" + first["id"])).raise_for_status()
            (await c.delete(room + "/meetings/" + recordings[0]["id"])).raise_for_status()
            assert sound.exists()
            print("PASS native WebKit, no task sent, original retained", folder_name)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--bundle", action="store_true")
    p.add_argument("--small", action="store_true")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument(
        "--clips", action="store_true", help="Check local recording downloads without Codex"
    )
    modes.add_argument(
        "--voices", action="store_true", help="Check local calibration without Codex"
    )
    p.add_argument("--layout", action="store_true", help="Stop before sending to Codex")
    a = p.parse_args()
    asyncio.run(exercise(a.bundle, a.small, a.layout, a.clips, a.voices))
