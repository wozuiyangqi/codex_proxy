"""Reproducible local checks on pinned, public speech only. No private data or network.

Run python -m tests.meeting_accuracy [--bundle [path/to/GPTBot.app]] [--stress] with WAVs in
.runtime/meeting-qa/precision/fixtures. No fixture audio is included in GPTBot.
"""

import argparse
import asyncio
import hashlib
import io
import sys
import tempfile
import wave
from array import array
from pathlib import Path

SAMPLES = Path(__file__).resolve().parents[1] / ".runtime/meeting-qa/precision/fixtures"
# k2-fsa/sherpa-onnx releases speaker-segmentation-models (four conversations)
# and speaker-recongition-models (individual speaker clips).
DIGESTS = {
    "0-four-speakers-zh.wav": "bedf036caed208386c67b4ef4b11f83d74dd0d420b102163a1c33cd09cde7010",
    "1-two-speakers-en.wav": "f1c877dc01595e28be7147bf2fe38e5268147a868bf3fdb5c37b97f5940e21f3",
    "2-two-speakers-en.wav": "ee9c33d34e8f0fda4b78277f609944a1565aa16e6e2146f4cb8f0efb0d70030b",
    "3-two-speakers-en.wav": "dd3cf2344f8410ee9a2e271e96d1c3f9b530f113ae5b47defecbc0d741a468e9",
    "fangjun-sr-1.wav": "33c24061180224d2350143ee19e3af031446995c676bd25996325d34bb20a4d5",
    "fangjun-sr-2.wav": "c9209ff0cc83cb3c30b3efb376cec6df93f33ceb0f3c1a8eb28fced7a8d08409",
    "fangjun-sr-3.wav": "5a5f2fc98cb95cde4e457c31349dcbd5cf7ec2567528aac11487aa3884795bd8",
    "fangjun-test-sr-1.wav": "9175e523081bf6a630ce72a55b05f92148eaafaf58cbbbe743686cd81c50848e",
    "fangjun-test-sr-2.wav": "c55912144a28817a67d5eac806e5952ffcd29b82db3925f46d33df4c5f038907",
    "leijun-sr-1.wav": "160a3d9bf5dd5038da8191b4430e1f3f751461613ae9489401b6b35a61b488ad",
    "leijun-sr-2.wav": "37a759c036f2520d143708dfe46d45901b38a0a6e621b52d6f1aef2c000d7fe0",
    "leijun-test-sr-1.wav": "36cda04ee4d10e38095de73b77c99e8e7c54347232967a9cde4cf54f7d496bab",
    "leijun-test-sr-2.wav": "84b85e7413b5348303a95bd78813e4d669b4dc70fa5a99990b9860ca6fda91e8",
    "leijun-test-sr-3.wav": "ef026f55e457780fc066b0f5d22d944e102690b2d77c7c0536e8d84f55a034a8",
}


def read(name):
    payload = (SAMPLES / name).read_bytes()
    if hashlib.sha256(payload).hexdigest() != DIGESTS[name]:
        raise ValueError("Unexpected fixture: " + name)
    with wave.open(io.BytesIO(payload)) as wav:
        assert wav.getparams()[:3] == (1, 2, 16000)
        return wav.readframes(wav.getnframes())


def prepare(folder, clips):
    intervals = []
    with wave.open(str(folder / "audio.wav"), "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", ""))
        for speaker, name in clips:
            if intervals:
                output.writeframes(bytes(32 * 800))
            start = output.getnframes() // 16
            output.writeframes(read(name))
            intervals.append((speaker, start, output.getnframes() // 16))
    return intervals


async def check(audio, voices, name, clips, expected):
    async def progress(*_):
        pass

    with tempfile.TemporaryDirectory(prefix="gptbot-voice-qa-") as dirname:
        folder = Path(dirname)
        intervals = prepare(folder, clips)
        rows = await audio.transcribe(folder, 0, progress)
        people, turns = await voices.refine(folder, rows)
        result = {p["id"] for p in people if not p.get("kind")}
        pending = sum(t["speaker"] not in result for t in turns)
        print(
            name,
            "raw",
            len({r["speaker"] for r in rows}),
            "people",
            len(result),
            "review",
            pending,
            "of",
            len(turns),
            flush=True,
        )
        assert len(result) == expected and not pending
        assert len(rows) == len(turns) and all(
            (t["start"], t["end"], t["text"], t["id"]) == (r["start"], r["end"], r["text"], r["id"])
            for r, t in zip(rows, turns, strict=True)
        )
        if len(clips) == 1:
            return
        # Independent labels from the input files. Check speaker consistency
        # of every recognized turn by its midpoint, not merely the number.
        assigned = {}
        seen = set()
        for speaker, start, end in intervals:
            hits = [t for t in turns if start * 2 <= t["start"] + t["end"] < end * 2]
            seen.update(t["id"] for t in hits)
            ids = {t["speaker"] for t in hits}
            assert len(ids) == 1, (speaker, start, ids)
            assert assigned.setdefault(speaker, ids) == ids
        assert len(seen) == len(turns) and len(assigned) == expected
        assert len(set.union(*assigned.values())) == expected
        print("  aligned", len(intervals), "clips and", len(seen), "recognized turns", flush=True)
        if expected < 2:
            return
        # All clips intentionally get separate acoustic IDs. The first clip
        # of each participant is a reference, the others are held out.
        spans = [dict(id=i, speaker=i, start=a, end=b) for i, (_, a, b) in enumerate(intervals, 1)]
        anchors = await voices.analyze(folder, spans, references=[1, 2])
        assert all(anchors[i] == label for i, (label, _, _) in enumerate(intervals, 1))
        print("  correct non-reference matches", len(intervals) - 2, flush=True)


def challenges(alternate):
    """Controlled edits of the pinned public speech. No generated audio."""
    sample = read("0-four-speakers-zh.wav")
    cuts = [
        [(690, 6700), (22170, 24790), (52650, 54510)],
        [(7140, 10620), (11560, 13180)],
        [(13950, 16885), (48110, 50390)],
        [(27700, 29405), (30100, 31420), (33800, 37800)],
    ]

    def cut(person, index=0, ms=10000):
        choices = cuts[person - 1]
        a, b = choices[index % len(choices)]
        return sample[32 * a : 32 * min(a + ms, b)]

    for repeat in (True, False):
        clips = []
        for i in range(12):
            clips.append((1, cut(1)))
            if repeat or i % 4 == 0:
                person = 2 + (i % 3 if repeat else i // 4)
                clips.append((person, cut(person, 2 if person == 4 else 0, 1200)))
        yield "repeated interjections" if repeat else "isolated interjections", clips
    yield "quick changes", [(p, cut(p, i)) for i in range(5) for p in range(1, 5)]
    for volume in (0.12, 0.30):
        clips = []
        for i, (speaker, name) in enumerate(alternate * 2):
            foreground = array("h", read(name))
            # A third conversation acts as an interfering source.
            overlay = array("h", (sample * 2)[(i * 73420) % len(sample) :])
            for j, x in enumerate(overlay[: len(foreground)]):
                foreground[j] = min(32767, max(-32768, foreground[j] + int(volume * x)))
            clips.append((speaker, foreground.tobytes()))
        yield "interfering speech " + str(volume), clips


async def stress_test(audio, voices, name, clips):
    async def progress(*_):
        pass

    with tempfile.TemporaryDirectory(prefix="gptbot-stress-") as directory:
        folder = Path(directory)
        intervals = []
        with wave.open(str(folder / "audio.wav"), "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", ""))
            for label, pcm in clips:
                start = f.getnframes() // 16
                f.writeframes(pcm)
                intervals.append((label, start, f.getnframes() // 16))
                f.writeframes(bytes(820 * 32))
        rows = await audio.transcribe(folder, 0, progress)
        groups, turns = await voices.refine(folder, rows)
        assert len(rows) == len(turns)
        people = {s["id"] for s in groups if not s.get("kind")}
        pending = [r for r in turns if r["speaker"] not in people]
        assert all("核对讲话人" in r["flags"] for r in pending)
        known = {}
        covered = skipped = 0
        for label, a, b in intervals:
            # Compare by overlap, even if the decoder split a single source clip.
            hits = [t for t in turns if min(t["end"], b) - max(t["start"], a) > 150]
            classified = {t["speaker"] for t in hits if t["speaker"] in people}
            if not classified:
                # Abstention is allowed on difficult inputs, never a missing
                # clip, a second participant or an unflagged dropped turn.
                assert hits and all("核对讲话人" in t["flags"] for t in hits), (name, label, a)
                skipped += 1
                continue
            assert len(classified) == 1 and known.setdefault(label, classified) == classified, (
                name,
                label,
                a,
                classified,
            )
            covered += 1
        print(
            name,
            "initial",
            len({s["speaker"] for s in rows}),
            "people",
            len(people),
            "aligned",
            covered,
            "of",
            len(intervals),
            "review",
            len(pending),
            "of",
            len(turns),
            flush=True,
        )
        assert set.union(*known.values()) == people and len(known) == len(people)
        if name == "isolated interjections":
            assert set(known) == {1} and skipped == 3 and len(pending) == 3
        else:
            assert len(people) == len({p for p, _, _ in intervals})
            hard = name in {"quick changes", "interfering speech 0.3"}
            assert skipped <= int(hard)
            if not hard:
                assert not pending


async def run(bundle, stress):
    if bundle:
        # Importing the bundled implementation must not create a __pycache__
        # inside the signed app, even if the outer Python uses its defaults.
        sys.dont_write_bytecode = True
        service = await asyncio.to_thread(
            (bundle / "Contents/Resources/Service").resolve, strict=True
        )
        sys.path.insert(0, str(service))
    from swarm import meeting_audio as audio
    from swarm import meeting_voices as voices

    if bundle:
        assert (await asyncio.to_thread(Path(voices.__file__).resolve)).is_relative_to(service)
        assert audio.SPEECH == service / "speech"
    assert audio.available()
    for name in DIGESTS:
        if "-speakers-" in name:
            await check(audio, voices, name, [(0, name)], 4 if "four" in name else 2)
    groups = [
        [(i, name) for name in DIGESTS if name.startswith(stem)]
        for i, stem in enumerate(("fangjun-", "leijun-"), 1)
    ]
    alternate = [clip for pair in zip(*groups, strict=True) for clip in pair]
    if stress:
        for name, clips in challenges(alternate):
            await stress_test(audio, voices, name, clips)
    for i, clips in enumerate(groups, 1):
        await check(audio, voices, "single " + str(i), clips, 1)
    await check(audio, voices, "alternating", alternate, 2)
    print("PASS public short voice checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--bundle",
        nargs="?",
        type=Path,
        const=Path("dist/GPTBot.app"),
        help="Run the packaged Python logic and native models from a specific GPTBot.app",
    )
    parser.add_argument(
        "--stress", action="store_true", help="Add sparse, rapid and interfering speech"
    )
    args = parser.parse_args()
    asyncio.run(run(args.bundle, args.stress))
