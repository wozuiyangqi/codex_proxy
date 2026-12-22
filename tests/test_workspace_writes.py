"""Project changes must be scoped to an authorized member and be reversible."""

import asyncio
import fcntl
import os
from uuid import uuid4

import pytest

from swarm import api, catalog, workspace
from swarm.engine import Batch
from tests.test_features import OTHER
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401 - requested dynamically


def test_reviewed_nested_creation_is_deferred_and_non_destructive(tmp_path):
    root = workspace.identify(str(tmp_path))
    change = workspace.proposal(root, "docs/使用/recovery.md", "说明\n")
    assert change["parents"] == ["docs", "docs/使用"]
    assert not (tmp_path / "docs").exists()
    workspace.apply_change(change)
    assert (tmp_path / change["path"]).read_text() == "说明\n"
    with pytest.raises(ValueError, match="冲突|修改"):
        workspace.apply_change(change)


def test_approval_rejects_replaced_or_locked_targets(tmp_path):
    file = tmp_path / "hello.txt"
    file.write_text("old")
    root = workspace.identify(str(tmp_path))
    draft = workspace.proposal(root, file.name, "new")
    with workspace.directory(root) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(ValueError, match="冲突|忙"):
            workspace.apply_change(draft)
    # Even an identical-looking replacement has a different identity.
    file.rename(tmp_path / "old")
    file.write_text("old")
    with pytest.raises(ValueError, match="冲突|修改"):
        workspace.apply_change(draft)
    assert file.read_text() == "old"


def test_missing_parent_cannot_be_redirected_through_link(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    root = workspace.identify(str(folder))
    draft = workspace.proposal(root, "docs/next/file.txt", "hello")
    (folder / "docs").symlink_to(tmp_path)
    with pytest.raises((OSError, ValueError)):
        workspace.apply_change(draft)
    assert not (tmp_path / "next").exists()


class Group:
    def __init__(self, client, url, root):
        self.client = client
        self.url = url
        self.root = root
        self.room = int(url.rsplit("/", 1)[1])
        self.ids = []
        self.job = None
        self.bind(root)

    def bind(self, root):
        self.client.put(self.url + "/workspace", json={"path": str(root)}).raise_for_status()

    def add(self, access, name="小明"):
        response = self.client.post(
            self.url + "/members", json=dict(role="开发", avatar=1, name=name, access=access)
        )
        assert response.status_code == 200, response.text
        self.ids.append(response.json()["id"])
        return len(self.ids) - 1

    def start(self):
        async def prepare():
            people = [p for p in await api.store.members(self.room) if p["id"] in self.ids]
            job = Batch(api.store, lambda *_: None, self.room, "parallel", "整理文档", people, "")
            job.project = await catalog.bind(api.store, 1, self.room, people)
            await job.prepare()
            for row in job.rows[1:]:
                job.attach(row, "tid" + str(row["id"]), "model")
            return job

        self.job = self.client.portal.call(prepare)

    async def call(self, who, tool, **kwargs):
        row = self.job.rows[who + 1]
        fut = asyncio.get_running_loop().create_future()
        await self.job.tools.consume(
            row,
            dict(
                reply=fut, tool="swarm_" + tool, turnId="turn", callId=uuid4().hex, arguments=kwargs
            ),
        )
        return await fut

    def tool(self, who, tool, path=None, *, ok=True, **kwargs):
        if self.job is None:
            self.start()
        if tool == "read_file":
            kwargs.setdefault("offset", 0)
        if path is not None:
            kwargs["path"] = path

        async def run():
            return await self.call(who, tool, **kwargs)

        text, _, success = self.client.portal.call(run)
        assert success is ok, (tool, text)
        return text

    def history(self):
        r = self.client.get(self.url + "/changes")
        assert r.status_code == 200, r.text
        return r.json()["items"]

    def detail(self, item):
        return self.url + "/changes/" + item["id"]

    def undo(self, item, expected=200):
        r = self.client.post(self.detail(item) + "/rollback")
        assert r.status_code == expected, r.text
        return r.json()


@pytest.fixture
def group(web, tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    return Group(*web, root)


def test_only_authorized_member_can_write_and_rollback(group):
    writer = group.add("auto")
    others = [group.add(v, v) for v in ("read", "none", "propose")]
    path = "docs/恢复/流程.md"
    for who in others:
        group.tool(who, "create_directory", "docs", ok=False)
        group.tool(who, "write_file", path, content="越权", ok=False)
    assert not (group.root / "docs").exists()
    group.tool(writer, "write_file", path, content="首版\n")
    assert (group.root / path).read_text() == "首版\n"
    (change,) = group.history()
    assert change["kind"] == "create" and change["actor"] == "小明"
    assert change["status"] == "applied" and change["source"] == "auto"
    step = group.job.rows[1]["steps"][-1]
    assert step["change"] == change["id"] and "action" not in step
    assert group.undo(change)["status"] == "reverted"
    assert not (group.root / "docs").exists()
    group.undo(change, 409)
    assert group.history()[0]["reverted_at"] >= change["created"]


def test_backup_diff_and_rollback_preserve_bytes_and_mode(group):
    writer = group.add("auto")
    target = group.root / "a.py"
    target.write_bytes("旧内容\r\n".encode())
    target.chmod(0o750)
    assert "读取" in group.tool(writer, "write_file", "a.py", content="盲写", ok=False)
    assert group.tool(writer, "read_file", "a.py") == "旧内容\r\n"
    group.tool(writer, "write_file", "a.py", content="新内容\n")
    item = group.history()[0]
    assert item["kind"] == "modify" and "before" not in item and target.read_text() == "新内容\n"
    assert target.stat().st_mode & 0o777 == 0o750
    url = group.detail(item)
    diff = group.client.get(url).json()
    assert "-旧内容" in diff["preview"] and "+新内容" in diff["preview"]
    assert group.client.get(url + "/backup").content == "旧内容\r\n".encode()
    # History and manual rollback do not depend on a member still being present.
    group.client.delete(group.url + f"/members/{group.ids[writer]}").raise_for_status()
    target.write_text("人为修改")
    assert "冲突" in group.undo(item, 409)["detail"]
    assert target.read_text() == "人为修改"
    assert group.history()[0]["status"] == "applied"
    assert group.history()[0]["rollback_error"]


def test_successive_changes_undo_in_reverse_order(group):
    writer = group.add("auto")
    path = "existing.sh"
    file = group.root / path
    file.write_bytes(b"first\r\n")
    file.chmod(0o750)
    group.tool(writer, "read_file", path)
    group.tool(writer, "write_file", path, content="second\n")
    group.tool(writer, "write_file", path, content="third\n")
    third, second = group.history()
    group.undo(second, 409)
    assert file.read_text() == "third\n"
    group.undo(third)
    assert file.read_text() == "second\n"
    group.undo(second)
    assert file.read_bytes() == b"first\r\n"
    assert file.stat().st_mode & 0o777 == 0o750


def test_explicit_directory_rollback_never_erases_other_work(group):
    writer = group.add("auto")
    group.tool(writer, "create_directory", "docs/empty")
    (item,) = group.history()
    assert item["kind"] == "mkdir"
    new = group.root / "docs/empty/extra.txt"
    new.write_text("keep")
    group.undo(item, 409)
    assert new.read_text() == "keep"
    new.unlink()
    (group.root / "docs/other").mkdir()
    group.undo(item)
    assert not new.parent.exists()
    assert (group.root / "docs/other").is_dir()


def test_two_writers_and_external_editor_conflict(group):
    a, b = group.add("auto"), group.add("auto", "小强")
    target = group.root / "text.txt"
    target.write_text("before")
    for who in (a, b):
        group.tool(who, "read_file", target.name)

    async def race():
        return await asyncio.gather(
            *(group.call(i, "write_file", path="text.txt", content=str(i)) for i in (a, b))
        )

    answers = group.client.portal.call(race)
    assert sum(ok for _, _, ok in answers) == 1
    winner = next(i for i, (_, _, ok) in enumerate(answers) if ok)
    assert target.read_text() == str(winner)
    assert {r["status"] for r in group.history()} == {"conflict", "applied"}
    group.tool(1 - winner, "read_file", target.name)
    assert "冲突" in group.tool(
        1 - winner, "write_file", target.name, content="overwrite", ok=False
    )
    target.write_text("new outside version")
    assert "冲突" in group.tool(winner, "write_file", target.name, content="overwrite", ok=False)
    assert target.read_text() == "new outside version"


def test_reviewed_changes_have_the_same_backup_and_history(group):
    member = group.add("propose")
    group.tool(member, "propose_file", "new/folder/example.txt", content="ok")
    assert not (group.root / "new").exists()
    key = group.job.rows[1]["steps"][-1]["action"]
    url = group.url + "/actions/" + key
    assert group.client.get(url).json()["parents"] == ["new", "new/folder"]
    approved = group.client.post(url, json={"approve": True}).json()
    assert approved["status"] == "approved" and (group.root / "new/folder/example.txt").exists()
    (item,) = group.history()
    assert item["source"] == "review" and item["id"] == approved["change"]
    group.undo(item)
    assert not (group.root / "new").exists()


def test_unbinding_and_other_users_cannot_write_or_restore(group):
    writer = group.add("auto")
    group.tool(writer, "write_file", "test.md", content="one")
    (item,) = group.history()
    detail = group.detail(item)
    group.bind("")
    group.tool(writer, "write_file", "other.md", content="two", ok=False)
    assert not (group.root / "other.md").exists()
    group.undo(item, 409)
    assert group.client.get(group.url).json()["members"][-1]["access"] == "none"
    group.client.post("/api/auth/login", json=OTHER).raise_for_status()
    for url in [group.url + "/changes", detail, detail + "/backup"]:
        assert group.client.get(url).status_code == 404
    assert group.client.post(detail + "/rollback").status_code == 404
    assert (group.root / "test.md").read_text() == "one"


def test_unsafe_path_or_changed_parent_cannot_write_outside(group):
    writer = group.add("auto")
    (group.root / "link").symlink_to(group.root.parent)
    outside = group.root.parent / "separate"
    outside.write_text("before")
    os.link(outside, group.root / "hard")
    for name in (
        "../separate",
        ".env",
        "hard",
        "link/separate",
        "dist/a",
        "app.command",
        "/tmp/abs",
    ):
        group.tool(writer, "write_file", name, content="no", ok=False)
    for name in ("../escape", "link/escape", ".git/folder"):
        group.tool(writer, "create_directory", name, ok=False)
    assert not (group.root.parent / "escape").exists()
    assert outside.read_text() == "before"
    assert not (group.root / ".env").exists()


def test_unchanged_text_replacement_and_parent_swap_block_undo(group):
    who = group.add("auto")
    group.tool(who, "write_file", "temp/new.txt", content="hello")
    (record,) = group.history()
    folder = group.root / "temp"
    target = folder / "new.txt"
    target.rename(folder / "other")
    target.write_text("hello")
    group.undo(record, 409)
    assert target.read_text() == "hello"
    folder.rename(group.root / "moved")
    folder.symlink_to(group.root / "moved")
    group.undo(record, 409)
    assert target.read_text() == "hello"


def test_previous_approval_format_can_still_be_applied(group):
    from swarm.db import encode

    member = group.add("propose")
    file = group.root / "a"
    file.write_text("before")
    draft = workspace.proposal(workspace.identify(str(group.root)), "a", "after")
    old = {k: draft[k] for k in ("kind", "project", "path", "base", "content", "preview")}
    key = uuid4().hex
    group.client.portal.call(
        api.store.execute,
        "INSERT INTO swarm_actions(action_id,room,msg,member_id,status,data) VALUES (%s,%s,0,%s,'pending',%s)",
        (key, group.room, group.ids[member], encode(old)),
    )
    result = group.client.post(group.url + "/actions/" + key, json={"approve": True})
    assert result.json()["status"] == "approved"
    assert file.read_text() == "after"
    group.undo(group.history()[0])
    assert file.read_text() == "before"


def test_automatic_writes_fail_closed_when_backup_storage_is_unavailable(group, monkeypatch):
    who = group.add("auto")
    file = group.root / "a.txt"
    file.write_text("original")
    group.tool(who, "read_file", file.name)
    real = api.store.execute

    async def fail_backup(sql, *args):
        if "INSERT INTO swarm_changes" in sql:
            raise OSError("full")
        return await real(sql, *args)

    monkeypatch.setattr(api.store, "execute", fail_backup)
    reason = group.tool(who, "write_file", file.name, content="lost", ok=False)
    assert "备份" in reason
    assert file.read_text() == "original"
    assert group.history() == []


def test_history_and_interrupted_write_after_restart(group):
    who = group.add("auto")
    group.tool(who, "write_file", "note.txt", content="test")
    group.tool(who, "write_file", "note.txt", content="v2")
    v2, v1 = group.history()
    group.client.portal.call(
        api.store.execute,
        "UPDATE swarm_changes SET status='writing' WHERE change_id=%s",
        (v2["id"],),
    )
    group.client.portal.call(api.store.close)
    group.client.portal.call(api.store.open)
    interrupted, previous = group.history()
    assert interrupted["status"] == "interrupted" and previous == v1
    assert group.client.get(group.detail(v2) + "/backup").content == b"test"
    group.undo(v2, 409)
    group.undo(v1, 409)
    assert (group.root / "note.txt").read_text() == "v2"


def test_only_develop_may_run_fixed_checks_with_recorded_output(group, monkeypatch):
    from swarm.capabilities import allowed

    ordinary = group.add("auto", "普通")
    dev = group.add("develop", "开发")
    assert "swarm_run_check" not in allowed({"access": "auto", "tests": True}, [])
    assert "swarm_request_test" in allowed({"access": "auto", "tests": True}, [])
    calls = []

    def sandbox(action, stop):
        calls.append(action["runner"])
        assert not stop.is_set()
        return (0, "退出码 0\nok") if action["runner"] == "compileall" else (1, "退出码 1\nfailed")

    monkeypatch.setattr(workspace, "run_test", sandbox)
    group.tool(ordinary, "run_check", runner="unittest", ok=False)
    group.tool(dev, "run_check", runner="custom-command", ok=False)
    assert not calls
    group.tool(dev, "write_file", "src/demo.py", content="print('ok')")
    assert "退出码 0" in group.tool(dev, "run_check", runner="compileall")
    step = group.job.rows[dev + 1]["steps"][-1]
    url = group.url + "/actions/" + step["action"]
    record = group.client.get(url).json()
    assert record["status"] == "approved" and record["automatic"]
    assert "ok" in record["result"]
    assert group.client.post(url, json={"approve": True}).status_code == 409
    assert "failed" in group.tool(dev, "run_check", runner="unittest", ok=False)
    assert calls == ["compileall", "unittest"]
    group.bind("")
    group.tool(dev, "run_check", runner="unittest", ok=False)
    assert calls == ["compileall", "unittest"]


def test_read_all_pages_before_overwriting_and_report_missing_path(group):
    member = group.add("auto")
    path = group.root / "long.md"
    path.write_text("第一段" * 7000)
    group.tool(member, "read_file", "long.md")
    assert "18000" in group.tool(member, "write_file", "long.md", content="bad", ok=False)
    group.tool(member, "read_file", "long.md", offset=18000)
    group.tool(member, "write_file", "long.md", content="ok")
    assert path.read_text() == "ok"
    group.tool(member, "list_files", "docs", ok=False)
    step = group.job.rows[1]["steps"][-1]
    assert "不存在" in step["detail"] and "docs" in step["title"] + step["detail"]
    group.tool(member, "create_directory", "./docs/")
    group.tool(member, "write_file", "./docs/recovery.md", content="hello")
    assert (group.root / "docs/recovery.md").read_text() == "hello"
    assert group.history()[0]["path"] == "docs/recovery.md"


def test_room_scoped_pagination_and_history_after_member_removal(group):
    from swarm.changes import PAGE_SIZE

    member = group.add("auto")
    group.tool(member, "write_file", "note.txt", content="")
    for i in range(PAGE_SIZE):
        group.tool(member, "write_file", "note.txt", content=f"edit {i} 🗂")
    client = group.client
    history = client.get(group.url + "/changes").json()
    assert history["more"] and len(history["items"]) == PAGE_SIZE
    newest = history["items"][0]
    cursor = history["items"][-1]["id"]
    page = client.get(group.url + "/changes?before=" + cursor).json()
    (oldest,) = page["items"]
    assert not page["more"] and oldest["kind"] == "create"
    assert client.get(group.url + "/changes?before=invalid").status_code == 404
    new = client.post("/api/rooms", json={"name": "同一人的其他群"}).json()["id"]
    another = f"/api/rooms/{new}"
    assert client.get(another + "/changes").json() == {"items": [], "more": False}
    other = another + "/changes/" + newest["id"]
    assert client.get(other).status_code == client.get(other + "/backup").status_code == 404
    assert client.post(other + "/rollback").status_code == 404
    client.delete(group.url + f"/members/{group.ids[member]}").raise_for_status()
    group.undo(newest)
    assert (group.root / "note.txt").read_text() == f"edit {PAGE_SIZE - 2} 🗂"


def test_partial_directory_failure_leaves_no_empty_traces(group, monkeypatch):
    member = group.add("auto")
    real = os.mkdir

    def interrupted(name, *args, **kwargs):
        if name == "failed-child":
            raise PermissionError("denied")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", interrupted)
    group.tool(member, "write_file", "nested/failed-child/hello.txt", content="hi", ok=False)
    assert not (group.root / "nested").exists()
    (item,) = group.history()
    assert item["status"] == "failed"
    group.undo(item, 409)


def test_transient_receipt_failure_never_repeats_disk_write(group, monkeypatch):
    member = group.add("auto")
    real = api.store.execute
    attempts = []

    async def fail_once(sql, *args):
        if sql.startswith("UPDATE swarm_changes SET status="):
            attempts.append(1)
            if len(attempts) == 1:
                raise OSError("connection dropped")
        return await real(sql, *args)

    monkeypatch.setattr(api.store, "execute", fail_once)
    group.tool(member, "write_file", "once.txt", content="single publication")
    (item,) = group.history()
    assert item["status"] == "applied" and len(attempts) == 2
    group.undo(item)
    assert not (group.root / "once.txt").exists()


def test_corrupted_draft_cannot_replace_file_without_valid_backup(tmp_path):
    path = tmp_path / "note.txt"
    path.write_text("original")
    draft = workspace.proposal(workspace.identify(str(tmp_path)), "note.txt", "new")
    draft["before"] = "damaged data"
    with pytest.raises(ValueError, match="备份"):
        workspace.install(draft)
    assert path.read_text() == "original"


def test_empty_old_file_backup_is_not_treated_as_creation(group):
    who = group.add("auto")
    file = group.root / "empty.txt"
    file.touch()
    group.tool(who, "read_file", file.name)
    group.tool(who, "write_file", file.name, content="first")
    (item,) = group.history()
    response = group.client.get(group.detail(item) + "/backup")
    assert response.status_code == 200 and response.content == b""
    group.undo(item)
    assert file.read_bytes() == b""


def test_damaged_backup_cannot_turn_a_restore_into_a_delete(tmp_path):
    file = tmp_path / "source.txt"
    file.write_text("first")
    draft = workspace.proposal(workspace.identify(str(tmp_path)), file.name, "newer")
    receipt = workspace.install(draft)
    with pytest.raises(ValueError, match="备份"):
        workspace.restore(draft | {"before": None}, receipt)
    assert file.read_text() == "newer"


def test_disabled_or_expired_write_cannot_publish_after_waiting_for_lock(group):
    group.add("auto")
    group.start()

    async def expire():
        future = asyncio.get_running_loop().create_future()
        row = group.job.rows[1]
        started = asyncio.Event()
        group.job.send = lambda *_: started.set()
        async with api.store.change_lock:
            task = asyncio.create_task(
                group.job.tools.consume(
                    row,
                    dict(
                        reply=future,
                        tool="swarm_write_file",
                        turnId="t",
                        callId="a",
                        arguments={"content": "too late", "path": "late.txt"},
                    ),
                )
            )
            await asyncio.wait_for(started.wait(), 2)
            future.cancel()
        await task

    group.client.portal.call(expire)
    assert not (group.root / "late.txt").exists()
