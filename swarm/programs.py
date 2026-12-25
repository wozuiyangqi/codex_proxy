"""Small, cancellable subprocess adapter for pre-defined member operations."""

import asyncio
import json
import os
import shutil
import signal
from contextlib import suppress
from pathlib import Path

SANDBOX = Path("/usr/bin/sandbox-exec")
MAVEN_SECONDS = 1200
# Leave room for the isolated copy, XML checks, final receipts and transport.
MAVEN_CALL_SECONDS = MAVEN_SECONDS + 90
PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"


def environment(folder):
    return {
        "PATH": PATH,
        "HOME": str(folder),
        "TMPDIR": str(folder),
        "LANG": "en_US.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def validate_path(value):
    if value and (
        not value.startswith(("/", "~/"))
        or ".." in Path(value).parts
        or any(ord(c) < 32 or c in ":\x7f" for c in value)
        or len(value) > 800
    ):
        raise ValueError("请使用本机安装目录的绝对路径或 ~/ 开头的路径")
    return value


def trusted(path, project):
    resolved = Path(path).expanduser().resolve()
    source = Path(project["path"]) if project else None
    if len(resolved.parts) < 3 or resolved in (
        Path.home(),
        Path.home() / ".ssh",
        Path.home() / ".m2",
    ):
        raise ValueError("请选择具体的工具或依赖目录")
    if source and (resolved.is_relative_to(source) or source.is_relative_to(resolved)):
        raise ValueError("工具和依赖目录必须与项目源码分开")
    return resolved


def executable(tool, custom, project, fallbacks=()):
    if custom:
        validate_path(custom)
        choices = [custom]
    else:
        choices = [shutil.which(tool), *fallbacks]
    for choice in filter(None, choices):
        path = trusted(choice, project)
        if path.is_file() and path.name == tool and os.access(path, os.X_OK):
            return path
    raise ValueError(f"未找到 {tool}，请在成员设置中指定本机可执行文件路径")


def isolate(argv, folder, read):
    if not SANDBOX.is_file():
        raise ValueError("当前系统不支持 macOS 隔离执行，已停止")
    roots = [
        "/bin",
        "/sbin",
        "/usr/bin",
        "/usr/lib",
        "/usr/libexec",
        "/usr/share",
        "/System",
        "/Library/Apple",
        "/private/var/db/dyld",
        "/private/etc/localtime",
        "/private/etc/hosts",
        "/private/etc/protocols",
        "/private/etc/services",
        "/dev/null",
        "/dev/random",
        "/dev/urandom",
        "/dev/fd",
        *read,
    ]

    def subpath(p):
        return "(subpath " + json.dumps(str(p), ensure_ascii=False) + ")"

    profile = (
        '(version 1)\n(deny default)\n(import "dyld-support.sb")\n'
        "(allow process-exec process-fork sysctl-read file-read-metadata)\n"
        "(allow file-read* file-map-executable " + " ".join(map(subpath, roots)) + ")\n"
        "(allow file-read* file-write* file-map-executable "
        + subpath(folder)
        + ' (literal "/dev/null"))\n(deny network*)'
    )
    return [str(SANDBOX), "-p", profile, *map(str, argv)]


async def run(argv, cwd, env, check=None, *, seconds=45, observe=None):
    """Never invoke a local shell. Drain output even after the capture limit."""
    if check:
        await check()
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    async def drain():
        output = bytearray()
        while chunk := await proc.stdout.read(32768):
            if observe is not None:
                observe(chunk)
            output.extend(chunk)
            if len(output) > 49152:
                del output[8192:-32768]
        return await proc.wait(), output.decode("utf-8", errors="replace")

    stream = asyncio.create_task(drain())
    try:
        async with asyncio.timeout(seconds):
            while not stream.done():
                await asyncio.wait([stream], timeout=0.5)
                if check:
                    await check()
            return stream.result()
    except TimeoutError as exc:
        raise ValueError(f"命令执行超时（{seconds} 秒），已停止") from exc
    finally:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
        stream.cancel()
        await asyncio.gather(stream, return_exceptions=True)
