"""Recording library and editing, through the same routes as the signed-in app."""

import asyncio
import io
import time
import wave
from pathlib import Path

import pytest

from swarm import api
from swarm import meeting_audio as audio
from swarm import meeting_voices as voices
from tests.test_features import OTHER, USER
from tests.test_features import web as web  # noqa: F401
from tests.test_mysql import mysql as mysql  # noqa: F401

TITLE = "研发例会.m4a"


@pytest.fixture
def speech(monkeypatch):
    async def normalize(source, dest):
        assert source.name == "source.m4a"
        with wave.open(str(dest), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", ""))
            out.writeframes(bytes(16000 * 2 * 7))
        return 7000

    async def recognize(pcm, hint, progress):
        await progress(50)
        return [
            {"start": 20, "end": 2000, "speaker": 8, "text": "周五提交原型。"},
            {"start": 1810, "end": 4000, "speaker": 1, "text": "未选绝密内容"},
            {"start": 5100, "end": 6800, "speaker": 2, "text": "等待设计确认。"},
        ], {}

    monkeypatch.setattr(audio, "available", lambda: True)
    monkeypatch.setattr(audio, "normalize", normalize)
    monkeypatch.setattr(audio, "recognize", recognize)

    async def profiles(folder, solo):
        # Mock the second acoustic pass as well as the first. The WAV is silent.
        return {g: [int(g == i) for i in solo] for g in solo}

    monkeypatch.setattr(voices, "profiles", profiles)
    return recognize


def poll(c, url, states=("ready", "failed"), timeout=8):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        r = c.get(url)
        r.raise_for_status()
        record = r.json()
        if record["status"] in states:
            return record
        time.sleep(0.025)
    pytest.fail(f"Timed out waiting for {states}, last state {record.get('status')}")


def upload(c, room):
    r = c.post(room + "/meetings", params={"filename": TITLE}, content=b"\0\0\0\x18ftypM4A data")
    assert r.status_code == 200, r.text
    return room + "/meetings/" + r.json()["id"]


def annotated(c, room):
    path = upload(c, room)
    record = poll(c, path)
    assert record["status"] == "ready"
    result = c.put(
        path + "/transcript",
        json={
            "revision": record["revision"],
            "title": "发布讨论",
            "confirmed": True,
            "speakers": [{"id": 1, "name": "小吴", "role": "产品"}, {"id": 2, "name": "客户乙"}],
            "edits": [{"id": 3, "speaker": 1, "text": "等设计师确认。"}],
        },
    )
    assert result.status_code == 200, result.text
    return path, result.json()


def test_flow_privacy_merge_and_revision(web, speech):
    c, room = web
    path, updated = annotated(c, room)
    record = c.get(path).json()
    assert record == updated and record["confirmed"]
    assert record["duration"] == 7000 and record["title"] == "发布讨论"
    assert [s["speaker"] for s in record["segments"]] == [1, 2, 1]
    assert len(record["speakers"]) == 2
    assert "重叠" in record["segments"][0]["flags"]
    assert record["segments"][2]["text"] == "等设计师确认。"
    index = c.get(room + "/meetings").json()
    assert index["available"] and len(index["items"]) == 1
    assert not ({"segments", "speakers", "payload"} & index["items"][0].keys())
    clip = c.get(path + "/clip?start=100&end=1500")
    with wave.open(io.BytesIO(clip.content), "rb") as wav:
        assert wav.getnframes() == 22400
    assert c.get(path + "/clip?start=5&end=90000").status_code == 422
    transcript = c.get(path + "/transcript.txt")
    assert (
        "00:00:05" in transcript.text and "小吴" in transcript.text and "设计师" in transcript.text
    )
    assert "00:00:05,100 --> 00:00:06,800" in c.get(path + "/transcript.srt").text
    payload = {k: record[k] for k in ("revision", "title", "confirmed", "speakers")}
    edit = path + "/transcript"
    assert c.put(edit, json=payload | {"revision": record["revision"] - 1}).status_code == 409
    assert c.put(edit, json=payload | {"speakers": record["speakers"][:1]}).status_code == 422
    invalid = {"id": 1, "speaker": 2, "text": "篡改时间", "start": 500}
    assert c.put(edit, json=payload | {"edits": [invalid]}).status_code == 422
    another = c.post("/api/rooms", json={"name": "其他群"}).json()["id"]
    assert c.get(path.replace(room, f"/api/rooms/{another}")).status_code == 404
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    for suffix in ("", "/clip?start=1&end=400", "/transcript.txt", "/source"):
        assert c.get(path + suffix).status_code == 404
    assert c.delete(path).status_code == 404
    c.post("/api/auth/login", json=USER).raise_for_status()
    folder = api.store.private / "meetings" / record["id"]
    assert (folder / "audio.wav").is_file()
    assert c.get(path + "/source").content.endswith(b"data")
    assert c.delete(path).status_code == 200
    assert not folder.exists()
    assert c.get(path).status_code == 404
    assert c.get(room + "/meetings").json()["items"] == []


def test_bad_import_is_rejected_before_queueing(web, speech, monkeypatch):
    c, room = web
    url = room + "/meetings"
    for name in ("../../x.m4a", "a.mov", "a.py", ".mp3", "..\\a.wav"):
        assert c.post(url, params={"filename": name}, content=b"a").status_code == 422
    assert (
        c.post(url, params={"filename": TITLE, "speakers": 1000}, content=b"a").status_code == 422
    )
    assert c.post(url, params={"filename": TITLE}, content=b"not audio").status_code == 422
    monkeypatch.setattr(audio, "MAX_BYTES", 10)
    assert c.post(url, params={"filename": TITLE}, content=b"x" * 11).status_code == 413
    assert c.get(url).json()["items"] == []
    assert not list((api.store.private / "meetings").iterdir())
    monkeypatch.setattr(audio, "available", lambda: False)
    assert c.post(url, params={"filename": TITLE}, content=b"a").status_code == 503


def test_pause_restart_failure_resume(web, speech, monkeypatch):
    c, room = web

    async def waiting(pcm, hint, progress):
        await progress(40)
        await asyncio.Event().wait()

    monkeypatch.setattr(audio, "recognize", waiting)
    path = upload(c, room)
    poll(c, path, ("processing",))
    assert c.post(path + "/pause").status_code == 200
    assert poll(c, path, ("paused",))["status"] == "paused"

    async def broken(*args):
        raise audio.RecordingError("清晰度不足")

    monkeypatch.setattr(audio, "recognize", broken)
    assert c.post(path + "/resume").status_code == 200
    assert poll(c, path)["error"] == "清晰度不足"
    monkeypatch.setattr(audio, "recognize", speech)
    assert c.post(path + "/resume?speakers=3").status_code == 200
    assert poll(c, path)["hint"] == 3
    assert c.post(path + "/resume").status_code == 409
    assert c.post(path + "/pause").status_code == 409
    assert len(list(Path(api.store.private / "meetings").iterdir())) == 1


def test_failed_final_save_preserves_recovery_until_database_commit(web, speech, monkeypatch):
    c, room = web
    execute = api.store.execute
    transcribe = audio.transcribe
    calls = 0
    committed = False

    async def two_blocks(folder, hint, update, **options):
        return await transcribe(folder, hint, update, block_seconds=1, **options)

    async def recognize(*args):
        nonlocal calls
        calls += 1
        return [{"speaker": 1, "start": 0, "end": 500, "text": "示例"}], {1: [0.5, 0.4]}

    async def fail_once(sql, args=()):
        nonlocal committed
        if "SET status='ready'" in sql and not committed:
            committed = True
            raise OSError("simulated failure")
        return await execute(sql, args)

    monkeypatch.setattr(api.store, "execute", fail_once)
    monkeypatch.setattr(audio, "transcribe", two_blocks)
    monkeypatch.setattr(audio, "recognize", recognize)
    path = upload(c, room)
    row = poll(c, path)
    assert row["status"] == "failed" and calls >= 2
    saved = api.store.private / "meetings" / row["id"] / "checkpoint.json"
    assert saved.is_file()
    first = calls
    c.post(path + "/resume").raise_for_status()
    assert poll(c, path)["status"] == "ready"
    assert calls == first and not saved.exists()


async def test_reopen_preserves_paused_work_and_clears_incomplete_upload(tmp_path, monkeypatch):
    from swarm import db, meetings

    monkeypatch.setattr(db, "ROOT", tmp_path)
    monkeypatch.setenv("SWARM_STORAGE", "sqlite")
    store = db.Store()
    await store.open()
    try:
        library = meetings.Library(store, lambda *_: None)
        await library.open()
        key = "a" * 32
        await store.execute(
            "INSERT INTO swarm_meetings VALUES(%s, 1, '例会', '.wav', 1, 1, 1, 0, 60000,"
            " 120000, 'processing', '识别', 41, '', 0, '{}')",
            (key,),
        )
        abandoned = library.root / ("b" * 32 + ".incoming")
        abandoned.mkdir()
        recovering = library.root / (key + ".deleting")
        recovering.mkdir()
        (recovering / "checkpoint.json").write_text("{}")
        scratch = library.root / ("d" * 32 + ".exporting")
        scratch.mkdir()
        (scratch / "selection.wav").write_bytes(b"partial")
        await library.open()
        restored = await library.get(1, key)
        assert restored["status"] == "paused" and restored["progress"] == 41
        assert (library.root / key / "checkpoint.json").is_file()
        assert not abandoned.exists() and not recovering.exists() and not scratch.exists()
        await store.execute("UPDATE swarm_meetings SET status='ready' WHERE id=%s", (key,))
        (library.root / key / "checkpoint.part").write_text("partial")
        await library.open()
        assert not list((library.root / key).glob("checkpoint.*"))
    finally:
        await store.close()


def test_one_use_mac_ticket_bound_to_user_room_type_and_cannot_follow_links(web, speech):
    c, room = web
    rid = room.rsplit("/", 1)[-1]
    uid = c.get("/api/auth/status").json()["user"]["id"]
    token = "3" * 32
    inbox = api.store.private / "meeting-inbox"
    inbox.mkdir(exist_ok=True)
    path = inbox / f"{uid}-{rid}-{token}.m4a"
    file = api.store.private / "original.m4a"
    file.write_bytes(b"\0\0\0\x18ftypM4A recording")
    path.symlink_to(file)
    url = room + "/meetings"
    params = {"filename": "来自手机.m4a", "ticket": token}
    assert c.post(url, params=params).status_code == 404
    path.unlink()
    path.write_bytes(file.read_bytes())
    assert c.post(url, params=params | {"ticket": "../original"}).status_code == 422
    assert c.post(url, params=params | {"filename": "语音.mp3"}).status_code == 404
    other_room = c.post("/api/rooms", json={"name": "另一群"}).json()["id"]
    assert c.post(f"/api/rooms/{other_room}/meetings", params=params).status_code == 404
    result = c.post(url, params=params)
    assert result.status_code == 200 and not path.exists()
    assert c.post(url, params=params).status_code == 404
    saved = poll(c, url + "/" + result.json()["id"])
    assert saved["title"] == "来自手机" and saved["size"] == file.stat().st_size
    assert file.read_bytes().endswith(b"recording")
