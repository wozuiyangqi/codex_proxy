"""Verified edits anchored to observed line fragments, with private copy-on-write backups."""

import ctypes
import errno
import hashlib
import os
import re
import secrets
import sys
from contextlib import contextmanager, suppress

from . import text_windows as windows
from . import workspace
from .workspace import Conflict

MAX_EDITS = 32
MAX_DELTA = 128 * 1024


def validate(edits):
    if not isinstance(edits, list) or not 1 <= len(edits) <= MAX_EDITS:
        raise ValueError("一次局部修改需要 1–32 个片段")
    size = 0
    for change in edits:
        if (
            not isinstance(change, dict)
            or change.keys() != {"line", "old_text", "new_text"}
            or type(change["line"]) is not int
            or change["line"] < 1
            or not isinstance(change["old_text"], str)
            or not change["old_text"]
            or not isinstance(change["new_text"], str)
        ):
            raise ValueError("每处需提供从 1 开始的行号、非空原片段和替换文本")
        old, new = change["old_text"], change["new_text"]
        if "\0" in old or "\0" in new or old == new:
            raise ValueError("片段必须是有变化的 UTF-8 文本，不能包含空字节")
        size += len(old.encode()) + len(new.encode())
    if size > MAX_DELTA:
        raise ValueError("单次新旧片段合计最多 128 KiB，请拆分修改")


def line_positions(handle, edits, expected):
    """Index just the requested line starts, independent of the number of lines in the file."""
    starts = {1: 0}
    wanted = {item["line"] + n for item in edits for n in (0, 1)}

    def index(text, chars, byte, first, breaks):
        targets = sorted(n for n in wanted if first < n <= first + breaks)
        if not targets:
            return
        raw = text.encode()
        pos = 0
        current = first
        for number in targets:
            while current < number:
                pos = raw.index(b"\n", pos) + 1
                current += 1
            starts[number] = byte + pos

    version, _ = windows.scan(handle, index)
    workspace.assert_version(version, expected)
    return starts


def locate(handle, start, end, size, needle, number):
    """Match a literal beginning on the specified line, even across block boundaries."""
    match = None
    tail = b""
    pos = start
    for block in windows.blocks(handle, start, min(size, end + len(needle) - 1)):
        text = tail + block
        offset = text.find(needle)
        if offset >= 0:
            if match is not None or text.find(needle, offset + 1) >= 0:
                raise Conflict(f"第 {number} 行有多处相同原文，请补充上下文后再改")
            match = pos - len(tail) + offset
        tail = text[-(len(needle) - 1) :] if len(needle) > 1 else b""
        pos += len(block)
    if match is None:
        raise Conflict(f"第 {number} 行与原文不匹配，请重新定位目标片段")
    return match


def observed(spans, start, end):
    for a, b in sorted(spans):
        if a > start:
            return False
        start = max(start, b)
        if start >= end:
            return True
    return False


def prepare_edit(handle, item, positions, size, spans):
    line = item["line"]
    if line not in positions or positions[line] >= size:
        raise Conflict(f"找不到第 {line} 行，请重新读取")
    start = positions[line]
    end = positions.get(line + 1, size)
    old, new = item["old_text"], item["new_text"]
    if line + 1 in positions:
        eol = os.pread(handle, 2, max(0, end - 2))
    else:
        eol = (
            os.pread(handle, min(8192, start), max(0, start - 8192)).rsplit(b"\n", 1)[0][-1:]
            + b"\n"
        )
    if eol == b"\r\n":
        if "\r\n" not in old:
            old = old.replace("\n", "\r\n")
        new = new.replace("\r\n", "\n").replace("\n", "\r\n")
    if old == new:
        raise ValueError("片段没有变化")
    needle = old.encode()
    pos = locate(handle, start, end, size, needle, line)
    if not observed(spans, pos, pos + len(needle)):
        raise ValueError(f"当前成员尚未读取第 {line} 行的完整目标片段，请先按行读取")
    if pos == 0 and old.startswith("\ufeff") and not new.startswith("\ufeff"):
        raise ValueError("请保留文件开头的 UTF-8 BOM")
    return dict(line=line, start=pos, old_text=old, new_text=new)


def preview(edits):
    parts = []
    delta = 0
    for item in edits:
        line = item["line"]
        old, new = item["old_text"], item["new_text"]
        parts.append(f"@@ -{line} +{line + delta} @@")
        for mark, fragment in (("-", old), ("+", new)):
            if fragment:
                parts.extend(mark + t for t in fragment.replace("\r\n", "\n").split("\n"))
        delta += new.count("\n") - old.count("\n")
    return "\n".join(parts)


def expected_result(handle, size, parts):
    """Compute the intended result independently of the staged writes, in bounded blocks."""
    position = total = 0
    after = size
    digest = hashlib.sha256()
    for part in parts:
        if part["start"] < position:
            raise Conflict("多个片段重叠，请合并为一处修改")
        for block in windows.blocks(handle, position, part["start"]):
            digest.update(block)
        old_size = len(part["old_text"].encode())
        new = part["new_text"].encode()
        digest.update(new)
        after += len(new) - old_size
        total += old_size + len(new)
        position = part["start"] + old_size
    if total > MAX_DELTA or after > windows.MAX_BYTES:
        raise ValueError("写入后不得超过 256 MiB，新旧片段合计不得超过 128 KiB")
    for block in windows.blocks(handle, position, size):
        digest.update(block)
    return after, digest.hexdigest()


def plan(project, path, edits, expected, spans):
    workspace.writable(path)
    validate(edits)
    if not expected or not spans:
        raise ValueError("请先搜索或读取当前版本的目标片段，再提交局部修改")
    folder, _, name = path.rpartition("/")
    lineage = []
    try:
        with (
            workspace.directory(project, folder, lineage=lineage) as parent,
            windows.opened(parent, name) as handle,
        ):
            size = os.fstat(handle).st_size
            positions = line_positions(handle, edits, expected)
            parts = [prepare_edit(handle, item, positions, size, spans) for item in edits]
            parts.sort(key=lambda item: item["start"])
            after, result_hash = expected_result(handle, size, parts)
    except FileNotFoundError as exc:
        raise Conflict("写入冲突，原文件已被移走") from exc
    if result_hash == expected["hash"]:
        raise ValueError("文件无变化")
    return dict(
        kind="patch",
        project=project,
        path=path,
        version=expected,
        base=expected["hash"],
        lineage=lineage,
        edits=parts,
        size_before=size,
        size_after=after,
        result_hash=result_hash,
        preview=preview(parts),
    )


@contextmanager
def vault(private, create=False):
    parent = os.open(private, workspace.DIR)
    try:
        for part in ("backups", "workspace"):
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=parent)
            child = os.open(part, workspace.DIR, dir_fd=parent)
            os.close(parent)
            parent = child
        yield parent
    finally:
        os.close(parent)


def clone(source, folder, name):
    """Use a macOS file-descriptor clone. Never resolve the original by a second pathname."""
    if sys.platform != "darwin":
        return False
    fn = ctypes.CDLL(None, use_errno=True).fclonefileat
    fn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    if fn(source, folder, os.fsencode(name), 0) == 0:
        return True
    error = ctypes.get_errno()
    if error in (errno.ENOTSUP, errno.EXDEV, errno.ENOSYS, errno.EINVAL):
        return False
    raise OSError(error, os.strerror(error))


def write_at(handle, pos, data):
    while data:
        count = os.pwrite(handle, data, pos)
        if count <= 0:
            raise OSError("short project write")
        pos += count
        data = data[count:]


def copy_range(source, destination, start, end, output):
    for block in windows.blocks(source, start, end):
        write_at(destination, output, block)
        output += len(block)


def write_changes(handle, offset, old, new):
    """Skip identical bytes in the model's context on an unshifted clone."""
    begin = 0
    for i, (before, after) in enumerate(zip(old, new, strict=False)):
        if before == after:
            if begin < i:
                write_at(handle, offset + begin, new[begin:i])
            begin = i + 1
    if begin < len(new):
        write_at(handle, offset + begin, new[begin:])


@contextmanager
def staged(source, folder):
    """Yield an unpublished private clone or a new empty file on non-cloning volumes."""
    tmp = ".swarm-" + secrets.token_hex(16)
    cloned = clone(source, folder, tmp)
    if not cloned:
        handle = os.open(
            tmp, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=folder
        )
    try:
        if cloned:
            with windows.opened(folder, tmp) as reader:
                os.fchmod(reader, 0o600)
            handle = os.open(tmp, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        try:
            windows.check_file(os.fstat(handle))
            yield tmp, handle, cloned
        finally:
            os.close(handle)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=folder)


def safe_key(key):
    if not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError("备份编号无效")
    return key


def backup(private, key, action):
    """Save an independent immutable snapshot before any modification of the user's file."""
    safe_key(key)
    path = workspace.writable(action["path"])
    folder, _, name = path.rpartition("/")
    try:
        with (
            workspace.directory(action["project"], folder, expected=action["lineage"]) as parent,
            windows.opened(parent, name) as source,
            vault(private, True) as dest,
        ):
            workspace.assert_version(windows.scan(source)[0], action["version"])
            with staged(source, dest) as (tmp, handle, cloned):
                if not cloned:
                    copy_range(source, handle, 0, action["size_before"], 0)
                os.fsync(handle)
                if windows.scan(handle)[0]["hash"] != action["base"]:
                    raise Conflict("备份校验冲突，文件已变化，未写入")
                os.link(tmp, key, src_dir_fd=dest, dst_dir_fd=dest, follow_symlinks=False)
    except FileNotFoundError as exc:
        raise Conflict("备份冲突，原文件或目录已移走") from exc
    except OSError as exc:
        raise ValueError("无法保存项目备份，请检查本机数据目录和剩余空间") from exc


def open_backup(private, key, action):
    with vault(private) as folder:
        fd = os.open(safe_key(key), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    try:
        if (
            not action.get("version")
            or action["base"] != action["version"]["hash"]
            or os.fstat(fd).st_size != action["size_before"]
            or windows.scan(fd)[0]["hash"] != action["base"]
        ):
            raise ValueError("原文件备份已损坏")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def update(source, dest, cloned, action):
    """Do not rewrite unshifted bytes of a clone. Offsets always refer to the unchanged source."""
    before, after = action["size_before"], action["size_after"]
    read_pos = write_pos = 0
    for part in action["edits"]:
        offset = part["start"]
        old, new = part["old_text"].encode(), part["new_text"].encode()
        if (
            offset < read_pos
            or offset + len(old) > before
            or windows.read_exact(source, offset, len(old)) != old
        ):
            raise Conflict("修改片段与已备份的原文不一致")
        if not cloned or read_pos != write_pos:
            copy_range(source, dest, read_pos, offset, write_pos)
        write_pos += offset - read_pos
        if cloned and write_pos == offset:
            write_changes(dest, write_pos, old, new)
        elif new:
            write_at(dest, write_pos, new)
        write_pos += len(new)
        read_pos = offset + len(old)
    if write_pos + before - read_pos != after or after > windows.MAX_BYTES:
        raise ValueError("修改后的长度不符合预期")
    if not cloned or read_pos != write_pos:
        copy_range(source, dest, read_pos, before, write_pos)
    if os.fstat(dest).st_size != after:
        os.ftruncate(dest, after)


def publish(private, key, action, current, *, undo=False, active=None):
    """Publish the staged inode only after final verification of the live path and snapshot."""
    project, path = action["project"], workspace.writable(action["path"])
    folder, _, name = path.rpartition("/")
    try:
        original = open_backup(private, key, action)
    except (ValueError, OSError) as exc:
        raise ValueError("原文件备份缺失或校验失败，未操作项目") from exc
    with (
        original,
        workspace.locked(project),
        workspace.directory(project, folder, expected=action["lineage"]) as parent,
        staged(original.fileno(), parent) as (tmp, handle, cloned),
    ):
        if not undo:
            update(original.fileno(), handle, cloned, action)
        elif not cloned:
            copy_range(original.fileno(), handle, 0, action["size_before"], 0)
        os.fchmod(handle, action["version"]["mode"] & 0o777)
        os.fsync(handle)
        version, _ = windows.scan(handle)
        if version["hash"] != (action["base"] if undo else action["result_hash"]):
            raise ValueError("文件内容校验失败，已保留当前版本")
        try:
            with windows.opened(parent, name) as source:
                workspace.assert_version(windows.scan(source)[0], current)
                workspace.verify_parent(project, folder, parent)
                for checked, entry in ((current, name), (version, tmp)):
                    seen = os.stat(entry, dir_fd=parent, follow_symlinks=False)
                    if seen.st_nlink != 1 or any(
                        value != checked[k] for k, value in workspace.revision(seen).items()
                    ):
                        raise Conflict("写入冲突，目标被替换")
                if active is not None and not active():
                    raise ValueError("成员已停止，未写入")
                os.replace(tmp, name, src_dir_fd=parent, dst_dir_fd=parent)
        except FileNotFoundError as exc:
            raise Conflict("写入冲突，原文件已移走") from exc
    return {"version": version, "made": [], "cloned": cloned}
