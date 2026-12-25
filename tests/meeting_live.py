"""Opt-in real meeting check. Only the pinned public four-speaker sample is accepted.

python -m tests.meeting_live [--bundle] [--scenario] [--followup]
The optional scenario adds explicitly fictional minutes as manual corrections.
Followup uses two additional real turns to check narrower and disjoint scopes.
Uses a disposable clean-install data directory and the local Codex login.
"""

import argparse
import asyncio
import hashlib
import io
import json
import os
import secrets
import subprocess
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from xml.etree import ElementTree

import httpx

from tests.desktop_live import server

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / ".runtime/meeting-qa/packages/0-four-speakers-zh.wav"
DIGEST = "bedf036caed208386c67b4ef4b11f83d74dd0d420b102163a1c33cd09cde7010"


@asynccontextmanager
async def source(folder):
    os.environ.update(SWARM_CLEAN_INSTALL="1", SWARM_STORAGE="sqlite", SWARM_DATA_DIR=str(folder))
    from swarm import api

    base = "http://127.0.0.1:8110"
    async with (
        api.lifespan(api.app),
        httpx.AsyncClient(
            base_url=base,
            headers={"X-Swarm-Local": "1", "Origin": base},
            transport=httpx.ASGITransport(app=api.app),
            timeout=50,
            trust_env=False,
        ) as c,
    ):
        yield {"setup": str(api.store.setup_path)}, base, c


async def wait(c, url, terminal, seconds):
    last = ""
    async with asyncio.timeout(seconds):
        while True:
            data = (await c.get(url)).raise_for_status().json()
            state = (
                data["status"],
                data.get("phase"),
                [(w["name"], w["phase"]) for w in data.get("writers", [])],
            )
            if state != last:
                print(state, flush=True)
                last = state
            if data["status"] in terminal:
                return data
            await asyncio.sleep(0.4)


async def followup_check(c, path, body):
    saved = []
    for mode, speaker, writer, prompt, expected in [
        ("question", 2, 0, "小方打算哪一天整理检查清单？只依据发言回答。", "清单"),
        ("actions", 1, 1, "只列出明确约定的验收任务和期限。", "验收"),
    ]:
        request = body | {
            "mode": mode,
            "question": prompt,
            "speakers": [speaker],
            "writers": [body["writers"][writer]],
        }
        run = (await c.post(path + "/notes", json=request)).raise_for_status().json()
        url = path + "/notes/" + run["id"]
        saved.append(url)
        out = await wait(c, url, {"done", "partial", "failed"}, 400)
        assert out["status"] == "done" and out["mode"] == mode
        assert len(out["writers"]) == 1 and out["writers"][0]["id"] == request["writers"][0]
        assert {s["speaker"] for s in out["evidence"]} == {speaker}
        result = out["writers"][0]["result"]
        text = json.dumps(result, ensure_ascii=False)
        assert expected in text
        assert ("验收" if speaker == 2 else "清单") not in text and "蜂鸟保密协议" not in text
        if mode == "actions":
            assert result["actions"]
        print("PASS", mode, speaker, result["sources"], out["writers"][0]["chunks"], "chunks")
    assert len((await c.get(path)).json()["notes"]) == 3
    return saved


async def run(bundle, scenario, followup=False):
    assert hashlib.sha256(SAMPLE.read_bytes()).hexdigest() == DIGEST
    with tempfile.TemporaryDirectory(prefix="gptbot-meeting-") as folder:
        root = await asyncio.to_thread(Path(folder).resolve)
        sound = root / "语音备忘录 例会.m4a"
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
        account = {"username": "会议测试", "password": secrets.token_urlsafe(20)}
        async with (server if bundle else source)(root) as (info, _, c):
            (
                await c.post(
                    "/api/auth/setup",
                    json=account
                    | {"code": (await asyncio.to_thread(Path(info["setup"]).read_text)).strip()},
                )
            ).raise_for_status()
            rid = (
                (await c.post("/api/rooms", json={"name": "会议验证"}))
                .raise_for_status()
                .json()["id"]
            )
            room = f"/api/rooms/{rid}"
            writers = (await c.get(room)).raise_for_status().json()["members"][:2]
            assert len(writers) == 2
            started = time.monotonic()
            path = room + "/meetings"
            data = (
                (await c.post(path, params={"filename": sound.name}, content=sound.read_bytes()))
                .raise_for_status()
                .json()
            )
            path += "/" + data["id"]
            record = await wait(c, path, {"ready", "failed"}, 180)
            assert record["status"] == "ready", record.get("error")
            assert len(record["speakers"]) == 4 and len(record["segments"]) >= 6
            print(
                "M4A",
                record["duration"],
                "ms",
                len(record["segments"]),
                "segments",
                round(time.monotonic() - started, 2),
                "s",
                flush=True,
            )
            assert (await c.get(path + "/clip?start=500&end=2300")).content[:4] == b"RIFF"
            speakers = record["speakers"]
            speakers[0].update(name="小林", role="主持人")
            speakers[1].update(name="小方", role="记录")
            edits = []
            if scenario:
                edits = [
                    {
                        "id": 1,
                        "speaker": 1,
                        "text": "仅为测试的虚构会议。决定周五上线导出功能，小林周四下班前完成验收，预算待确认。",
                    },
                    {"id": 2, "speaker": 2, "text": "小方负责在周三整理检查清单并发给小林。"},
                    {
                        "id": 4,
                        "speaker": 3,
                        "text": "不在本次整理的内容中。测试代号为蜂鸟保密协议。",
                    },
                ]
            patch = {
                "revision": record["revision"],
                "speakers": speakers,
                "title": "示例会议",
                "edits": edits,
                "confirmed": True,
            }
            record = (await c.put(path + "/transcript", json=patch)).raise_for_status().json()
            selected = [1, 2] if scenario else [1]
            body = {
                "speakers": selected,
                "writers": [w["id"] for w in writers],
                "revision": record["revision"],
            }
            call = await c.post(path + "/notes", json=body)
            run_id = call.raise_for_status().json()["id"]
            url = path + "/notes/" + run_id
            out = await wait(c, url, {"done", "failed", "partial"}, 400)
            assert out["status"] == "done", [(w["name"], w["phase"]) for w in out["writers"]]
            assert len(out["writers"]) == 2 and all(w["chunks"] > 0 for w in out["writers"])
            assert out["evidence"] and all(v["speaker"] in selected for v in out["evidence"])
            assert "蜂鸟保密协议" not in json.dumps(out, ensure_ascii=False)
            for w in out["writers"]:
                print(
                    w["name"],
                    w["role"],
                    w["model"],
                    w["chunks"],
                    "chunks",
                    w["result"]["sources"],
                    len(w["result"]["actions"]),
                    "actions",
                    flush=True,
                )
                if scenario:
                    assert w["result"]["actions"]
            for ext in ("xlsx", "docx", "pptx"):
                r = (await c.get(url + "/export/" + ext)).raise_for_status()
                with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                    assert z.testzip() is None
                    xml = [z.read(n) for n in z.namelist() if n.endswith(".xml")]
                    assert xml and all(ElementTree.fromstring(part) is not None for part in xml)
                    assert "蜂鸟保密协议".encode() not in b"".join(xml)
                    print(ext, len(r.content))
            assert (await c.get(room)).json()["messages"][0]["report"]["meeting"]["note"] == run_id
            extra = await followup_check(c, path, body) if followup else []
            assert (await c.get(url)).raise_for_status().json() == out
            (await c.delete(path)).raise_for_status()
            for saved in [url, *extra]:
                assert (await c.get(saved)).status_code == 404
            assert not (await c.get(room)).json()["messages"]
            assert sound.is_file()
            print(
                "PASS", "bundle" if bundle else "source", round(time.monotonic() - started, 2), "s"
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", action="store_true")
    parser.add_argument("--scenario", action="store_true")
    parser.add_argument("--followup", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.bundle, args.scenario or args.followup, args.followup))
