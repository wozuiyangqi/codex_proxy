"""Recording-local speaker refinement. Only integer group IDs survive this pass."""

import asyncio
import json
import math
import os
import struct
import wave
from collections import Counter, defaultdict
from itertools import batched

from . import meeting_audio as audio
from .meeting_clips import FRAMES_PER_MS, open_audio

# Similarity is a cosine, not a confidence percentage. Don't adapt a reference
# with its own guesses: one bad join must not drag a third speaker into a group.
BATCH = 24
AUDIT_LIMIT = 4 * BATCH
MAX_SAMPLE = 12_000
MIN_SAMPLE = 800
REVIEW = 0


def source(row):
    return row.get("voice", row["speaker"])


def evidence(rows):
    """Sweep half-open spans. A second active turn disqualifies that sample."""
    events = defaultdict(list)
    solo = {}
    for row in rows:
        group = source(row)
        solo.setdefault(group, [])
        events[row["start"]].append((group, 1))
        events[row["end"]].append((group, -1))
    if len(solo) > audio.MAX_SPEAKERS:
        raise audio.RecordingError("原始声音分组过多，请分段处理")
    active, overlap = Counter(), Counter()
    previous, total = 0, 0
    since = {}
    for t in sorted(events):
        if total == 1 and t > previous:
            group = next(iter(active))
            solo[group].append((previous, t))
        for group, delta in events[t]:
            if delta < 0 and active[group] == 1:
                del active[group]
                for other in active:
                    overlap[tuple(sorted((group, other)))] += t - max(since[group], since[other])
            else:
                if group not in active:
                    since[group] = t
                active[group] += delta
            total += delta
        previous = t
    return solo, overlap


def sample_sets(solo):
    """Prefer long, clean excerpts. Spread long meetings over multiple views."""
    sets = []
    for group, spans in solo.items():
        parts = sorted(((a, b) for a, b in spans if b - a >= 300), key=lambda s: s[0] - s[1])
        duration = sum(b - a for a, b in parts)
        if duration < MIN_SAMPLE:
            continue
        views = min(3, len(parts), max(1, duration // 6500))
        for n in range(views):
            picked = []
            remaining = MAX_SAMPLE
            for a, b in parts[n::views]:
                end = min(b, a + remaining)
                picked.append((a, end))
                remaining -= end - a
                if remaining <= 0:
                    break
            if MAX_SAMPLE - remaining >= MIN_SAMPLE:
                sets.append((group, picked))
    return sets


def samples(folder, batch):
    """Read a bounded batch from an authorized regular WAV, never a client path."""
    clips = []
    try:
        with open_audio(folder) as stream, wave.open(stream, "rb") as wav:
            if wav.getparams()[:3] != (1, 2, audio.RATE) or (
                stream.tell() + 2 * wav.getnframes() > os.fstat(stream.fileno()).st_size
            ):
                raise audio.RecordingError("回放文件不完整，请重新导入录音")
            for group, spans in batch:
                pcm = bytearray()
                for begin, end in spans:
                    size = (end - begin) * FRAMES_PER_MS
                    if begin < 0 or size <= 0 or end * FRAMES_PER_MS > wav.getnframes():
                        raise audio.RecordingError("发言时间超出录音，请重新导入")
                    wav.setpos(begin * FRAMES_PER_MS)
                    data = wav.readframes(size)
                    if len(data) != size * 2:
                        raise audio.RecordingError("无法读取回放，请重新导入")
                    pcm.extend(data)
                if any(pcm):
                    clips.append((group, pcm))
    except (OSError, wave.Error, EOFError) as exc:
        raise audio.RecordingError("无法读取本机回放，请重新导入录音") from exc
    return clips


async def extract(clips):
    if not audio.available():
        raise audio.RecordingError("未找到本机语音引擎，请使用完整 GPTBot.app")
    body = bytearray(struct.pack("<i", len(clips)))
    for _, pcm in clips:
        body.extend(struct.pack("<i", len(pcm) // 2))
        body.extend(pcm)
    proc = await asyncio.create_subprocess_exec(
        audio.SPEECH / "meeting-audio",
        "--profiles",
        cwd=audio.SPEECH,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LANG": "zh_CN.UTF-8"},
    )
    try:
        async with asyncio.timeout(240):
            output, _ = await proc.communicate(body)
        if proc.returncode:
            raise audio.RecordingError("此版本无法校准声音，请更新本机语音引擎")
        result = []
        for line in output.splitlines():
            item = json.loads(line)
            index, vec = item["speaker"], item["vector"]
            if not 0 <= index < len(clips) or not 1 <= len(vec) <= 2048:
                raise ValueError
            if all(map(math.isfinite, vec)) and any(vec):
                result.append((clips[index][0], audio.unit(vec)))
        return result
    except (TimeoutError, TypeError, KeyError, ValueError) as exc:
        raise audio.RecordingError("声音校准未完成，请重试") from exc
    finally:
        await audio.stop(proc)


async def profiles(folder, solo):
    """Embedding vectors stay in this process and its private offline worker."""
    by_group = defaultdict(list)
    for batch in batched(sample_sets(solo), BATCH, strict=False):
        clips = await asyncio.to_thread(samples, folder, batch)
        if clips:
            for group, vec in await extract(clips):
                by_group[group].append(vec)
    return {
        group: audio.unit([sum(axis) for axis in zip(*vecs, strict=True)])
        for group, vecs in by_group.items()
    }


def brief_candidates(rows, solo):
    """A long monologue can hide brief replies within the dominant label."""
    lengths = {g: sum(b - a for a, b in spans) for g, spans in solo.items()}
    if not lengths:
        return None, []
    host = max(lengths, key=lengths.get)
    long_ms = sum(b - a for a, b in solo[host] if b - a > 3000)
    if lengths[host] < 0.70 * sum(lengths.values()) or long_ms < 15_000:
        return None, []
    clean = {g: set(spans) for g, spans in solo.items()}
    eligible = [
        r
        for r in rows
        if 500 <= r["end"] - r["start"] <= 3000 and (r["start"], r["end"]) in clean[source(r)]
    ]
    if len(eligible) > AUDIT_LIMIT:
        # Keep the extra work bounded even for a six-hour lecture.
        step = (len(eligible) - 1) / (AUDIT_LIMIT - 1)
        eligible = [eligible[round(i * step)] for i in range(AUDIT_LIMIT)]
    return host, eligible


def brief_clusters(rows, features):
    """Require agreement with every member, preventing transitive joins."""
    clusters = []
    for row in sorted(rows, key=lambda r: (r["start"] - r["end"], r["id"])):
        vec = features[row["id"]]
        score, index = max(
            (
                (min(audio.similarity(vec, features[r["id"]]) for r in block), i)
                for i, block in enumerate(clusters)
            ),
            default=(-1.0, 0),
        )
        if score >= 0.58:
            clusters[index].append(row)
        else:
            clusters.append([row])
    return sorted(clusters, key=len, reverse=True)


def separate_brief(rows, host, reference, features):
    """Separate repeated voices in a talk; never learn from an isolated sound."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[source(row)].append(row)
    free = iter(i for i in range(1, audio.MAX_SPEAKERS + 1) if i not in grouped)
    revised, recurring = {}, set()
    for group, turns in grouped.items():
        if group == host:
            turns = [
                r
                for r in turns
                if r["id"] in features and audio.similarity(reference, features[r["id"]]) < 0.18
            ]
        elif len(turns) < 3 or any(r["id"] not in features for r in turns):
            # Never divide a secondary label on the basis of partial evidence.
            continue
        blocks = brief_clusters(turns, features)
        if group != host and (
            any(len(block) < 3 for block in blocks)
            or any(
                audio.similarity(features[x["id"]], features[y["id"]]) >= 0.30
                for i, block in enumerate(blocks)
                for other in blocks[i + 1 :]
                for x in block
                for y in other
            )
        ):
            continue
        for i, block in enumerate(blocks):
            target = group if group != host and not i else next(free, None)
            if target is None:
                break
            if len(block) >= 3 and sum(r["end"] - r["start"] for r in block) >= 2400:
                recurring.add(target)
            revised.update((r["id"], target) for r in block)
    return [dict(r, speaker=revised[r["id"]]) if r["id"] in revised else r for r in rows], recurring


async def audit_brief(folder, rows, solo):
    host, brief = brief_candidates(rows, solo)
    if not brief or len(solo) >= audio.MAX_SPEAKERS:
        return rows, set()
    reference = await profiles(folder, {host: [(a, b) for a, b in solo[host] if b - a > 3000]})
    if host not in reference:
        return rows, set()
    features = await turn_profiles(folder, brief)
    return await asyncio.to_thread(separate_brief, rows, host, reference[host], features)


async def turn_profiles(folder, turns):
    features = {}
    for batch in batched(turns, BATCH, strict=False):
        spans = [(r["id"], [(r["start"], r["end"])]) for r in batch]
        clips = await asyncio.to_thread(samples, folder, spans)
        if clips:
            features.update(await extract(clips))
    return features


def recheck_turns(rows, anchors, features):
    """Compare a disputed turn to fixed group references. Never reassign overlap."""
    used = {source(r) for r in rows}
    free = iter(i for i in range(1, audio.MAX_SPEAKERS + 1) if i not in used)
    edited, review = {}, set()
    for row in rows:
        vec = features.get(row["id"])
        if not vec:
            continue
        ranked = sorted(
            ((audio.similarity(vec, ref), g) for g, ref in anchors.items()), reverse=True
        )
        (score, best), (second, _) = ranked[:2]
        if best != source(row) and score >= 0.54 and score - second >= 0.13:
            if "重叠" not in row["flags"]:
                edited[row["id"]] = best
                continue
        elif not (row["end"] - row["start"] >= 2000 and score < 0.45 and score - second < 0.08):
            continue
        # Keep disputed speech separately selectable when reviewing samples.
        new = next(free, None)
        if new is not None:
            review.add(new)
            edited[row["id"]] = new
    if not edited:
        return rows, review
    # When a mix-up was found, a subsecond tail at a speaker change lacks
    # enough isolated audio to support either label. Keep it out of notes.
    for i, row in enumerate(rows):
        if row["end"] - row["start"] >= MIN_SAMPLE or row["id"] in edited:
            continue
        adjacent = rows[max(0, i - 1) : i + 2]
        if any(
            source(row) != source(other)
            and max(row["start"], other["start"]) - min(row["end"], other["end"]) <= 1000
            for other in adjacent
        ):
            new = next(free, None)
            if new is None:
                break
            review.add(new)
            edited[row["id"]] = new
    return [dict(r, speaker=edited[r["id"]]) if r["id"] in edited else r for r in rows], review


async def audit_dialogue(folder, rows, solo, vectors):
    # A single block lacks independent cross-block comparisons. Limit this
    # extra pass to short dialogues with competing, well-supported voices.
    if len(rows) > AUDIT_LIMIT or not single_block(rows):
        return rows, set()
    anchors = {g: v for g, v in vectors.items() if sum(b - a for a, b in solo[g]) >= 4000}
    disputed = {
        g
        for g, v in anchors.items()
        if any(0.30 <= audio.similarity(v, w) < 0.52 for h, w in anchors.items() if g != h)
    }
    turns = [r for r in rows if source(r) in disputed and 1000 <= r["end"] - r["start"] <= 6000]
    if not turns:
        return rows, set()
    features = await turn_profiles(folder, turns)
    return await asyncio.to_thread(recheck_turns, rows, anchors, features)


def single_block(rows):
    return all(r["end"] <= 1000 * (audio.BLOCK_SECONDS + 5) for r in rows)


def assign(rows, vectors, hint=0, references=(), *, facts=None, recurring=(), isolated=()):
    """Assign whole original groups to stable references or leave them unresolved."""
    solo, overlap = facts or evidence(rows)
    lengths = {g: sum(b - a for a, b in spans) for g, spans in solo.items()}
    vec = {g: audio.unit(v) for g, v in vectors.items() if v and any(v) and g in solo}
    if references and (
        len(set(references)) != len(references) or not set(references) <= vec.keys()
    ):
        raise audio.RecordingError("样本缺少清晰的单人发言，请换一个分组")
    if not vec:
        # Never fabricate a match from silence or a missing vector.
        return dict.fromkeys(solo, REVIEW)

    def conflict(g, h):
        shared = overlap[tuple(sorted((g, h)))]
        return shared >= 2500 or (shared >= 600 and shared >= 0.12 * min(lengths[g], lengths[h]))

    def ranked(g, seeds):
        return sorted(
            ((audio.similarity(vec[g], vec[h]), h) for h in seeds if not conflict(g, h)),
            reverse=True,
        )

    # In automatic mode a brief isolated sound in a long discussion should
    # not create another participant by itself. Keep it available for review.
    support = min(15_000, max(1000, sum(lengths.values()) * 0.04))
    local = single_block(rows)
    candidates = sorted(vec, key=lambda g: (-lengths[g], g))
    seeds = list(references)
    if not seeds:
        for g in candidates:
            if hint and len(seeds) >= hint:
                break
            if g in isolated or (
                seeds and g not in recurring and lengths[g] < (MIN_SAMPLE if hint else support)
            ):
                continue
            options = ranked(g, seeds)
            # Two sustained voices need more than a moderate resemblance to
            # be treated as one. The threshold for a sole match below agrees.
            threshold = 0.40
            if local or (len(seeds) == 1 and lengths[g] >= 0.4 * lengths[seeds[0]]):
                threshold = 0.52
            if not options or options[0][0] < threshold:
                seeds.append(g)
    result = dict.fromkeys(solo, REVIEW)
    members = {s: [s] for s in seeds}
    for s in seeds:
        result[s] = s
    for g in candidates:
        if g in members:
            continue
        matches = ranked(g, seeds)
        if not matches:
            continue
        score, best = matches[0]
        gap = score - matches[1][0] if len(matches) > 1 else math.inf
        if gap < 0.10 or any(conflict(g, other) for other in members[best]):
            continue
        cutoff = 0.40 if not hint and not references else 0.33
        if lengths[g] < 2000 or len(seeds) == 1:
            cutoff = max(cutoff, 0.52)
        if score >= cutoff:
            result[g] = best
            members[best].append(g)
    return result


def regroup(rows, mapping):
    """Retain original labels for later calibration; do not change words or timings."""
    ids = {}
    for row in rows:
        target = mapping[source(row)]
        if target:
            ids.setdefault(target, len(ids) + 1)
    speakers = [dict(id=i, name=f"讲话人 {i}", role="") for i in ids.values()]
    if REVIEW in mapping.values():
        ids[REVIEW] = len(ids) + 1
        speakers.append(dict(id=ids[REVIEW], name="待确认", role="", kind="review"))
    result = []
    for row in rows:
        group = source(row)
        target = mapping[group]
        flags = list(row["flags"])
        if not target and "核对讲话人" not in flags:
            flags.append("核对讲话人")
        result.append(row | dict(voice=group, speaker=ids[target], flags=flags))
    return speakers, result


async def analyze(folder, rows, hint=0, references=()):
    facts = await asyncio.to_thread(evidence, rows)
    solo = facts[0]
    if references and not set(references) <= solo.keys():
        raise audio.RecordingError("找不到所选的原始分组")
    if not references and len(solo) <= 1:
        return {g: g for g in solo}
    vectors = await profiles(folder, solo)
    return assign(rows, vectors, hint, references, facts=facts)


async def refine(folder, rows, hint=0):
    """For a new import only. Calibration of saved recordings reuses their labels."""
    facts = await asyncio.to_thread(evidence, rows)
    solo = facts[0]
    updated, recurring = await audit_brief(folder, rows, solo)
    if updated is not rows:
        facts = await asyncio.to_thread(evidence, updated)
    if len(facts[0]) <= 1:
        return regroup(updated, {g: g for g in facts[0]})
    isolated = facts[0].keys() - solo.keys() - recurring
    vectors = await profiles(folder, facts[0])
    checked, review = await audit_dialogue(folder, updated, facts[0], vectors)
    if checked is not updated:
        facts = await asyncio.to_thread(evidence, checked)
        # Don't use a disputed turn as a new voice, or train references on
        # our own predictions. The next pass still uses the frozen vectors.
    mapping = assign(checked, vectors, hint, facts=facts, recurring=recurring, isolated=isolated)
    mapping.update(dict.fromkeys(review, REVIEW))
    return regroup(checked, mapping)
