"""Regressions matching the project group's read failures, using disposable rooms."""

from functools import partial

import pytest

from swarm import api, text_windows, workspace
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_workspace_writes import group as group


@pytest.mark.parametrize(
    "content,count", [("汉字\n尾\n", 2), ("汉字\n尾", 2), ("", 0), ("\n", 1), ("一\n\n二\n", 3)]
)
def test_end_line_error_points_to_real_range(monkeypatch, tmp_path, content, count):
    monkeypatch.setattr(text_windows, "BLOCK", 1)
    project = workspace.identify(str(tmp_path))
    (tmp_path / "x").write_text(content)
    with pytest.raises(ValueError, match=f"共 {count} 行"):
        text_windows.read(project, "x", start_line=100, end_line=107)
    if count:
        assert "末尾" in text_windows.read(project, "x", start_line=1, end_line=100).detail
    with pytest.raises(ValueError, match=f"共 {len(content)} 字"):
        text_windows.read(project, "x", offset=99)


def test_missing_offset_safe_decimal_arguments_and_unknown_fields(group):
    who = group.add("auto")
    (group.root / "a.txt").write_text("开始\n结束\n")
    group.start()

    def call(tool, **args):
        return group.client.portal.call(partial(group.call, who, tool, path="a.txt", **args))

    assert call("read_file")[0] == "开始\n结束\n"
    assert call("read_file", offset="3")[0] == "结束\n"
    assert "结束" in call("search_file", query="结束")[0]
    assert "结束" in call("read_lines", start_line="2", end_line="2")[0]
    for bad in (False, 3.14, "2.1", "2+1", "-1", "1" * 1000):
        msg, _, ok = call("read_file", offset=bad)
        assert not ok and "offset" in msg
    assert not call("read_file", extra="x")[2]
    assert not call("write_file", content="非法", offset="0")[2]
    assert (group.root / "a.txt").read_text() == "开始\n结束\n"


def test_expired_draft_is_not_reported_as_a_written_file(group):
    author = group.add("propose", "研发")
    reader = group.add("read", "产品")
    group.add("none", "顾问")
    name = "swarm/recovery.py"
    group.tool(author, "propose_file", name, content="PRIVATE_DRAFT")
    assert "待审批" in group.tool(reader, "read_file", name, ok=False)
    group.client.portal.call(
        api.store.execute, "UPDATE swarm_actions SET status='expired' WHERE room=%s", (group.room,)
    )
    group.start()
    error = group.tool(reader, "read_file", name, ok=False)
    assert "已过期" in error and "未写入" in error
    assert "PRIVATE_DRAFT" not in error and "PRIVATE_DRAFT" not in str(group.job.rows)
    notes = group.job.project_notes
    assert name in notes and "已过期" in notes and "PRIVATE_DRAFT" not in notes
    assert str(group.root) not in notes
    assert "已过期" not in group.tool(reader, "read_file", "recovery.py", ok=False)
    other = group.root.parent / "another"
    other.mkdir()
    group.bind(other)
    assert "已过期" not in group.tool(reader, "read_file", name, ok=False)
