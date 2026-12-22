"""Targeted text edits from project tools, including authorization, backup and undo."""

import asyncio
import json
import os
from pathlib import Path

import pytest

from swarm import api, patches, text_windows
from tests.test_features import OTHER
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_workspace_writes import group as group


def edit(line, old, new):
    return dict(line=line, old_text=old, new_text=new)


def big_file(root, name="example.txt"):
    path = root / name
    head = b"\xef\xbb\xbf" + ("不相关的前半部分\r\n" * 42000).encode()
    tail = ("保密内容，不应出现在回执或模型中\r\n" * 28000).encode()
    original = head + "name = '原文'\r\nnumber = 6\r\n".encode() + tail
    path.write_bytes(original)
    path.chmod(0o750)
    assert len(original) > 2 * 1024 * 1024
    return path, original


def test_targeted_search_read_edit_and_exact_restore(group):
    who = group.add("auto")
    file, original = big_file(group.root)
    hits = group.tool(who, "search_file", file.name, query="number =", start_line=1)
    assert "42002" in hits and "number = 6" in hits and "保密内容" not in hits
    excerpt = group.tool(who, "read_lines", file.name, start_line=42001, end_line=42002)
    assert "name = '原文'" in excerpt and "number = 6" in excerpt
    assert "保密内容" not in excerpt and "不相关" not in excerpt
    edits = [edit(42002, "number = 6", "number = 7"), edit(42001, "'原文'", "'新值'")]
    group.tool(who, "patch_file", file.name, edits=edits)
    assert file.read_bytes() == original.replace("原文".encode(), "新值".encode()).replace(
        b"number = 6", b"number = 7"
    )
    assert file.stat().st_mode & 0o777 == 0o750
    (item,) = group.history()
    assert item["kind"] == "patch" and item["edit_count"] == 2
    assert item["has_backup"] and item["source"] == "auto"
    url = group.detail(item)
    detail = group.client.get(url).json()
    assert "42001" in detail["preview"] and "42002" in detail["preview"]
    assert "原文" in detail["preview"] and "新值" in detail["preview"]
    assert "保密内容" not in json.dumps(detail, ensure_ascii=False)
    (record,) = group.client.portal.call(
        api.store.all, "SELECT data FROM swarm_changes WHERE change_id=%s", (item["id"],)
    )
    assert len(record["data"].encode()) < 8192
    assert group.client.get(url + "/backup").content == original
    group.undo(item)
    assert file.read_bytes() == original
    assert file.stat().st_mode & 0o777 == 0o750
    assert list(group.root.iterdir()) == [file]


def test_line_insert_remove_and_reverse_order(group):
    writer = group.add("develop")
    file, original = big_file(group.root)
    group.tool(writer, "read_lines", file.name, start_line=42001, end_line=42003)
    group.tool(
        writer,
        "patch_file",
        file.name,
        edits=[
            edit(42001, "name = '原文'\n", "name = '原文'\nflag=True\n"),
            edit(42002, "number = 6\n", ""),
        ],
    )
    changed = original.replace(b"number = 6\r\n", b"flag=True\r\n")
    assert file.read_bytes() == changed
    group.tool(writer, "search_file", file.name, query="flag=True", start_line=1)
    group.tool(
        writer, "patch_file", file.name, edits=[edit(42002, "flag=True", "flag=False\nretry=2")]
    )
    assert file.read_bytes() == changed.replace(b"flag=True", b"flag=False\r\nretry=2")
    second, first = group.history()
    group.undo(first, 409)
    group.undo(second)
    assert file.read_bytes() == changed
    group.undo(first)
    assert file.read_bytes() == original


def test_approval_only_stages_patch_and_rechecks_original(group):
    who = group.add("propose")
    file, original = big_file(group.root)
    group.tool(who, "search_file", file.name, query="number = 6", start_line=1)
    patch = [edit(42002, "6", "55")]
    group.tool(who, "patch_file", file.name, edits=patch, ok=False)
    group.tool(who, "propose_patch", file.name, edits=patch)
    a = group.job.rows[1]["steps"][-1]["action"]
    url = group.url + "/actions/" + a
    data = group.client.get(url).json()
    assert data["kind"] == "patch" and data["content"] == "" and "42002" in data["preview"]
    assert file.read_bytes() == original and group.history() == []
    assert group.client.post(url, json={"approve": True}).json()["status"] == "approved"
    assert file.read_bytes() == original.replace(b"number = 6", b"number = 55")
    (item,) = group.history()
    assert item["source"] == "review"
    group.undo(item)
    assert file.read_bytes() == original
    group.tool(who, "read_lines", file.name, start_line=42002, end_line=42002)
    group.tool(who, "propose_patch", file.name, edits=patch)
    url = group.url + "/actions/" + group.job.rows[1]["steps"][-1]["action"]
    with file.open("ab") as fp:
        fp.write(b"external")
    assert group.client.post(url, json={"approve": True}).json()["status"] == "failed"
    assert (
        file.read_bytes() == original + b"external" and group.history()[0]["status"] == "conflict"
    )


def test_stale_read_unseen_target_and_bad_patch_are_safe(group):
    writer = group.add("auto")
    file = group.root / "demo.py"
    original = "a=1; a=1\nb=10\nc=11\n"
    file.write_text(original)
    group.tool(writer, "read_lines", file.name, start_line=1, end_line=2)
    for edits in (
        [],
        [edit(0, "a", "b")],
        [edit(1, "a=1", "a=0")],
        [edit(1, "missing", "a")],
        [edit(3, "c=11", "c=6")],
        [edit(2, "b=10", "b=9"), edit(2, "10", "20")],
        [edit(2, "b=10", "b=20"), edit(3, "not there", "x")],
        [edit(2, "", "unsafe")],
        [edit(2, "b", "bad\0")],
        [dict(line=True, old_text="b", new_text="ok")],
        [dict(line=2, old_text="10", new_text="20", unknown=True)],
        [edit(2, "b=10", "x" * 131073)],
    ):
        group.tool(writer, "patch_file", file.name, edits=edits, ok=False)
        assert file.read_text() == original
    file.write_text(original + "external\n")
    assert "冲突" in group.tool(
        writer, "patch_file", file.name, edits=[edit(2, "b=10", "b=12")], ok=False
    )
    assert file.read_text() == original + "external\n"
    assert not any(item["status"] == "applied" for item in group.history())


def test_agents_cannot_use_another_members_reads_or_grants(group):
    a, b = group.add("auto", "写甲"), group.add("auto", "写乙")
    reader = group.add("read", "查看")
    none = group.add("none", "未授权")
    file, original = big_file(group.root)
    group.tool(reader, "search_file", file.name, query="number", start_line=1)
    group.tool(none, "read_lines", file.name, start_line=1, end_line=2, ok=False)
    group.tool(none, "search_file", file.name, query="number", start_line=1, ok=False)
    for who in (a, reader, none):
        group.tool(who, "patch_file", file.name, edits=[edit(42002, "6", "4")], ok=False)
    for who in (a, b):
        group.tool(who, "read_lines", file.name, start_line=42002, end_line=42002)

    async def race():
        return await asyncio.gather(
            *(
                group.call(
                    index, "patch_file", path=file.name, edits=[edit(42002, "6", str(index))]
                )
                for index in (a, b)
            )
        )

    results = group.client.portal.call(race)
    assert sum(r[2] for r in results) == 1
    winning = next(i for i, r in enumerate(results) if r[2])
    assert file.read_bytes() == original.replace(b"number = 6", f"number = {winning}".encode())
    (item,) = [i for i in group.history() if i["status"] == "applied"]
    key = group.detail(item)
    group.client.post("/api/auth/login", json=OTHER).raise_for_status()
    assert group.client.get(key + "/backup").status_code == 404
    assert group.client.post(key + "/rollback").status_code == 404


def test_partial_read_never_grants_whole_rewrite(group):
    member = group.add("auto")
    file = group.root / "small.txt"
    file.write_text("alpha\nbeta\ngamma\n")
    group.tool(member, "search_file", file.name, query="beta", start_line=1)
    group.tool(member, "write_file", file.name, content="lost", ok=False)
    group.tool(member, "patch_file", file.name, edits=[edit(2, "beta", "B")])
    group.tool(member, "write_file", file.name, content="lost", ok=False)
    assert file.read_text() == "alpha\nB\ngamma\n"
    group.tool(member, "read_file", file.name)
    group.tool(member, "write_file", file.name, content="done")
    later, earlier = [x for x in group.history() if x["status"] == "applied"]
    group.undo(later)
    group.undo(earlier)
    assert file.read_text() == "alpha\nbeta\ngamma\n"


def test_long_single_line_windows_and_protected_files(group):
    who = group.add("auto")
    file = group.root / "long.json"
    file.write_text('{"padding":"' + "甲" * 350000 + '","active":false}')
    text = group.tool(who, "read_file", file.name, offset=349999)
    assert '"active":false' in text and len(text) < 200
    group.tool(who, "patch_file", file.name, edits=[edit(1, '"active":false', '"active":true')])
    assert file.read_text().endswith(',"active":true}')
    (group.root / "link").symlink_to(file)
    (group.root / ".env").write_text("abc")
    (group.root / "bad.bin").write_bytes(b"abc\x00" + b"x" * 1000000)
    (group.root / "bad.txt").write_bytes(b"abc" + b"x" * 1000000 + b"\xff")
    os.link(file, group.root / "hard")
    for path in ("link", ".env", "../unrelated", "bad.bin", "hard", "bad.txt"):
        group.tool(who, "search_file", path, query="abc", start_line=1, ok=False)
        group.tool(who, "read_lines", path, start_line=1, end_line=1, ok=False)
        group.tool(who, "patch_file", path, edits=[edit(1, "abc", "xyz")], ok=False)


def test_backup_is_independent_and_verified_before_undo(group):
    who = group.add("auto")
    file, original = big_file(group.root)
    group.tool(who, "read_lines", file.name, start_line=42001, end_line=42002)
    group.tool(who, "patch_file", file.name, edits=[edit(42001, "原文", "修改")])
    (item,) = group.history()
    backup = Path(api.store.private) / "backups" / "workspace" / item["id"]
    assert backup.stat().st_mode & 0o777 == 0o600
    assert backup.read_bytes() == original
    group.client.portal.call(api.store.close)
    group.client.portal.call(api.store.open)
    saved = file.read_bytes()
    file.write_text("someone else")
    assert group.client.get(group.detail(item) + "/backup").content == original
    group.undo(item, 409)
    assert file.read_text() == "someone else"
    file.write_bytes(saved)
    backup.write_bytes(b"damaged")
    assert group.client.get(group.detail(item) + "/backup").status_code == 409
    group.undo(item, 409)
    assert file.read_bytes() == saved


def test_rejected_journal_does_not_leave_orphaned_large_files(group, monkeypatch):
    who = group.add("auto")
    file, original = big_file(group.root)
    group.tool(who, "read_lines", file.name, start_line=42002, end_line=42002)
    real = api.store.execute

    async def reject(sql, *args):
        if sql.startswith("INSERT INTO swarm_changes"):
            raise OSError("storage unavailable")
        return await real(sql, *args)

    monkeypatch.setattr(api.store, "execute", reject)
    group.tool(who, "patch_file", file.name, edits=[edit(42002, "6", "7")], ok=False)
    assert not group.history() and file.read_bytes() == original
    assert not list((Path(api.store.private) / "backups" / "workspace").glob("*"))


def test_backup_failure_or_late_external_edit_cannot_overwrite(group, monkeypatch):
    who = group.add("auto")
    file, original = big_file(group.root)
    group.tool(who, "read_lines", file.name, start_line=42002, end_line=42002)
    edits = [edit(42002, "number = 6", "number = 7")]
    with monkeypatch.context() as scoped:

        def fail(*args):
            raise OSError("full")

        scoped.setattr(patches, "backup", fail)
        group.tool(who, "patch_file", file.name, edits=edits, ok=False)
        (item,) = group.history()
        assert not item["has_backup"] and file.read_bytes() == original
        assert group.client.get(group.detail(item) + "/backup").status_code == 404

    real = patches.update

    def interleave(*args):
        real(*args)
        with file.open("ab") as stream:
            stream.write(b"outside")

    monkeypatch.setattr(patches, "update", interleave)
    group.tool(who, "patch_file", file.name, edits=edits, ok=False)
    item = group.history()[0]
    assert item["status"] == "conflict"
    assert group.client.get(group.detail(item) + "/backup").content == original
    assert list(group.root.iterdir()) == [file]
    assert file.read_bytes() == original + b"outside"


def test_cancellation_during_large_file_staging_aborts_publication(group, monkeypatch):
    who = group.add("auto")
    file, original = big_file(group.root)
    group.tool(who, "read_lines", file.name, start_line=42002, end_line=42002)
    real = patches.update

    def stop(*args):
        real(*args)
        group.job.stopping = True

    monkeypatch.setattr(patches, "update", stop)
    group.tool(who, "patch_file", file.name, edits=[edit(42002, "6", "7")], ok=False)
    assert file.read_bytes() == original and list(group.root.iterdir()) == [file]
    assert group.history()[0]["status"] == "failed"


def test_size_ceiling_and_unseen_bytes_never_modified(group, monkeypatch):
    member = group.add("auto")
    file = group.root / "above.txt"
    with file.open("wb") as stream:
        stream.truncate(text_windows.MAX_BYTES + 1)
    assert "256 MiB" in group.tool(member, "read_file", file.name, ok=False)
    group.tool(member, "search_file", file.name, query="test", start_line=1, ok=False)
    original = ("X" * 400 + "needle" + "Y" * 400 + "secret").encode()
    file.write_bytes(original)
    monkeypatch.setattr(text_windows, "MAX_BYTES", len(original))
    text = group.tool(member, "search_file", file.name, query="needle", start_line=1)
    assert "secret" not in text
    for edits in (
        [edit(1, "needle", "needless")],
        [edit(1, "secret", "hide")],
        [edit(1, "needle", "change")] * 33,
    ):
        group.tool(member, "patch_file", file.name, edits=edits, ok=False)
        assert file.read_bytes() == original
    group.tool(member, "patch_file", file.name, edits=[edit(1, "needle", "change")])
    assert file.read_bytes() == original.replace(b"needle", b"change")
    group.undo(group.history()[0])
    assert file.read_bytes() == original


@pytest.mark.parametrize("fallback", [True, False])
def test_fixed_width_replacement_writes_only_changed_bytes_on_clone(group, monkeypatch, fallback):
    who = group.add("auto")
    file, original = big_file(group.root)
    group.tool(who, "search_file", file.name, query="number = ", start_line=1)
    if fallback:
        monkeypatch.setattr(patches, "clone", lambda *_: False)
    written = []
    real = patches.write_at

    def record(fd, offset, data):
        if data:
            written.append((offset, len(data)))
        return real(fd, offset, data)

    monkeypatch.setattr(patches, "write_at", record)
    group.tool(who, "patch_file", file.name, edits=[edit(42002, "number = 6", "number = 7")])
    (item,) = group.history()
    assert file.read_bytes() == original.replace(b"number = 6", b"number = 7")
    if item["cloned"]:
        assert written == [(original.index(b"number = 6") + 9, 1)]
    else:
        assert max(n for _, n in written) <= text_windows.BLOCK
    assert not fallback or not item["cloned"]
    group.undo(item)
    assert file.read_bytes() == original


def test_line_ending_and_bom_safety_for_multiline_replacement(group):
    who = group.add("auto")
    file = group.root / "first.txt"
    original = "\ufeffA\r\nB\r\nC"
    file.write_bytes(original.encode())
    group.tool(who, "read_lines", file.name, start_line=1, end_line=3)
    group.tool(who, "patch_file", file.name, edits=[edit(1, "\ufeffA", "A")], ok=False)
    group.tool(who, "patch_file", file.name, edits=[edit(1, "A\nB", "A\nX"), edit(3, "C", "C\nD")])
    assert file.read_bytes() == "\ufeffA\r\nX\r\nC\r\nD".encode()
    group.undo(group.history()[0])
    assert file.read_bytes() == original.encode()


def test_silent_damage_outside_the_replacement_is_detected(group, monkeypatch):
    who = group.add("auto")
    file, original = big_file(group.root)
    group.tool(who, "read_lines", file.name, start_line=42002, end_line=42002)
    real = patches.update

    def damage(source, dest, cloned, action):
        result = real(source, dest, cloned, action)
        os.pwrite(dest, b"x", len(original) - 1)
        return result

    monkeypatch.setattr(patches, "update", damage)
    group.tool(who, "patch_file", file.name, edits=[edit(42002, "6", "7")], ok=False)
    assert file.read_bytes() == original and list(group.root.iterdir()) == [file]
    (item,) = group.history()
    assert item["status"] == "failed" and "校验" in item["result"]


def test_proposed_whole_rewrite_requires_complete_read_after_a_window(group):
    who = group.add("propose")
    file = group.root / "short.txt"
    file.write_text("prefix\ntarget\nsuffix")
    group.tool(who, "read_lines", file.name, start_line=2, end_line=2)
    group.tool(who, "propose_file", file.name, content="replacement", ok=False)
    assert not group.client.portal.call(api.store.all, "SELECT * FROM swarm_actions")
    group.tool(who, "read_file", file.name)
    group.tool(who, "propose_file", file.name, content="replacement")
    assert file.read_text() == "prefix\ntarget\nsuffix"


def test_old_read_spans_are_not_carried_forward_when_file_changes(group):
    who = group.add("auto")
    file = group.root / "demo.txt"
    file.write_text("a=1\nb=2\n")
    group.tool(who, "read_lines", file.name, start_line=1, end_line=1)
    file.write_text("a=1\nb=12\n")
    group.tool(who, "read_lines", file.name, start_line=2, end_line=2)
    group.tool(who, "patch_file", file.name, edits=[edit(1, "1", "3")], ok=False)
    group.tool(who, "patch_file", file.name, edits=[edit(2, "12", "3")])
    assert file.read_text() == "a=1\nb=3\n"


def test_limit_success_and_rejection_survive_approval(group):
    who = group.add("propose")
    target = group.root / "data.txt"
    target.write_text("A\nB\n")
    group.tool(who, "search_file", target.name, query="B", start_line=1)
    group.tool(who, "propose_patch", target.name, edits=[edit(2, "B", "C")])
    key = group.job.rows[1]["steps"][-1]["action"]
    url = group.url + "/actions/" + key
    assert group.client.post(url, json={"approve": False}).json()["status"] == "rejected"
    assert group.client.post(url, json={"approve": True}).status_code == 409
    assert not group.history() and target.read_text() == "A\nB\n"
    group.tool(who, "propose_patch", target.name, edits=[edit(2, "B", "C")])
    url = group.url + "/actions/" + group.job.rows[1]["steps"][-1]["action"]
    group.bind("")
    assert group.client.post(url, json={"approve": True}).status_code == 409
    assert not group.history() and target.read_text() == "A\nB\n"
