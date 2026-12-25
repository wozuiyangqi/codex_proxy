"""Validate the arm64 release, including a copy extracted into a path with spaces."""

import io
import os
import plistlib
import subprocess
import tempfile
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from .package import links, project


def verify_meetings(app):
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if info["CFBundleShortVersionString"] != "1.8.2" or info["CFBundleVersion"] != "14":
        raise RuntimeError("Expected GPTBot 1.8.2 (14)")
    types = info["CFBundleDocumentTypes"][0]
    if types["LSHandlerRank"] != "Alternate" or not {
        "public.mp3",
        "com.apple.m4a-audio",
        "com.microsoft.waveform-audio",
    }.issubset(types["LSItemContentTypes"]):
        raise RuntimeError("Missing Finder audio file type")
    res = app / "Contents/Resources"
    speech = res / "Service/speech"
    for item in ("meeting-audio", "libsherpa-onnx-c-api.dylib", "libonnxruntime.dylib"):
        subprocess.run(["codesign", "--verify", "--strict", speech / item], check=True)
    subprocess.run(
        [speech / "meeting-audio", "--check"], check=True, cwd=speech, env={"PATH": "/usr/bin:/bin"}
    )
    for item in (
        "asr.onnx",
        "tokens.txt",
        "segment.onnx",
        "voice.onnx",
        "licenses/pyannote.txt",
        "licenses/SenseVoiceSmall.txt",
        "licenses/3D-Speaker.txt",
        "licenses/onnxruntime.txt",
        "licenses/sherpa-onnx.txt",
        "licenses/onnxruntime-ThirdPartyNotices.txt",
    ):
        if not (speech / item).stat().st_size:
            raise RuntimeError("Missing speech resource " + item)
    if any(p.suffix.lower() in {".wav", ".mp3", ".m4a"} for p in res.rglob("*")):
        raise RuntimeError("Recordings must not be bundled")
    guide = res / "GPTBot-Meetings.pdf"
    pages = PdfReader(guide).pages
    if (
        len(pages) < 11
        or "校准声音" not in pages[9].extract_text()
        or "撤销校准" not in pages[10].extract_text()
        or guide.read_bytes() != (project / "docs/GPTBot-Meetings.pdf").read_bytes()
    ):
        raise RuntimeError("Missing meeting manual")
    return speech / "meeting-audio"


def verify(app):
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    worker = verify_meetings(app)
    paths = list(app.rglob("*"))
    for p in paths:
        if p.name in {
            ".env",
            "auth.json",
            "init.sql",
            ".runtime",
            "owner-setup.txt",
            "__pycache__",
        } or p.suffix in {".db", ".sqlite", ".sqlite3"}:
            raise RuntimeError("Unexpected private file: " + p.name)
        if p.is_symlink() and not p.resolve(strict=True).is_relative_to(app):
            raise RuntimeError("Unexpected external link: " + p.name)
    service = app / "Contents/Resources/Service"
    runtime = service / "runtime"
    interpreter = runtime / "bin/python"
    binaries = [app / "Contents/MacOS/GPTBot", interpreter, worker] + [
        p for p in paths if p.suffix in {".dylib", ".so"} and not p.is_symlink()
    ]
    names = {p.name for p in paths if p.is_file()}
    checks = list(links(binaries))
    for binary, cmd, ref in checks:
        if ref.startswith(("/System/", "/usr/lib/")):
            continue
        if not ref.startswith("@") or (cmd != "LC_RPATH" and Path(ref).name not in names):
            raise RuntimeError(f"{binary.name} relies on external {ref}")
    if len(checks) < len(binaries):
        raise RuntimeError("Too few load commands")
    print(f"{len(binaries)} binaries, {len(checks)} checks, no external runtime dependencies")
    flags = ["-I", "-B", "-S"]
    clean = {"PATH": "/usr/bin:/bin", "LANG": "zh_CN.UTF-8", "SWARM_CLEAN_INSTALL": "1"}
    subprocess.run(
        [
            interpreter,
            *flags,
            "-c",
            """
import sys,curses,readline,sqlite3,ssl
from pathlib import Path
service = Path(sys.argv[1]).resolve()
runtime = service / "runtime"
assert Path(sys.prefix).resolve()==runtime
sys.path.insert(0,str(service))
sys.path.append(str(next((runtime/"lib").glob("python*/site-packages"))))
from swarm.api import app
from swarm.reports import render
from swarm import chromium, office, commands, routing, mysql_work, screen, screen_pipe
from swarm import meeting_audio, meeting_clips, meeting_voices
assert meeting_clips.MAX_MS == 21600000
assert app.url_path_for("export_audio", rid=1) == "/api/rooms/1/meetings/export-audio"
assert app.url_path_for("preview", rid=1, key="a"*32) == "/api/rooms/1/meetings/"+"a"*32+"/voices"
assert callable(meeting_voices.refine)
assert meeting_voices.regroup([], {}) == ([], [])
assert meeting_audio.available() and meeting_audio.SPEECH == service / 'speech'
assert screen.allowed({"screen":"auto"}) == []
assert screen.allowed({"_screen":"read"}) == ["swarm_screen_view"]
assert set(screen.allowed({"_screen":"auto"})) == screen.TOOLS
assert commands.command("wc -l orders.sql").program == "wc"
assert mysql_work.parse("CREATE TABLE orders (id BIGINT PRIMARY KEY)").write
assert routing.quick("设计订单数据库",[dict(id=1,name="小林",role="后端"),dict(id=2,name="小陆",role="架构师")]).primary == 1
import zipfile, httpx
from PIL import Image
import io
data = io.BytesIO()
Image.new("RGB",(10,10),"pink").save(data,format="JPEG")
assert len(render([dict(created=0, role="验证", detail="", content="测试")])) > 30000
with httpx.Client(trust_env=False) as client:
    assert client.build_request("GET", "https://example.org/").url.scheme == "https"
deck = office.presentation([dict(title="验证", chart=dict(name="数量",labels=["甲","乙"],values=[1,3]))])
with zipfile.ZipFile(io.BytesIO(deck)) as z:
    assert "ppt/charts/chart1.xml" in z.namelist()
    with zipfile.ZipFile(io.BytesIO(z.read("ppt/embeddings/chart1.xlsx"))) as x:
        assert "xl/worksheets/sheet1.xml" in x.namelist()
print("Embedded Python",sys.version.split()[0], "SQLite, ncurses, JPEG, ASGI, Word, browser client, PPT, Excel, routing, restricted Shell, MySQL parser and window tools OK")
""",
            str(service),
        ],
        env=clean,
        check=True,
    )
    pdf = PdfWriter()
    pdf.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    pdf.write(buf)
    # Foundation can launch Python via /tmp while passing /private/tmp to server.py.
    with tempfile.TemporaryDirectory() as folder:
        alias = Path(folder) / "Service"
        alias.symlink_to(service.resolve(), target_is_directory=True)
        for executable in (interpreter, alias / "runtime/bin/python"):
            output = subprocess.check_output(
                [executable, *flags, service / "server.py", "--extract-pdf"],
                input=buf.getvalue(),
                env=clean,
            )
            if output != b"\n":
                raise RuntimeError("Unexpected text from a single blank PDF page")
    print("PDF worker OK with direct and symlinked paths")
    subprocess.run(
        [interpreter, *flags, project / "macos/verify_workspace.py", service],
        env=clean,
        check=True,
    )


if __name__ == "__main__":
    dist = project / "dist"
    subprocess.run(["shasum", "-a", "256", "-c", "SHA256SUMS"], cwd=dist, check=True)
    with tempfile.TemporaryDirectory(prefix="GPTBot macOS ") as root:
        dest = Path(os.path.realpath(root))
        subprocess.run(["ditto", "-x", "-k", dist / "GPTBot-macOS-arm64.zip", dest], check=True)
        verify(dest / "GPTBot.app")
