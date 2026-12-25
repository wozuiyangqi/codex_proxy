"""Build the arm64 offline worker from verified, pinned upstream assets.

The build machine needs the downloads once. The resulting app never fetches code
or models at runtime. No audio from the distribution archives is included.
"""

import hashlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".runtime/meeting-qa/packages"
GH = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
RAW = "https://raw.githubusercontent.com/"
RUNTIME = "sherpa-onnx-v2.0.4-osx-arm64-shared-no-tts"
ASR = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
SEG = "sherpa-onnx-pyannote-segmentation-3-0"
VOICE = "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
LIBS = ("libonnxruntime.dylib", "libsherpa-onnx-c-api.dylib")
ASSETS = {
    RUNTIME + ".tar.bz2": (
        GH + "v2.0.4/" + RUNTIME + ".tar.bz2",
        "3cc8adbcccd438e6246c830ad27dff1bae7606fe83353a0af513b4c920dda824",
    ),
    ASR + ".tar.bz2": (
        GH + "asr-models/" + ASR + ".tar.bz2",
        "7d1efa2138a65b0b488df37f8b89e3d91a60676e416f515b952358d83dfd347e",
    ),
    SEG + ".tar.bz2": (
        GH + "speaker-segmentation-models/" + SEG + ".tar.bz2",
        "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488",
    ),
    VOICE: (
        GH + "speaker-recongition-models/" + VOICE,
        "f1ee61be04000b50392a63442e5dd9feaea7e81dddd494d3647cf1c3d88a1498",
    ),
    "sherpa-onnx.txt": (
        RAW + "k2-fsa/sherpa-onnx/v2.0.4/LICENSE",
        "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    ),
    "onnxruntime.txt": (
        RAW + "microsoft/onnxruntime/v1.28.2/LICENSE",
        "2f07c72751aed99790b8a4869cf2311df85a860b22ded05fa22803587a48922c",
    ),
    "onnxruntime-ThirdPartyNotices.txt": (
        RAW + "microsoft/onnxruntime/v1.28.2/ThirdPartyNotices.txt",
        "0e07b95f3a8d6230037707c5c4a2b554d12c4cb67369669ac255635528ffcee2",
    ),
    "SenseVoiceSmall.txt": (
        RAW + "modelscope/FunASR/main/MODEL_LICENSE",
        "7dba975a2069691db4992b0592d70828b330d2f8a30a71450f4e152a554e84f8",
    ),
    "3D-Speaker.txt": (
        RAW + "modelscope/3D-Speaker/main/LICENSE",
        "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
    ),
}


def verified(name):
    source = CACHE / name
    url, expected = ASSETS[name]
    if not source.exists():
        with tempfile.NamedTemporaryFile(dir=CACHE) as part:
            subprocess.run(
                [
                    "curl",
                    "--fail",
                    "--location",
                    "--retry",
                    "2",
                    "--max-time",
                    "900",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "-o",
                    part.name,
                    url,
                ],
                check=True,
            )
            if hashlib.file_digest(part, "sha256").hexdigest() != expected:
                raise RuntimeError(f"下载校验失败 {name}")
            shutil.copyfile(part.name, source)
    with source.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise RuntimeError(f"语音资源校验失败，请移走 {source} 后重新构建")
    return source


def unpack(name, wanted):
    with tarfile.open(verified(name + ".tar.bz2"), "r|bz2") as files:
        for member in files:
            target = wanted.pop(member.name.removeprefix(name + "/"), None)
            if target is not None and member.isfile():
                with files.extractfile(member) as stream, target.open("wb") as out:
                    shutil.copyfileobj(stream, out)
            if not wanted:
                return
    raise RuntimeError(f"语音资源缺失 {name} {list(wanted)}")


def build(target):
    CACHE.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    licenses = target / "licenses"
    licenses.mkdir(exist_ok=True)
    for name in ASSETS:
        if name.endswith(".txt"):
            shutil.copyfile(verified(name), licenses / name)
    (licenses / "SOURCES.txt").write_text(
        "SenseVoiceSmall (Alibaba Group, FunAudioLLM) · 3D-Speaker ERes2Net (ModelScope)\n"
        "pyannote segmentation 3.0 (CNRS) · sherpa-onnx 2.0.4 (k2-fsa) · "
        "ONNX Runtime 1.28.2 (Microsoft)\n"
        "ONNX models distributed by k2-fsa. See bundled notices for terms.\n"
        + "\n".join(url + "  " + digest for url, digest in ASSETS.values())
        + "\n"
    )
    unpack(ASR, {"model.int8.onnx": target / "asr.onnx", "tokens.txt": target / "tokens.txt"})
    unpack(SEG, {"model.int8.onnx": target / "segment.onnx", "LICENSE": licenses / "pyannote.txt"})
    shutil.copyfile(verified(VOICE), target / "voice.onnx")
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        unpack(
            RUNTIME,
            {
                "include/sherpa-onnx/c-api/c-api.h": Path(tmp) / "c-api.h",
                **{"lib/" + lib: target / lib for lib in LIBS},
            },
        )
        subprocess.run(
            [
                "clang++",
                "-std=c++17",
                "-Wall",
                "-Wextra",
                "-O2",
                "-target",
                "arm64-apple-macos14.0",
                "-I",
                tmp,
                ROOT / "macos/meeting_audio.cpp",
                "-L",
                target,
                "-lsherpa-onnx-c-api",
                "-Wl,-rpath,@executable_path",
                "-o",
                target / "meeting-audio",
            ],
            check=True,
        )
    for binary in (*LIBS, "meeting-audio"):
        path = target / binary
        path.chmod(0o755)
        subprocess.run(["codesign", "-f", "-s", "-", "--timestamp=none", path], check=True)
    subprocess.run([target / "meeting-audio", "--check"], cwd=target, check=True)


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / ".runtime/speech")
