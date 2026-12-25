"""Test acoustic grouping independently of the words or the names in a meeting."""

import json
import os
import shutil
import wave

import pytest
from fastapi import HTTPException

from swarm import meeting_audio as audio
from swarm import meeting_notes as notes
from tests.test_features import OTHER
from tests.test_features import web as web  # noqa: F401
from tests.test_meetings import poll, upload
from tests.test_meetings import speech as speech  # noqa: F401
from tests.test_mysql import mysql as mysql  # noqa: F401


def turn(i, group, start, end):
    return dict(id=i, speaker=group, start=start, end=end, text="已校对", flags=[])


def test_reference_audio_excludes_overlaps_and_never_borrows_neighbours():
    from swarm import meeting_voices as voices

    turns = [turn(1, 7, 0, 8100), turn(2, 9, 2400, 3600), turn(3, 5, 3400, 4900)]
    solo, overlaps = voices.evidence(turns)
    assert sorted(solo[7]) == [(0, 2400), (4900, 8100)]
    assert not solo[9] and not solo[5]
    assert overlaps[7, 9] == 1200
    assert overlaps[5, 7] == 1500
    assert overlaps[5, 9] == 200


def test_automatic_groups_merge_repeats_but_do_not_swallow_minor_participants():
    from swarm import meeting_voices as voices

    rows = [
        turn(i, g, i * 20000, i * 20000 + ms)
        for i, (g, ms) in enumerate(
            [(8, 13000), (3, 16000), (12, 9500), (11, 15200), (4, 6000), (22, 360)], 1
        )
    ]
    vectors = {
        8: [1, 0, 0, 0],
        3: [0, 1, 0, 0],
        12: [0.85, 0, 0, 0.4],
        11: [0, 0.90, 0, 0.20],
        4: [0, 0, 1, 0],
        22: [0, 0, 0, 1],
    }
    result = voices.assign(rows, vectors)
    assert result == {8: 8, 3: 3, 12: 8, 11: 3, 4: 4, 22: 0}
    assert voices.assign(list(reversed(rows)), vectors) == result


def test_simultaneous_speakers_are_not_merged_even_with_similar_embeddings():
    from swarm import meeting_voices as voices

    rows = [turn(1, 7, 0, 10100), turn(2, 5, 4400, 14500), turn(3, 8, 20000, 24000)]
    vectors = {7: [1, 0], 5: [0.99, 0.01], 8: [1, 0]}
    mapping = voices.assign(rows, vectors)
    assert mapping[7] == 7 and mapping[5] == 5
    assert mapping[8] == 0  # tied between competing speakers


def test_two_substantial_voices_with_moderate_similarity_are_kept_apart():
    from swarm import meeting_voices as voices

    rows = [turn(1, 7, 0, 20000), turn(2, 2, 19300, 45000)]
    vectors = {7: [1, 0], 2: [0.42, 0.91]}
    for hint in (0, 2):
        assert voices.assign(rows, vectors, hint=hint) == {7: 7, 2: 2}
    assert voices.assign(rows, vectors, hint=1) == {7: 0, 2: 2}
    assert voices.assign(rows, {7: [1, 0], 2: [0.8, 0.2]}) == {7: 2, 2: 2}


def test_all_overlapping_audio_has_no_trustworthy_reference():
    from swarm import meeting_voices as voices

    rows = [turn(1, 3, 0, 8000), turn(2, 5, 0, 8000)]
    assert voices.assign(rows, {}) == {3: 0, 5: 0}


def test_dominant_speaker_audit_only_reads_bounded_nonoverlapping_short_turns():
    from swarm import meeting_voices as voices

    rows = [turn(1, 1, 0, 21000), turn(2, 1, 22000, 23500), turn(3, 2, 22600, 22900)]
    rows += [turn(i, 1, 30000 + i * 2100, 31100 + i * 2100) for i in range(4, 200)]
    dominant, candidates = voices.brief_candidates(rows, voices.evidence(rows)[0])
    assert dominant == 1 and len(candidates) <= voices.AUDIT_LIMIT
    assert not {1, 2, 3}.intersection(s["id"] for s in candidates)
    assert candidates[0]["id"] < 10 and candidates[-1]["id"] > 190
    equal = [turn(1, 1, 0, 20000), turn(2, 2, 21000, 41000), turn(3, 1, 42000, 43400)]
    assert not voices.brief_candidates(equal, voices.evidence(equal)[0])[1]


def test_repeated_interjections_are_separated_without_forcing_a_single_outlier():
    from swarm import meeting_voices as voices

    rows = [turn(1, 1, 0, 90000)]
    # One incorrectly merged voice in the long speaker's group, and two
    # smaller speakers sharing the other group, all speaking briefly.
    turns = [(1, 1), (1, 2), (2, 3), (2, 4)] * 4 + [(1, 5)]
    rows.extend(turn(i, g, 90000 + i * 3000, 90800 + i * 3000) for i, (g, k) in enumerate(turns, 2))

    def axis(n):
        return [int(i == n) for i in range(1, 6)]

    vectors = {i: axis(k) for i, (_, k) in enumerate(turns, 2)}
    separated, repeated = voices.separate_brief(rows, 1, axis(1), vectors)
    ids = {
        k: {s["speaker"] for s, (_, a) in zip(separated[1:], turns, strict=True) if a == k}
        for k in range(1, 6)
    }
    assert ids[1] == {1} and all(len(v) == 1 for v in ids.values())
    assert len(set.union(*ids.values())) == 5
    assert repeated == ids[2] | ids[3] | ids[4]
    assert [r["speaker"] for r in rows[1:]] == [g for g, _ in turns]
    profiles = {next(iter(v)): axis(k) for k, v in ids.items()}
    auto = voices.assign(separated, profiles, recurring=repeated)
    assert len(set(auto.values()) - {0}) == 4 and auto[next(iter(ids[5]))] == 0
    hint = voices.assign(separated, profiles, hint=2, recurring=repeated)
    assert len(set(hint.values()) - {0}) == 2


def test_moderate_variation_and_isolated_sounds_cannot_fragment_a_minor_voice():
    from swarm import meeting_voices as voices

    rows = [turn(1, 1, 0, 59000)]
    rows.extend(turn(i, 2, 60000 + i * 2000, 61000 + i * 2000) for i in range(2, 9))
    features = {i: [0, 1, 0] if i < 7 else [0, 0, 1] for i in range(2, 9)}
    assert voices.separate_brief(rows, 1, [1, 0, 0], features) == (rows, set())
    varied = {i: [0, 1, 0] if i < 5 else [0, 0.42, 0.91] for i in range(2, 9)}
    assert voices.separate_brief(rows, 1, [1, 0, 0], varied) == (rows, set())


def test_close_groups_require_strong_solo_evidence_or_manual_review():
    from swarm import meeting_voices as voices

    rows = [turn(i, 1, i * 5000, i * 5000 + 3000) for i in range(1, 6)]
    rows[1]["flags"] = ["重叠"]
    rows.extend([turn(6, 2, 30000, 38000), turn(7, 3, 40000, 49000)])
    anchors = {1: [1, 0, 0, 0], 2: audio.unit([0.4, 0.92, 0, 0]), 3: [0, 0, 1, 0]}
    features = {
        1: anchors[2],
        2: anchors[2],
        3: audio.unit([0.36, 0.27, 0, 0.89]),
        4: anchors[1],
        5: audio.unit([0.82, 0.57, 0, 0]),
    }
    changed, review = voices.recheck_turns(rows, anchors, features)
    assert changed[0]["speaker"] == 2
    assert {changed[i]["speaker"] for i in (1, 2)} == review
    assert len(review) == 2 and review.isdisjoint(anchors)
    assert changed[3:] == rows[3:]
    assert all(x["speaker"] == 1 for x in rows[:5])
    assert all(
        (x["text"], x["id"], x["start"], x["end"], x["flags"])
        == (y["text"], y["id"], y["start"], y["end"], y["flags"])
        for x, y in zip(rows, changed, strict=True)
    )


def test_a_short_dialogue_keeps_all_independent_balanced_voices_with_moderate_similarity():
    from swarm import meeting_voices as voices

    rows = [turn(1, 1, 0, 18000), turn(2, 2, 19000, 31000), turn(3, 3, 32000, 39000)]
    features = {1: [1, 0, 0], 2: [0, 1, 0], 3: [0.46, 0, 0.89]}
    assert voices.assign(rows, features) == {1: 1, 2: 2, 3: 3}
    assert voices.assign(rows, features, hint=2) == {1: 1, 2: 2, 3: 1}


def test_subsecond_boundaries_between_confused_voices_remain_reviewable():
    from swarm import meeting_voices as voices

    anchors = {1: [1, 0], 2: [0, 1]}
    rows = [
        turn(1, 1, 0, 2200),
        turn(2, 2, 2200, 2670),
        turn(3, 1, 3350, 5400),
        turn(4, 1, 20000, 20500),
    ]
    # A short turn alone is not sufficient evidence to move any labels.
    assert voices.recheck_turns(rows, anchors, {1: anchors[1]}) == (rows, set())
    checked, review = voices.recheck_turns(rows, anchors, {1: anchors[2]})
    assert checked[0]["speaker"] == 2
    assert checked[1]["speaker"] in review and checked[1]["id"] == 2
    assert checked[3] == rows[3]


def test_new_voice_ids_cannot_be_injected_or_reassigned_in_a_saved_annotation():
    from pydantic import ValidationError

    from swarm.meetings import Annotation, revise

    record = {"speakers": [{"id": 2}], "segments": [turn(1, 2, 0, 1600) | {"voice": 7}]}
    args = dict(revision=1, title="演示", speakers=[{"id": 8, "name": "新人"}], confirmed=True)
    edit = dict(id=1, speaker=8, text="校对之后")
    with pytest.raises(ValidationError):
        Annotation(**args, edits=[edit | {"voice": 10}])
    saved = json.loads(revise(record, Annotation(**args, edits=[edit])))
    assert saved["segments"][0]["voice"] == 7
    all_pending = [{"id": 8, "name": "未确认", "kind": "review"}]
    with pytest.raises(HTTPException) as stopped:
        revise(saved, Annotation(**(args | {"speakers": all_pending})))
    assert stopped.value.status_code == 422


def test_preview_cancels_private_worker_and_releases_gate_on_disconnect(web, speech, monkeypatch):
    import asyncio

    from swarm import api, meeting_clips, meeting_voices

    c, room = web
    path = upload(c, room)
    row = poll(c, path)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def running(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def gone(request):
        await asyncio.wait_for(started.wait(), 1)

    monkeypatch.setattr(meeting_voices, "analyze", running)
    monkeypatch.setattr(meeting_clips, "disconnected", gone)
    res = c.post(path + "/voices", json={"revision": row["revision"], "references": [1]})
    assert res.status_code == 204 and cancelled.is_set()
    assert not api.store.meetings.calibration.locked()
    assert c.get(path).json() == row


def test_manual_review_reassignment_removes_only_the_speaker_flag():
    from swarm.meetings import Annotation, revise

    first = turn(1, 5, 0, 700) | {"flags": ["短句", "核对讲话人"]}
    initial = dict(segments=[first], speakers=[{"id": 5, "kind": "review"}])
    change = Annotation(
        title="例会",
        revision=1,
        speakers=[{"id": 4, "name": "示例"}],
        confirmed=True,
        edits=[{"id": 1, "text": first["text"], "speaker": 4}],
    )
    saved = json.loads(revise(initial, change))
    assert saved["segments"][0]["flags"] == ["短句"]
    assert saved["segments"][0]["voice"] == 5
    assert first["speaker"] == 5
    assert first["flags"] == ["短句", "核对讲话人"]


def test_explicit_people_never_force_background_or_ambiguous_groups_onto_someone():
    from swarm import meeting_voices as voices

    rows = [
        turn(i, g, i * 30000, i * 30000 + ms)
        for i, (g, ms) in enumerate(
            [(9, 900), (8, 19000), (4, 16000), (5, 8500), (7, 5500), (6, 9100), (1, 4200)], 1
        )
    ]
    vectors = {
        9: [0, 0, 1],
        8: [1, 0, 0],
        4: [0, 1, 0],
        5: [0.81, 0.08, 0],
        7: [0, 0.72, 0],
        6: [0.66, 0.67, 0],
    }
    expected = {9: 0, 8: 8, 4: 4, 5: 8, 7: 4, 6: 0, 1: 0}
    assert voices.assign(rows, vectors, hint=2) == expected
    assert voices.assign(rows, vectors, references=[4, 8]) == expected
    assert voices.assign(rows, vectors, references=[8])[4] == 0
    with pytest.raises(audio.RecordingError):
        voices.assign(rows, vectors, references=[1, 4])


def test_unconfirmed_segments_are_preserved_with_separate_original_groups():
    from swarm import meeting_voices as voices

    original = [
        turn(1, 8, 0, 5000),
        turn(2, 4, 6000, 8500),
        turn(3, 7, 9000, 11000),
        turn(4, 6, 13000, 16700),
    ]
    speakers, rows = voices.regroup(original, {8: 8, 4: 8, 7: 0, 6: 0})
    assert len(speakers) == 2
    assert speakers[-1]["kind"] == "review"
    assert [r["speaker"] for r in rows] == [1, 1, 2, 2]
    assert [r["voice"] for r in rows] == [8, 4, 7, 6]
    assert [r["speaker"] for r in original] == [8, 4, 7, 6]
    assert [(r["start"], r["end"], r["id"], r["text"]) for r in rows] == [
        (0, 5000, 1, "已校对"),
        (6000, 8500, 2, "已校对"),
        (9000, 11000, 3, "已校对"),
        (13000, 16700, 4, "已校对"),
    ]
    assert "核对讲话人" in rows[-1]["flags"]
    assert all("vector" not in r for r in rows)


@pytest.mark.parametrize("kind", ["background", "review"])
def test_background_and_pending_are_excluded_from_minutes_even_on_stale_selection(kind):
    from types import SimpleNamespace

    recording = dict(
        status="ready",
        confirmed=True,
        revision=4,
        speakers=[{"id": 1}, {"id": 2, "kind": kind}],
        segments=[turn(1, 1, 0, 800), turn(2, 2, 900, 1300)],
    )
    data = SimpleNamespace(revision=4, speakers=[1, 2], writers=[3], mode="minutes")
    with pytest.raises(HTTPException) as failure:
        notes.select(recording, data, [{"id": 3}])
    assert failure.value.status_code == 422
    data.speakers = [1]
    speakers, _, rows = notes.select(recording, data, [{"id": 3}])
    assert speakers == [{"id": 1}]
    assert [r["id"] for r in rows] == [1]


def test_correction_preview_is_read_only_scoped_and_revision_checked(web, speech, monkeypatch):
    from swarm import meeting_voices as voices

    async def no_samples(folder, solo):
        return {}

    c, room = web
    path = upload(c, room)
    row = poll(c, path)
    monkeypatch.setattr(voices, "profiles", no_samples)
    params = {"revision": row["revision"], "references": [1, 2]}
    route = path + "/voices"
    # Fixture is entirely silent. No invented matches.
    assert c.post(route, json=params).status_code == 422
    for bad in ([], [2, 2], [99], [True], [0], ["1"]):
        assert c.post(route, json=params | {"references": bad}).status_code == 422
    assert c.post(route, json=params | {"revision": row["revision"] + 1}).status_code == 409
    assert c.get(path).json() == row
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    assert c.post(route, json=params).status_code in (403, 404)


def test_import_and_preview_keep_unassigned_audio_out_of_notes(web, speech, monkeypatch):
    from swarm import meeting_voices as voices

    async def features(folder, solo):
        return {1: [1, 0, 0], 2: [0, 1, 0], 3: [0, 0, 1]}

    monkeypatch.setattr(voices, "profiles", features)
    c, room = web
    item = (
        c.post(
            room + "/meetings",
            params={"filename": "片段.m4a", "speakers": 2},
            content=b"\0\0\0\x18ftypM4A data",
        )
        .raise_for_status()
        .json()
    )
    path = room + "/meetings/" + item["id"]
    row = poll(c, path)
    assert row["status"] == "ready" and row["hint"] == 2
    assert [s.get("kind", "person") for s in row["speakers"]] == ["person", "person", "review"]
    assert [s["voice"] for s in row["segments"]] == [1, 2, 3]
    assert "核对讲话人" in row["segments"][2]["flags"]
    data = {"revision": row["revision"], "references": [2, 1]}
    suggestion = c.post(path + "/voices", json=data).raise_for_status().json()
    assert suggestion == {"revision": row["revision"], "mapping": {"1": 1, "2": 2, "3": 0}}
    assert c.get(path).json() == row
    targets = [*row["speakers"]]
    targets[2] = dict(targets[2], kind="background", name="忽略")
    saved = (
        c.put(
            path + "/transcript",
            json={
                "title": row["title"],
                "revision": row["revision"],
                "confirmed": True,
                "edits": [],
                "speakers": targets,
            },
        )
        .raise_for_status()
        .json()
    )
    assert saved["speakers"][2]["kind"] == "background"
    assert saved["segments"][2]["voice"] == 3
    assert "vector" not in json.dumps(saved)
    assert c.post(path + "/voices", json=data).status_code == 409


@pytest.mark.skipif(not os.environ.get("SWARM_SPEECH_TESTS"), reason="native offline embeddings")
async def test_profile_worker_identifies_held_out_clean_speech_without_transcribing(tmp_path):
    from swarm import meeting_voices as voices
    from tests.meeting_live import SAMPLE

    path = tmp_path / "audio.wav"
    shutil.copyfile(SAMPLE, path)
    with wave.open(str(path)) as file:
        assert file.getframerate() == 16000
    rows = [
        turn(1, 1, 700, 6700),
        turn(2, 2, 7100, 10560),
        turn(3, 3, 22190, 24750),
        turn(4, 4, 33690, 37800),
        turn(5, 5, 52590, 54560),
    ]
    result = await voices.analyze(tmp_path, rows, references=[1, 2])
    assert result[1] == 1 and result[2] == 2 and result[3] == 1 and result[5] == 1
    assert result[4] == 0
    assert path.read_bytes() == SAMPLE.read_bytes()
    assert list(tmp_path.iterdir()) == [path]
