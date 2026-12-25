"""The optional integration case uses the published sherpa-onnx speech sample."""

import asyncio
import io
import json
import os
import shutil
import struct
import subprocess
import wave
from itertools import permutations
from pathlib import Path
from random import Random

import pytest

from swarm import meeting_audio as audio

SAMPLE = Path(".runtime/meeting-qa/packages/0-four-speakers-zh.wav")


def test_normalized_wav_duration_boundaries(tmp_path):
    # Only the RIFF header is read for this preflight check.
    wav = tmp_path / "header.wav"
    with wave.open(str(wav), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
    header = bytearray(wav.read_bytes())
    frames = 6 * 3600 * 16000
    for count in (frames, frames + 1, 7999, 8000):
        struct.pack_into("<I", header, 4, 36 + 2 * count)
        struct.pack_into("<I", header, 40, 2 * count)
        wav.write_bytes(header)
        if count in (frames, 8000):
            assert audio.duration(wav) == count // 16
        else:
            with pytest.raises(audio.RecordingError):
                audio.duration(wav)


def test_cross_block_matching_is_one_to_one_and_respects_known_count():
    anchors = []
    assert audio.match(anchors, {5: [1, 0, 0], 0: [0, 1, 0]}, 0) == {5: 1, 0: 2}
    next_block = {4: [0, 0.98, 0.02], 5: [1, 0, 0], 6: [0, 0, 1]}
    assert audio.match(anchors, next_block, 0) == {4: 2, 5: 1, 6: 3}
    assert len(anchors) == 3
    assert audio.match(anchors, {1: [-1, -1, -1]}, 3)[1] in {1, 2, 3}
    assert len(anchors) == 3
    # Two local speakers must not both take the same strong previous match.
    ids = audio.match(anchors, {2: [1, 0, 0], 5: [0.9, 0.1, 0]}, 0)
    assert ids[2] != ids[5]


def test_cross_block_pairing_resolves_competing_matches_and_preserves_anchor():
    # In block six of a long AAC recording, a mixed cluster was a viable
    # match for either of two people. The other cluster fit only the latter.
    clusters = {81: [0.61, 0.79, 0.06], 82: [0.05, 0.74, 0.67]}
    for order in (clusters, dict(reversed(list(clusters.items())))):
        for hint in (0, 2):
            anchors = [[1, 0, 0], [0, 1, 0]]
            review = set()
            found = audio.match(anchors, order, hint, uncertain=review)
            assert found == {81: 1, 82: 2}
            assert len(anchors) == 2 and anchors[0] == [1, 0, 0]
            assert 81 in review


def test_global_assignment_can_recognize_a_new_voice_instead_of_a_forced_pair():
    anchors = [[1, 0, 0], [0, 1, 0]]
    found = audio.match(anchors, {0: [0.99, 0.1, 0], 1: [-0.02, 0.11, 0.99]}, 0)
    assert found == {0: 1, 1: 3}


def test_matching_maximizes_combined_similarity_above_threshold():
    # Compare to exhaustive matching on small cases in both rectangular shapes.
    rnd = Random(102)
    for old, new in [(1, 3), (3, 1), (4, 4), (3, 5), (4, 2)]:
        for _ in range(8):
            data = {k: audio.unit([rnd.random() for _ in range(old + 1)]) for k in range(new)}
            refs = [[int(i == j) for i in range(old + 1)] for j in range(old)]
            ids = audio.match(refs, data, 0)
            assert len(set(ids.values())) == new
            got = sum(data[k][target - 1] - 0.47 for k, target in ids.items() if target <= old)
            best = max(
                sum(max(data[k][j] - 0.47, 0) for k, j in enumerate(order[:new]) if j < old)
                for order in permutations(range(max(old, new)))
            )
            assert got == pytest.approx(best)


def test_overflow_matches_newly_discovered_speakers_in_any_order():
    for order in [(31, 32, 33), (32, 33, 31), (33, 31, 32)]:
        vectors = {31: [1, 0], 32: [0, 1], 33: [0, 1]}
        ids = audio.match([], {k: vectors[k] for k in order}, 2)
        assert ids[32] == ids[33] and ids[31] != ids[32]


async def test_ambiguous_clusters_are_marked_for_review(tmp_path, monkeypatch):
    with wave.open(str(tmp_path / "audio.wav"), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(16000 * 2 * 60))

    async def block(pcm, hint, progress):
        return [
            {"speaker": i, "start": i * 2300, "end": i * 2300 + 2100, "text": "任务"}
            for i in range(4)
        ], {0: [1, 0], 1: [0, 1], 2: [0, 1]}

    async def progress(*_):
        pass

    monkeypatch.setattr(audio, "recognize", block)
    rows = await audio.transcribe(tmp_path, 2, progress, block_seconds=30)
    assert len({s["speaker"] for s in rows}) == 2
    assert rows[1]["speaker"] == rows[2]["speaker"] != rows[0]["speaker"]
    assert "核对讲话人" in rows[3]["flags"]
    assert any("核对讲话人" in s["flags"] for s in rows[1:3])


async def test_interjections_are_sorted_and_mark_every_overlapping_speaker(tmp_path, monkeypatch):
    with wave.open(str(tmp_path / "audio.wav"), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(16000 * 2 * 60))

    async def block(*args):
        intervals = [
            (0, 20000, 4),
            (20000, 40000, 4),
            (40000, 60000, 4),
            (3000, 4700, 9),
            (3300, 4100, 8),
            (8100, 9800, 9),
        ]
        return [dict(start=a, end=b, speaker=s, text="发言") for a, b, s in intervals], {}

    async def progress(*args):
        pass

    monkeypatch.setattr(audio, "recognize", block)
    rows = await audio.transcribe(tmp_path, 0, progress)
    assert [r["start"] for r in rows] == [0, 3000, 3300, 8100, 20000, 40000]
    assert [r["id"] for r in rows if "重叠" in r["flags"]] == [1, 2, 3, 4]


async def test_rejects_disguised_file_without_leaking_path(tmp_path):
    p = tmp_path / "source.m4a"
    p.write_bytes(b"not a recording")
    with pytest.raises(audio.RecordingError, match="格式|录音|音频") as exc:
        await audio.normalize(p, tmp_path / "audio.wav")
    assert str(tmp_path) not in str(exc.value)


def test_clip_is_bounded_and_does_not_expose_other_parts(tmp_path):
    with wave.open(str(tmp_path / "audio.wav"), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(16000 * 2 * 3))
    with wave.open(io.BytesIO(audio.clip(tmp_path, 200, 1200)), "rb") as snippet:
        assert snippet.getnframes() == 16000
        assert snippet.getframerate() == 16000
    for a, b in [(-1, 2), (3, 3), (0, 70000), (3100, 3200)]:
        with pytest.raises(audio.RecordingError):
            audio.clip(tmp_path, a, b)


async def test_checkpoint_restores_completed_chunks_and_drops_voice_vectors(tmp_path, monkeypatch):
    with wave.open(str(tmp_path / "audio.wav"), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(16000 * 2 * 60))
    calls = []

    async def block(pcm, hint, progress):
        calls.append(len(pcm))
        if len(calls) == 2:
            raise audio.RecordingError("interrupted")
        return (
            [{"speaker": 7, "start": 100, "end": 2000, "text": "讨论"}],
            {7: [0.2, 0.6]},
        )

    async def progress(*_):
        pass

    monkeypatch.setattr(audio, "recognize", block)
    with pytest.raises(audio.RecordingError, match="interrupted"):
        await audio.transcribe(tmp_path, 0, progress, block_seconds=30)
    result = await audio.transcribe(tmp_path, 0, progress, block_seconds=30)
    assert len(calls) == 3
    assert [r["speaker"] for r in result] == [1, 1]
    assert result[1]["start"] > 20000
    assert [r["id"] for r in result] == [1, 2]
    # The final save can still fail. Keep the rows, but no voice embeddings.
    saved = json.loads((tmp_path / "checkpoint.json").read_text())
    assert saved["rows"] == result and saved["anchors"] == []
    assert await audio.transcribe(tmp_path, 0, progress, block_seconds=30) == result
    assert len(calls) == 3


@pytest.mark.parametrize(
    ("saved_hint", "requested", "reuse"), [(2, 2, True), (2, 3, False), (0, 3, True)]
)
async def test_resume_legacy_hint_without_forcing_future_imports(
    tmp_path, monkeypatch, saved_hint, requested, reuse
):
    with wave.open(str(tmp_path / "audio.wav"), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(16000 * 2 * 60))
    before = dict(id=1, speaker=1, start=0, end=2000, text="已完成", flags=[])
    audio.checkpoint(
        tmp_path / "checkpoint.json",
        dict(hint=saved_hint, offset=16000 * 30, rows=[before], anchors=[[1, 0]]),
    )
    calls = []

    async def block(pcm, hint, notify):
        calls.append(len(pcm))
        return [dict(start=0, end=2000, speaker=1, text="继续")], {1: [1, 0]}

    async def progress(*_):
        pass

    monkeypatch.setattr(audio, "recognize", block)
    rows = await audio.transcribe(tmp_path, 0, progress, block_seconds=30, legacy_hint=requested)
    assert len(calls) == (1 if reuse else 2)
    assert (rows[0] == before) == reuse
    assert len(rows) == 2 and rows[-1]["text"] == "继续"


@pytest.mark.skipif(not os.environ.get("SWARM_SPEECH_TESTS"), reason="native offline models")
@pytest.mark.parametrize("hint", [0, 1])
async def test_short_single_person_recording(tmp_path, hint):
    with wave.open(str(SAMPLE), "rb") as source:
        with wave.open(str(tmp_path / "audio.wav"), "wb") as out:
            out.setparams(source.getparams())
            out.writeframes(source.readframes(16000 * 7))

    async def progress(*args):
        pass

    rows = await audio.transcribe(tmp_path, hint, progress)
    assert {s["speaker"] for s in rows} == {1}
    assert "测试" in "".join(s["text"] for s in rows)


@pytest.mark.skipif(not os.environ.get("SWARM_SPEECH_TESTS"), reason="native offline models")
@pytest.mark.parametrize(
    ("ext", "codec", "rate", "channels"),
    [
        ("wav", None, 16000, 1),
        ("m4a", "aac", 48000, 2),
        ("m4a", "aac", 44100, 1),
        ("m4a", "alac", 44100, 1),
        ("m4a", "apple-aac", 44100, 1),
        ("m4a", "apple-alac", 48000, 1),
        ("mp3", "libmp3lame", 48000, 2),
    ],
)
async def test_real_chinese_four_speakers(tmp_path, ext, codec, rate, channels):
    p = tmp_path / f"source.{ext}"
    if not codec:
        shutil.copyfile(SAMPLE, p)
    elif codec.startswith("apple-"):
        # Exercise Core Audio's own M4A muxer, packet table and priming data.
        encoding = codec.removeprefix("apple-")
        bitrate = ["-b", "64000"] if encoding == "aac" else []
        await asyncio.to_thread(
            subprocess.run,
            [
                "/usr/bin/afconvert",
                "-f",
                "m4af",
                "-d",
                f"{encoding}@{rate}",
                "-c",
                str(channels),
                *bitrate,
                SAMPLE,
                p,
            ],
            check=True,
        )
    else:
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-i",
                SAMPLE,
                "-c:a",
                codec,
                "-ar",
                str(rate),
                "-ac",
                str(channels),
                p,
            ],
            check=True,
        )
    duration = await audio.normalize(p, tmp_path / "audio.wav")
    assert 56000 < duration < 58000
    updates = []

    async def progress(stage, percent):
        updates.append((stage, percent))

    rows = await audio.transcribe(tmp_path, 0, progress)
    assert len({s["speaker"] for s in rows}) == 4
    assert len(rows) >= 6
    assert "测试" in "".join(s["text"] for s in rows)
    assert all(0 <= s["start"] < s["end"] <= duration for s in rows)
    assert rows[0]["speaker"] == rows[-1]["speaker"]
    assert len(updates) >= 2
    assert all(a[1] <= b[1] for a, b in zip(updates, updates[1:], strict=False))
    assert all("vector" not in s for s in rows)
