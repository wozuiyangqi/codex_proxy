"""Deterministic byte/character/line boundary checks with deliberately tiny blocks."""

import json

import pytest

from swarm import patches, workspace
from swarm import text_windows as windows


@pytest.mark.parametrize("block", [1, 2, 5, 13, 27, 260])
def test_utf8_boundaries_and_later_matches(tmp_path, monkeypatch, block):
    monkeypatch.setattr(windows, "BLOCK", block)
    project = workspace.identify(str(tmp_path))
    path = tmp_path / "测试.txt"
    lines = ["\ufeff前缀", "test😀same", "", "中🖐️test😀sameB", "末尾程序"]
    original = "\r\n".join(lines)
    path.write_bytes(original.encode())
    result = windows.search(project, path.name, "test😀same", 3)
    hits = json.loads(result.text)
    assert len(hits) == 1 and hits[0]["line"] == 4
    assert "test😀same" in hits[0]["text"]
    a, b = result.spans[0]
    assert original.encode()[a:b].decode() == hits[0]["text"]
    assert original[hits[0]["offset"] :].startswith(hits[0]["text"])
    partial = windows.read(project, path.name, start_line=2, end_line=4)
    assert partial.text == "2 | test😀same\n3 | \n4 | 中🖐️test😀sameB"
    assert partial.version == workspace.snapshot(project, path.name)[1]
    plan = patches.plan(
        project,
        path.name,
        [dict(line=4, old_text="test😀same", new_text="修改")],
        result.version,
        result.spans,
    )
    assert plan["edits"][0]["start"] == original.encode().rindex("test😀same".encode())
    assert plan["result_hash"] == workspace.digest(original.replace("test😀sameB", "修改B"))
    assert (
        windows.read(project, path.name, offset=original.index("🖐")).text
        == original[original.index("🖐") :]
    )


def test_long_lines_and_joining_character_pages(tmp_path):
    project = workspace.identify(str(tmp_path))
    path = tmp_path / "long.txt"
    original = "🙂" * 17997 + "alpha=10\n" + "尾" * 9000
    path.write_text(original)
    first = windows.read(project, path.name, start_line=1, end_line=1)
    assert "offset=18000" in first.text
    second = windows.read(project, path.name, offset=18000)
    edits = [dict(line=1, old_text="alpha=10", new_text="alpha=20")]
    with pytest.raises(ValueError, match="尚未读取"):
        patches.plan(project, path.name, edits, first.version, first.spans)
    plan = patches.plan(project, path.name, edits, first.version, second.spans + first.spans)
    assert plan["result_hash"] == workspace.digest(original.replace("alpha=10", "alpha=20"))


def test_invalid_ranges_and_strict_response_limits(tmp_path):
    project = workspace.identify(str(tmp_path))
    file = tmp_path / "many.txt"
    file.write_text("match\n" * 400)
    for bad in (
        dict(start_line=0, end_line=2),
        dict(start_line=2, end_line=1),
        dict(start_line=1, end_line=301),
        dict(start_line=401, end_line=420),
        dict(offset=-1),
        dict(offset=2401),
    ):
        with pytest.raises(ValueError):
            windows.read(project, file.name, **bad)
    matches = windows.search(project, file.name, "match", 301)
    assert len(matches.spans) == 20
    assert json.loads(matches.text.splitlines()[0])[-1]["line"] == 320
    assert windows.search(project, file.name, "none").spans == []
    for query in ("", "\n", "bad\0", "x" * 513):
        with pytest.raises(ValueError):
            windows.search(project, file.name, query)
    assert windows.read(project, file.name, start_line=101, end_line=400).text.endswith(
        "400 | match"
    )


@pytest.mark.parametrize("fallback", [True, False])
def test_multiple_edits_move_unmodified_ranges_until_offsets_realign(
    tmp_path, monkeypatch, fallback
):
    if fallback:
        monkeypatch.setattr(patches, "clone", lambda *_: False)
    project = workspace.identify(str(tmp_path))
    file = tmp_path / "mix.txt"
    raw = "start=AA\ntext😃\nkeep\nkey=1234\ntail=😀\n"
    file.write_bytes(raw.encode())
    read = windows.read(project, file.name)
    edits = [
        dict(line=5, old_text="tail=😀", new_text="tail=😁"),
        dict(line=1, old_text="AA", new_text="AAAA"),
        dict(line=2, old_text="text😃", new_text="TEXt😃"),
        dict(line=4, old_text="1234", new_text="15"),
    ]
    plan = patches.plan(project, file.name, edits, read.version, read.spans)
    key = "b" * 32
    patches.backup(tmp_path, key, plan)
    data = patches.publish(tmp_path, key, plan, read.version)
    assert file.read_text() == "start=AAAA\nTEXt😃\nkeep\nkey=15\ntail=😁\n"
    patches.publish(tmp_path, key, plan, data["version"], undo=True)
    assert file.read_bytes() == raw.encode()
