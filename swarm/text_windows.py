"""Bounded UTF-8 reads for normal and large project files. Never load an entire large file."""

import codecs
import hashlib
import json
import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import workspace
from .files import relative

MAX_BYTES = 256 * 1024 * 1024
BLOCK = 256 * 1024
PAGE = 18000
MAX_HITS = 20


def check_file(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("只能使用普通文件，不允许符号链接或多重硬链接")
    if info.st_size > MAX_BYTES:
        raise ValueError("项目文件超过 256 MiB 的局部编辑上限")


@contextmanager
def opened(folder, name):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    try:
        check_file(os.fstat(handle))
        yield handle
    finally:
        os.close(handle)


def read_exact(handle, start, length):
    data = os.pread(handle, length, start)
    if len(data) != length:
        raise workspace.Conflict("读取冲突，文件大小已变化，请重新读取")
    return data


def blocks(handle, start, end):
    while start < end:
        data = read_exact(handle, start, min(BLOCK, end - start))
        yield data
        start += len(data)


def scan(handle, visit=None):
    """Return the same revision as workspace.read_at, validating even undisplayed bytes."""
    info = os.fstat(handle)
    check_file(info)
    sha = hashlib.sha256()
    decoder = codecs.getincrementaldecoder("utf-8")()
    chars, consumed, line = 0, 0, 1
    for raw in blocks(handle, 0, info.st_size):
        if b"\0" in raw:
            raise ValueError("不支持二进制项目文件")
        sha.update(raw)
        byte = consumed - len(decoder.getstate()[0])
        consumed += len(raw)
        chunk = decoder.decode(raw)
        if visit:
            breaks = chunk.count("\n")
            visit(chunk, chars, byte, line, breaks)
            line += breaks
        chars += len(chunk)
    decoder.decode(b"", final=True)
    end = os.fstat(handle)
    if (
        workspace.revision(info) != workspace.revision(end)
        or end.st_size != info.st_size
        or end.st_nlink != 1
    ):
        raise workspace.Conflict("读取冲突，文件正在变化，请稍后重试")
    return workspace.revision(info) | {"hash": sha.hexdigest()}, chars


@dataclass
class Reading:
    text: str
    detail: str
    version: dict
    spans: list[tuple[int, int]] = field(default_factory=list)
    next_offset: int = 0


def after_breaks(chunk, number):
    if number <= 0:
        return 0
    return len(chunk) - len(chunk.split("\n", number)[-1])


def read(project, path, *, offset=0, start_line=None, end_line=None):
    relative(path, project=True)
    by_line = start_line is not None
    if by_line and (not 1 <= start_line <= end_line or end_line - start_line >= 300):
        raise ValueError("行号从 1 开始，单次最多读取 300 行")
    if offset < 0:
        raise ValueError("起始位置无效")
    parts = []
    remaining = PAGE
    begin = None
    first_byte = 0
    last_line = 0
    total_lines = 0

    def collect(chunk, chars, byte, line, breaks):
        nonlocal remaining, begin, first_byte, last_line, total_lines
        if chunk:
            total_lines = line + breaks - int(chunk.endswith("\n"))
        if not remaining:
            return
        if by_line:
            if line + breaks < start_line or line > end_line:
                return
            start = after_breaks(chunk, start_line - line)
            stop = (
                after_breaks(chunk, end_line - line + 1) if line + breaks > end_line else len(chunk)
            )
        else:
            start, stop = max(0, offset - chars), len(chunk)
        part = chunk[start : min(stop, start + remaining)]
        if not part:
            return
        if begin is None:
            begin = chars + start
            first_byte = byte + len(chunk[:start].encode())
        parts.append(part)
        last_line = line + chunk[:start].count("\n") + part.count("\n") - int(part.endswith("\n"))
        remaining -= len(part)

    folder, _, name = path.rpartition("/")
    with workspace.directory(project, folder) as parent, opened(parent, name) as handle:
        version, total = scan(handle, collect)
    if not by_line and offset > total:
        raise ValueError(f"起始位置无效，文件共 {total} 字，可从 offset=0 重新读取")
    if by_line and begin is None:
        raise ValueError(f"请求的行不存在，文件共 {total_lines} 行，已到末尾")
    raw = "".join(parts)
    end = (begin or 0) + len(raw)
    spans = [(first_byte, first_byte + len(raw.encode()))] if raw else []
    if by_line:
        text = "\n".join(
            f"{n} | {value.rstrip(chr(13))}"
            for n, value in enumerate(raw.removesuffix("\n").split("\n"), start_line)
        )
        detail = f"第 {start_line}–{last_line} 行"
        if end == total and end_line > last_line:
            detail += f" · 已到末尾，共 {total_lines} 行"
            text += f"\n[已到末尾，共 {total_lines} 行]"
        if remaining == 0 and end < total and (last_line < end_line or not raw.endswith("\n")):
            text += f"\n[已截取 18000 字，继续用 swarm_read_file，offset={end}]"
        return Reading(text, detail, version, spans)
    next_offset = end if end < total else 0
    note = f"\n[还有内容，下一次 offset={end}]" if next_offset else ""
    return Reading(raw + note, f"已读取 {len(raw)} / {total} 字", version, spans, next_offset)


def search(project, path, query, start_line=1):
    relative(path, project=True)
    if not 1 <= len(query) <= 512 or any(c in query for c in "\r\n\x00") or start_line < 1:
        raise ValueError("请输入 1–512 个字符的单行搜索词，起始行从 1 开始")
    hits, spans = [], []
    tail = ""

    def collect(chunk, chars, byte, line, breaks):
        nonlocal tail
        if len(hits) == MAX_HITS:
            return
        if line + breaks < start_line:
            return
        text = tail + chunk
        # Include matches split across UTF-8 blocks without reporting earlier ones twice.
        start = max(0, len(tail) - len(query) + 1)
        if line < start_line:
            start = len(tail) + after_breaks(chunk, start_line - line)
        first_line = line - tail.count("\n")
        first_byte = byte - len(tail.encode())
        while len(hits) < MAX_HITS:
            found = text.find(query, start)
            if found < 0:
                break
            left = max(text.rfind("\n", 0, found) + 1, found - 140)
            right = min(len(text), found + len(query) + 140)
            newline = text.find("\n", found, right)
            if newline >= 0:
                right = newline
            snippet = text[left:right].removesuffix("\r")
            line_no = first_line + text.count("\n", 0, found)
            hits.append(dict(line=line_no, offset=chars - len(tail) + left, text=snippet))
            pos = first_byte + len(text[:left].encode())
            spans.append((pos, pos + len(snippet.encode())))
            start = found + len(query)
        tail = text[-(len(query) + 140) :]

    folder, _, name = path.rpartition("/")
    with workspace.directory(project, folder) as parent, opened(parent, name) as handle:
        version, _ = scan(handle, collect)
    text = json.dumps(hits, ensure_ascii=False, separators=(",", ":"))
    if len(hits) == MAX_HITS:
        text += "\n[仅前 20 项，请缩小搜索范围或增大 start_line]"
    return Reading(text, f"返回 {len(hits)} 处匹配", version, spans)
