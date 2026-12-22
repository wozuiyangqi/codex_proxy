"""Copy a relocatable arm64 Conda Python runtime. Only whitelisted payloads enter the app."""

import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
from importlib.metadata import distribution
from pathlib import Path

project = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project))
from swarm.migration import MYSQL_TABLES  # noqa: E402

RUNTIME_PACKAGES = """aiomysql annotated-doc annotated-types anyio certifi cffi click cryptography defusedxml
fastapi h11 httpx httpcore idna lxml markdown-it-py mdurl opentelemetry-api packaging pillow pycparser pydantic pydantic-core
pymysql pypdf python-docx python-dotenv python-multipart pyyaml starlette tomlkit typing-inspection
typing-extensions uvicorn websockets""".split()


def links(binaries):
    """Inspect actual load commands, including re-exports and paths with spaces."""
    headers = {str(p) + ":": p for p in binaries}
    description = subprocess.check_output(["otool", "-arch", "arm64", "-l", *binaries], text=True)
    binary = command = None
    for line in description.splitlines():
        if line in headers:
            binary = headers[line]
        elif line.strip().startswith("cmd "):
            command = line.strip().split()[1]
        elif match := re.fullmatch(r"\s+(?:name|path) (.*) \(offset \d+\)", line):
            if command in {"LC_RPATH", "LC_LOAD_DYLIB", "LC_LOAD_WEAK_DYLIB", "LC_REEXPORT_DYLIB"}:
                if binary is None:
                    raise RuntimeError("无法识别 Mach-O 文件")
                yield binary, command, match[1]


def relocate(runtime, binaries):
    names = {p.name for p in runtime.rglob("*") if p.is_file()}
    for binary, command, ref in links(binaries):
        if ref.startswith(("/System/", "/usr/lib/", "@")):
            continue
        if command == "LC_RPATH":
            args = ["-delete_rpath", ref]
        else:
            local = runtime / "lib" / Path(ref).name
            if not local.is_file():
                raise RuntimeError(f"{binary.name} 依赖未打包的库 {ref}")
            args = ["-change", ref, "@loader_path/" + os.path.relpath(local, binary.parent)]
        subprocess.run(["install_name_tool", *args, binary], check=True, stderr=subprocess.PIPE)
    for binary, command, ref in links(binaries):
        if ref.startswith(("/System/", "/usr/lib/")):
            continue
        if not ref.startswith("@") or (command != "LC_RPATH" and Path(ref).name not in names):
            raise RuntimeError(f"未解决 {binary.name} 的库引用 {ref}")


def assemble(destination):
    runtime = destination / "runtime"
    private = Path(sys.prefix)
    std = Path(sysconfig.get_path("stdlib"))
    if std.parent != private / "lib":
        raise RuntimeError("请使用 Conda Python 环境")
    lib = runtime / "lib" / std.name
    (runtime / "bin").mkdir(parents=True)
    shutil.copy2(Path(sys.executable).resolve(), runtime / "bin" / "python")
    shutil.copytree(
        std,
        lib,
        ignore=shutil.ignore_patterns(
            "site-packages",
            "test",
            "tests",
            "__pycache__",
            "ensurepip",
            "idlelib",
            "tkinter",
            "turtledemo",
            "*.orig",
            "config-*",
            "_tkinter.*",
            "*.pyc",
        ),
    )
    for source in (private / "lib").glob("*.dylib"):
        if source.name.startswith(("libtk", "libtcl")):
            continue
        shutil.copy2(source, runtime / "lib" / source.name, follow_symlinks=False)
    site = Path(sysconfig.get_path("purelib"))
    for name in RUNTIME_PACKAGES:
        for entry in distribution(name).files or ():
            if any(
                s in {"..", "__pycache__", "test", "tests"} for s in entry.parts
            ) or entry.suffix in {".pyc", ".pyi", ".pxd", ".h", ".c"}:
                continue
            original = site / entry
            if not original.is_file() or not original.resolve().is_relative_to(site):
                continue
            target = lib / "site-packages" / entry
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original, target)
    # Include the licenses of the interpreter and Conda runtime libraries.
    if (private / "LICENSE.txt").exists():
        shutil.copy2(private / "LICENSE.txt", runtime / "LICENSE.txt")
    licenses = runtime / "licenses"
    for record in (private / "conda-meta").glob("*.json"):
        meta = json.loads(record.read_text())
        source = Path(meta.get("link", {}).get("source", "")) / "info" / "licenses"
        if source.is_dir():
            shutil.copytree(source, licenses / record.stem)
    binaries = [
        p
        for p in (runtime / "bin" / "python", *runtime.rglob("*.so"), *runtime.rglob("*.dylib"))
        if not p.is_symlink()
    ]
    relocate(runtime, binaries)
    for binary in binaries:
        binary.chmod(0o755)
        subprocess.run(
            ["codesign", "--force", "--sign", "-", "--timestamp=none", str(binary)],
            check=True,
            stderr=subprocess.PIPE,
        )
    shutil.copy2(project / "macos/server.py", destination / "server.py")
    (destination / "swarm").mkdir()
    (destination / "swarm/templates").mkdir()
    for master in ("presentation.pptx", "workbook.xlsx"):
        shutil.copy2(project / "swarm/templates" / master, destination / "swarm/templates" / master)
    for src in (project / "swarm").glob("*.py"):
        if src.name != "probe.py":
            shutil.copy2(src, destination / "swarm" / src.name)
    shutil.copytree(project / "frontend/dist", destination / "frontend/dist")
    (destination / "mysql-schema.json").write_text(json.dumps(MYSQL_TABLES, ensure_ascii=False))
    if any(
        p.name in {".env", ".runtime", "init.sql", "auth.json", "owner-setup.txt"}
        for p in destination.rglob("*")
    ):
        raise RuntimeError("安装包中含有私人文件")


if __name__ == "__main__":
    assemble(Path(sys.argv[1]).resolve())
