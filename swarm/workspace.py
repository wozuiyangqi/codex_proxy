"""Explicit project grants, descriptor-relative reads and reversible changes."""

import difflib
import errno
import fcntl
import hashlib
import json
import os
import secrets
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from .files import relative

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_SOURCE = 512 * 1024
TESTS = {
    "unittest": "python3 -m unittest discover",
    "node": "node --test",
    "compileall": "python3 -m compileall -q .",
}


def identify(path):
    if not path or not Path(path).expanduser().is_absolute():
        raise ValueError("请选择项目目录或输入绝对路径")
    raw = Path(path).expanduser()
    if raw.is_symlink() or ".." in raw.parts:
        raise ValueError("请选择真实目录")
    root = raw.resolve(strict=True)
    if (
        not root.is_dir()
        or len(root.parts) < 3
        or root in {Path.home(), Path("/private/tmp"), Path("/Users/Shared")}
        or any(p.startswith(".") for p in root.parts[1:])
        or root.parts[1]
        in {"System", "Applications", "Library", "usr", "bin", "sbin", "dev", "etc", "opt"}
        or str(root).startswith(("/private/etc/", "/private/var/db/"))
    ):
        raise ValueError("请选择具体项目，不能授权系统、用户主目录或隐藏目录")
    info = root.stat()
    return dict(path=str(root), dev=info.st_dev, ino=info.st_ino)


@contextmanager
def directory(project, relative_path="", *, missing=None, made=None, lineage=None, expected=()):
    """Walk real directories by handle. Planning never creates anything."""
    if relative_path:
        relative(relative_path, project=True)
    fd = os.open(project["path"], DIR)
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != (project["dev"], project["ino"]):
            raise Conflict("项目已移动或被替换，请重新绑定")
        parts = relative_path.split("/") if relative_path else []
        for i, part in enumerate(parts):
            path = "/".join(parts[: i + 1])
            try:
                new = os.open(part, DIR, dir_fd=fd)
            except FileNotFoundError as exc:
                if i < len(expected):
                    raise Conflict("写入冲突，原父目录已移走") from exc
                if missing is not None:
                    missing.extend("/".join(parts[: j + 1]) for j in range(i, len(parts)))
                    yield None
                    return
                if made is None:
                    raise
                os.mkdir(part, mode=0o700, dir_fd=fd)
                new = os.open(part, DIR, dir_fd=fd)
                made.append(dict(path=path, identity=identity(os.fstat(new))))
            os.close(fd)
            fd = new
            if lineage is not None:
                lineage.append(identity(os.fstat(fd)))
            if i < len(expected) and identity(os.fstat(fd)) != expected[i]:
                raise Conflict("写入冲突，父目录已被替换")
        yield fd
    finally:
        os.close(fd)


def verify(project):
    with directory(project):
        pass


def listing(project, path=""):
    path = "" if path == "." else path
    entries = []
    with directory(project, path) as fd:
        with os.scandir(fd) as scan:
            for entry in scan:
                try:
                    relative(entry.name, project=True)
                    if entry.is_dir(follow_symlinks=False):
                        entries.append(entry.name + "/")
                    elif (
                        entry.is_file(follow_symlinks=False)
                        and entry.stat(follow_symlinks=False).st_nlink == 1
                    ):
                        entries.append(entry.name)
                except ValueError, OSError:
                    continue
                if len(entries) > 300:
                    break
    return sorted(entries)


class Conflict(ValueError):
    """A different writer or a changed project invalidated this operation."""


ANY_VERSION = object()


def identity(info):
    return [info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", 0)]


def revision(info):
    return dict(
        file=identity(info), modified=info.st_mtime_ns, mode=stat.S_IMODE(info.st_mode) & 0o777
    )


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def read_at(fd, name):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, "rb") as fp:
        info = os.fstat(fp.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("仅支持普通文本文件，不允许多重硬链接")
        if info.st_size > MAX_SOURCE:
            raise ValueError(
                "文件过大，无法整份加载，请使用 swarm_patch_file 或 swarm_propose_patch 局部修改"
            )
        raw = fp.read(MAX_SOURCE + 1)
        if b"\0" in raw or len(raw) > MAX_SOURCE:
            raise ValueError("不支持二进制或过大的项目文件")
        end = os.fstat(fp.fileno())
        if revision(info) != revision(end) or end.st_nlink != 1 or len(raw) != end.st_size:
            raise Conflict("读取冲突，文件正在变化，请稍后重试")
        text = raw.decode("utf-8")
        return text, revision(info) | {"hash": digest(text)}


def snapshot(project, path):
    relative(path, project=True)
    folder, _, name = path.rpartition("/")
    with directory(project, folder) as fd:
        return read_at(fd, name)


def read(project, path):
    return snapshot(project, path)[0]


def writable(path):
    relative(path, project=True)
    for part in path.split("/"):
        if part.casefold() in {"makefile.local", "config.toml"} or part.lower().endswith(
            (".app", ".command", ".dylib", ".so", ".plist", ".exe")
        ):
            raise ValueError("此路径不允许修改")
    return path


def check_text(text):
    if not isinstance(text, str) or len(text.encode()) > 128 * 1024 or "\x00" in text:
        raise ValueError("整文件写入限 128 KiB 的 UTF-8 文本，请将已有文件的修改拆成局部片段")


def assert_version(current, expected):
    if expected is ANY_VERSION or current == expected:
        return
    if expected is None:
        raise Conflict("写入冲突，目标文件已存在，请先读取文件，再依据其最新内容修改")
    raise Conflict("写入冲突，文件已被修改、替换或移走。已保留当前版本，请在下一轮重新读取")


def proposal(project, path, text, expected=ANY_VERSION):
    writable(path)
    check_text(text)
    folder, _, name = path.rpartition("/")
    parents, lineage = [], []
    old = version = None
    with directory(project, folder, missing=parents, lineage=lineage) as fd:
        if fd is not None:
            with suppress(FileNotFoundError):
                old, version = read_at(fd, name)
    assert_version(version, expected)
    if text == old:
        raise ValueError("文件无变化")
    if old and len(old.encode()) > 128 * 1024:
        raise ValueError(
            "原文件过大，整文件替换限 128 KiB，请使用 swarm_patch_file 或 swarm_propose_patch 局部修改"
        )
    patch = "\n".join(
        difflib.unified_diff((old or "").splitlines(), text.splitlines(), path, path, lineterm="")
    )
    return dict(
        kind="write",
        project=project,
        path=path,
        parents=parents,
        lineage=lineage,
        base=version["hash"] if version else None,
        version=version,
        before=old,
        content=text,
        preview=patch or "仅改变了换行符或创建空文件",
    )


def new_directory(project, path):
    writable(path)
    parents, lineage = [], []
    with directory(project, path, missing=parents, lineage=lineage):
        if not parents:
            raise Conflict("创建冲突，目录已存在，无需重复创建")
    return dict(
        kind="mkdir",
        project=project,
        path=path,
        parents=parents,
        lineage=lineage,
        preview="创建目录\n" + "\n".join(parents),
    )


@contextmanager
def locked(project):
    # Web and desktop installations may point at the same directory.
    with directory(project) as root:
        try:
            fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Conflict("项目写入冲突，另一项操作尚未完成，请稍后重试") from exc
        yield


def verify_parent(project, folder, fd):
    with directory(project, folder) as current:
        if not os.path.samestat(os.fstat(fd), os.fstat(current)):
            raise Conflict("写入冲突，父目录已被替换")


def replace_at(project, path, fd, text, mode, expected):
    check_text(text)
    folder, _, name = path.rpartition("/")
    tmp = ".swarm-" + secrets.token_hex(12)
    handle = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, "wb") as fp:
            fp.write(text.encode())
            fp.flush()
            os.fchmod(fp.fileno(), mode & 0o777)
            os.fsync(fp.fileno())
            version = revision(os.fstat(fp.fileno())) | {"hash": digest(text)}
        verify_parent(project, folder, fd)
        if expected is None:
            try:
                os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except FileExistsError as exc:
                raise Conflict("创建冲突，文件已存在，未覆盖") from exc
        else:
            try:
                assert_version(read_at(fd, name)[1], expected)
            except FileNotFoundError as exc:
                raise Conflict("写入冲突，原文件已被移走") from exc
            os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
        return version
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=fd)


def remove_empty(project, entry):
    folder, _, name = entry["path"].rpartition("/")
    with directory(project, folder) as parent:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or identity(info) != entry["identity"]:
            raise Conflict("回滚冲突，目录已被替换")
        try:
            os.rmdir(name, dir_fd=parent)
        except OSError as exc:
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                raise Conflict("回滚冲突，目录中有其他内容，已全部保留") from exc
            raise


def clean_parents(project, made):
    for entry in reversed(made):
        try:
            remove_empty(project, entry)
        except OSError, ValueError:
            # An ancestor now in use belongs to the user, even if we created it.
            break


def validate_backup(action):
    if action["kind"] == "mkdir":
        return
    original, version, base = action["before"], action["version"], action["base"]
    if original is None and version is None and base is None:
        return
    if (
        not isinstance(original, str)
        or not version
        or version.get("hash") != base
        or digest(original) != base
    ):
        raise ValueError("备份校验未通过，已取消操作")


def install(action):
    """Install a prepared change, returning the exact objects eligible for undo."""
    validate_backup(action)
    project, path = action["project"], writable(action["path"])
    mkdir = action["kind"] == "mkdir"
    folder = path if mkdir else path.rpartition("/")[0]
    made = []
    version = None
    with locked(project):
        try:
            with directory(project, folder, made=made, expected=action["lineage"]) as fd:
                verify_parent(project, folder, fd)
                if mkdir:
                    if not made or made[-1]["path"] != path:
                        raise Conflict("创建冲突，目标目录已存在")
                else:
                    before = action["version"]
                    mode = before["mode"] if before else 0o600
                    version = replace_at(project, path, fd, action["content"], mode, before)
        except BaseException:
            clean_parents(project, made)
            raise
    return {"made": made, "version": version}


def apply_change(action):
    install(action)
    return "已写入 " + action["path"]


def restore(action, receipt):
    validate_backup(action)
    project, path = action["project"], writable(action["path"])
    made = receipt["made"]
    with locked(project):
        if action["kind"] == "mkdir":
            remove_empty(project, made[-1])
            clean_parents(project, made[:-1])
            return None
        folder, _, name = path.rpartition("/")
        with directory(project, folder) as fd:
            current = receipt["version"]
            if action["before"] is not None:
                return replace_at(
                    project, path, fd, action["before"], action["version"]["mode"], current
                )
            verify_parent(project, folder, fd)
            assert_version(read_at(fd, name)[1], current)
            os.unlink(name, dir_fd=fd)
        clean_parents(project, made)
        return None


def check_running(stop):
    if stop is not None and stop.is_set():
        raise ValueError("隔离检查已停止")


def copy_for_test(project, destination, stop=None):
    # A test only sees text files the workspace reader can access.
    folders = [""]
    count = total = 0
    while folders:
        folder = folders.pop()
        entries = listing(project, folder)
        if len(entries) > 300:
            raise ValueError("项目过大，请选择较小的测试目录")
        for entry in entries:
            check_running(stop)
            count += 1
            if count > 1500:
                raise ValueError("项目超过 1500 项，请选择较小的目录")
            path = (folder + "/" if folder else "") + entry.rstrip("/")
            dest = destination / path
            if entry.endswith("/"):
                dest.mkdir()
                folders.append(path)
                continue
            try:
                data = read(project, path).encode()
            except ValueError, OSError:
                continue
            total += len(data)
            if total > 16 * 1024 * 1024:
                raise ValueError("项目超过 16 MiB")
            dest.write_bytes(data)


def run_test(action, stop=None):
    runner = action["runner"]
    if runner not in TESTS or not Path("/usr/bin/sandbox-exec").is_file():
        raise ValueError("此环境没有可用的隔离测试工具")
    tool, *args = TESTS[runner].split()
    if runner in ("unittest", "compileall"):
        program = sys.executable
        args = ["-I", "-B", "-S", *args]
    else:
        program = shutil.which(tool)
    if not program:
        raise ValueError(f"未安装 {tool}")
    with tempfile.TemporaryDirectory(prefix="swarm-test-") as temp:
        dest = Path(temp).resolve()
        copy_for_test(action["project"], dest, stop)
        check_running(stop)
        # No external network, login environment, shell text or writes to the source tree.
        roots = [
            "/System",
            "/usr",
            "/bin",
            "/Library/Developer",
            "/Applications/Xcode.app/Contents/Developer",
            "/opt/homebrew/Cellar",
            "/opt/homebrew/opt",
            "/opt/homebrew/lib",
            "/opt/homebrew/bin",
            "/opt/homebrew/etc/openssl@3/openssl.cnf",
            str(Path(sys.prefix).resolve()),
            "/private/var/db/dyld",
            "/private/var/db/xcode_select_link",
            "/dev",
            "/private/etc/localtime",
            "/Library/Apple",
        ]
        profile = (
            """(version 1)
(deny default)
(import "dyld-support.sb")
(allow process-exec process-fork sysctl-read file-read-metadata)
(allow file-read* file-map-executable """
            + " ".join("(subpath " + json.dumps(p, ensure_ascii=False) + ")" for p in roots)
            + """)
(allow file-read* file-write* (subpath """
            + json.dumps(str(dest), ensure_ascii=False)
            + """) (literal "/dev/null"))
(deny network*)"""
        )
        env = {
            "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
            "HOME": str(dest),
            "TMPDIR": str(dest),
            "LANG": "en_US.UTF-8",
            "PYTHONNOUSERSITE": "1",
        }
        # Stream and discard excess output, so a noisy test cannot fill the disk with logs.
        with selectors.DefaultSelector() as selector:
            proc = subprocess.Popen(
                ["/usr/bin/sandbox-exec", "-p", profile, program, *args],
                cwd=dest,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
            deadline = time.monotonic() + 40
            captured = bytearray()
            with proc.stdout:
                try:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    while True:
                        check_running(stop)
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise ValueError("测试超过 40 秒，已中止")
                        if not selector.select(min(remaining, 0.2) if stop else remaining):
                            continue
                        chunk = os.read(proc.stdout.fileno(), 65536)
                        if not chunk:
                            break
                        if len(captured) < 16385:
                            captured.extend(chunk[: 16385 - len(captured)])
                    proc.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired as exc:
                    raise ValueError("测试超过 40 秒，已中止") from exc
                finally:
                    with suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
            output = captured[:16384].decode(errors="replace")
            if len(captured) > 16384:
                output += "\n（仅展示前 16 KiB 日志）"
            return proc.returncode, f"退出码 {proc.returncode}\n{output}"
