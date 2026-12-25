"""Selection must preserve only the requested PCM frames and the room boundary."""

import asyncio
import io
import os
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from swarm import api, meeting_clips
from tests.test_features import OTHER
from tests.test_features import web as web  # noqa: F401
from tests.test_meetings import poll, upload
from tests.test_meetings import speech as speech  # noqa: F401
from tests.test_mysql import mysql as mysql  # noqa: F401


def read_wav(data):
    with wave.open(io.BytesIO(data), "rb") as reader:
        assert (reader.getnchannels(), reader.getsampwidth(), reader.getframerate()) == (
            1,
            2,
            16000,
        )
        frames = reader.getnframes()
        result = reader.readframes(frames)
        assert len(result) == frames * 2
        return result


def make_record(c, room, offset=0):
    path = upload(c, room)
    row = poll(c, path)
    assert row["status"] == "ready"
    item = {"key": row["id"], "revision": row["revision"]}
    folder = api.store.private / "meetings" / row["id"]
    # Unique frame markers make off-by-one errors, padding and skipped gaps visible.
    data = bytes((i + offset) % 251 for i in range(7000 * 32))
    with wave.open(str(folder / "audio.wav"), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(data)
    return item, folder, data


def export(c, room, *items, fmt="wav"):
    return c.post(room + "/meetings/export-audio", json={"items": items, "format": fmt})


def selected(item, *ids):
    return item | {"segments": list(ids)}


def test_unconfirmed_single_clip_exact_and_noncontiguous_sorted_without_gaps(web, speech):
    c, room = web
    item, folder, raw = make_record(c, room)
    files = {p: p.read_bytes() for p in folder.iterdir()}
    single = export(c, room, selected(item, 2))
    assert single.status_code == 200, single.text[:80]
    assert single.headers["content-type"] == "audio/wav"
    assert "attachment" in single.headers["content-disposition"]
    assert ".wav" in single.headers["content-disposition"]
    assert single.headers["cache-control"] == "no-store"
    assert read_wav(single.content) == raw[1810 * 32 : 4000 * 32]
    result = export(c, room, selected(item, 3, 1))
    assert read_wav(result.content) == raw[20 * 32 : 2000 * 32] + raw[5100 * 32 : 6800 * 32]
    assert {p: p.read_bytes() for p in folder.iterdir()} == files
    assert list(folder.parent.iterdir()) == [folder]
    row = c.get(room + "/meetings/" + item["key"]).json()
    assert not row["confirmed"] and row["revision"] == 1 and not row["notes"]


def test_intersections_and_manual_ranges_are_played_once_even_when_nested(web, speech):
    c, room = web
    item, _, raw = make_record(c, room)
    ranges = [{"start": 6500, "end": 7000}, {"start": 0, "end": 21}, {"start": 400, "end": 700}]
    result = export(c, room, selected(item, 2, 1) | {"ranges": ranges})
    assert result.status_code == 200
    assert read_wav(result.content) == raw[: 4000 * 32] + raw[6500 * 32 :]
    part = export(c, room, item | {"ranges": [{"start": 198, "end": 203}]})
    assert read_wav(part.content) == raw[198 * 32 : 203 * 32]


def test_multiple_recordings_preserve_user_order_and_whole_including_silence(web, speech):
    c, room = web
    one, _, a = make_record(c, room)
    two, _, b = make_record(c, room, 28)
    result = export(c, room, two | {"whole": True}, one | {"whole": True})
    assert result.status_code == 200
    assert read_wav(result.content) == b + a
    result = export(c, room, selected(two, 3), selected(one, 1))
    assert read_wav(result.content) == b[5100 * 32 : 6800 * 32] + a[20 * 32 : 2000 * 32]


def test_fail_closed_invalid_selection_scope_and_stale_record(web, speech):
    c, room = web
    item, _, _ = make_record(c, room)
    valid = selected(item, 1)
    assert export(c, room).status_code == 422
    assert export(c, room, valid, valid).status_code == 422
    for update in (
        {},
        {"segments": []},
        {"segments": [1, 8]},
        {"segments": [2, 2]},
        {"segments": [True]},
        {"segments": ["2"]},
        {"segments": [0]},
        {"segments": [1], "whole": True},
        {"whole": False},
        {"whole": 1},
        {"ranges": [{"start": -1, "end": 5}]},
        {"ranges": [{"start": 7, "end": 5}]},
        {"ranges": [{"start": 1, "end": 7001}]},
        {"ranges": [{"start": 0, "end": 0}]},
        {"segments": [1], "path": "private"},
        {"whole": True, "key": "../other"},
    ):
        response = export(c, room, item | update)
        assert response.status_code == 422, update
    assert export(c, room, valid, fmt="zip").status_code == 422
    assert export(c, room, valid | {"revision": 2}).status_code == 409
    assert export(c, room, valid, valid | {"key": "0" * 32}).status_code == 404
    other = "/api/rooms/" + str(c.post("/api/rooms", json={"name": "另一个群"}).json()["id"])
    other_item, _, _ = make_record(c, other)
    assert export(c, room, valid, selected(other_item, 1)).status_code == 404
    assert export(c, other, valid).status_code == 404
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    assert export(c, room, valid).status_code == 404
    c.post("/api/auth/logout").raise_for_status()
    assert export(c, room, valid).status_code == 401


def test_missing_damaged_or_linked_audio_never_yields_a_partial_file(web, speech):
    c, room = web
    first, folder, _ = make_record(c, room)
    second, other, _ = make_record(c, room)
    args = [selected(first, 1), selected(second, 3)]
    clip = other / "audio.wav"
    original = clip.read_bytes()
    clip.write_bytes(original[:-20000])
    assert export(c, room, *args).status_code == 422
    clip.unlink()
    assert export(c, room, *args).status_code == 404
    clip.symlink_to(folder / "audio.wav")
    resp = export(c, room, *args)
    assert resp.status_code in (404, 422) and str(folder) not in resp.text
    assert set(folder.parent.iterdir()) == {folder, other}


def test_longer_than_preview_limit_and_reject_overlong_merge(web, speech, monkeypatch):
    c, room = web
    item, _, raw = make_record(c, room)
    choices = [item | {"whole": True}]
    for offset in range(1, 10):
        extra, _, clip = make_record(c, room, offset)
        choices.append(extra | {"whole": True})
        raw += clip
    response = export(c, room, *choices)
    assert response.status_code == 200 and read_wav(response.content) == raw
    monkeypatch.setattr(meeting_clips, "MAX_MS", 69999)
    assert export(c, room, *choices).status_code == 413
    assert not list((api.store.private / "meetings").glob("*.exporting"))


async def test_cancelled_encoder_cleans_up_before_releasing_slot(tmp_path, monkeypatch):
    entered = asyncio.Event()
    stopped = asyncio.Event()
    lib = SimpleNamespace(root=tmp_path, audio_exports=asyncio.Semaphore(1))

    async def plan(*_):
        return []

    async def hold(sources, target, fmt):
        (target / "partial.m4a").write_bytes(b"temp")
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def disconnected():
        await entered.wait()
        return {"type": "http.disconnect"}

    monkeypatch.setattr(meeting_clips, "plan", plan)
    monkeypatch.setattr(meeting_clips, "render", hold)
    request = SimpleNamespace(receive=disconnected)
    async with asyncio.timeout(2):
        response = await meeting_clips.download(lib, 1, SimpleNamespace(format="m4a"), request)
    assert response.status_code == 204
    assert stopped.is_set() and not lib.audio_exports.locked()
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not os.environ.get("SWARM_SPEECH_TESTS"), reason="Apple AAC encoder")
def test_real_m4a_native_encoder(web, speech, tmp_path):
    import subprocess

    c, room = web
    item, folder, _ = make_record(c, room)
    sample = Path(".runtime/meeting-qa/packages/0-four-speakers-zh.wav")
    with wave.open(str(sample), "rb") as public, wave.open(str(folder / "audio.wav"), "wb") as out:
        out.setparams(public.getparams())
        out.writeframes(public.readframes(16000 * 7))
    resp = export(c, room, selected(item, 3, 1), fmt="m4a")
    assert resp.status_code == 200, resp.text[:100]
    assert resp.headers["content-type"] == "audio/mp4"
    assert resp.content[4:8] == b"ftyp" and ".m4a" in resp.headers["content-disposition"]
    output = tmp_path / "result.m4a"
    output.write_bytes(resp.content)
    pcm = tmp_path / "out.wav"
    subprocess.run(
        ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", output, pcm], check=True
    )
    assert abs(len(read_wav(pcm.read_bytes())) / 32 - 3680) <= 1
    assert list(folder.parent.iterdir()) == [folder]
