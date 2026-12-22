"""Room-scoped uploads. Display names are never used as paths on disk."""

import asyncio
import io
import json
import os
import re
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from defusedxml.ElementTree import fromstring
from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

from .db import encode, now

MIB = 1024 * 1024
FILE_LIMIT = 20 * MIB
BATCH_LIMIT = 64 * MIB
MAX_FILES = 100
MAX_TEXT = 160000
MAX_PIXELS = 25_000_000
HIDDEN = {
    "node_modules",
    "__pycache__",
    "venv",
    "target",
    "dist",
    "build",
    "vendor",
    "coverage",
    "pods",
    "deriveddata",
}
PRIVATE_SUFFIX = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".crt",
    ".kdbx",
    ".jks",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".keystore",
    ".mobileprovision",
}
PRIVATE_NAMES = {
    "id_rsa",
    "id_ed25519",
    "id_dsa",
    "credentials",
    "credentials.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "auth.json",
    "owner-setup.txt",
    "init.sql",
}
IMAGES = {".jpg", ".jpeg", ".gif", ".webp", ".png", ".bmp", ".tif", ".tiff"}
PROCESSING = asyncio.Semaphore(3)


def relative(name, *, project=False):
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 500
        or "\\" in name
        or re.search(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069:]", name)
    ):
        raise ValueError("文件路径无效")
    parts = name.split("/")
    if len(parts) > 35 or any(
        not p or p.startswith(".") or p.strip() != p or len(p.encode()) > 255 for p in parts
    ):
        raise ValueError("不允许隐藏文件、绝对路径或上级目录")
    protected = PRIVATE_NAMES if project or len(parts) > 1 else PRIVATE_NAMES - {"init.sql"}
    if any(
        p.casefold() in HIDDEN | protected or PurePosixPath(p).suffix.lower() in PRIVATE_SUFFIX
        for p in parts
    ):
        raise ValueError("已跳过依赖、构建目录或可能包含凭据的文件")
    return name


def write_bytes(path, data):
    with path.open("xb") as out:
        path.chmod(0o600)
        out.write(data)


def read_image(path, edge=1800):
    try:
        with Image.open(path, formats=("JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF")) as raw:
            if raw.width * raw.height > MAX_PIXELS:
                raise ValueError("图片超过 2500 万像素")
            raw.thumbnail((edge, edge))
            im = ImageOps.exif_transpose(raw)
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                canvas = Image.new("RGB", im.size, "white")
                canvas.paste(im, mask=im.getchannel("A"))
                im = canvas
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=90, optimize=True)
            return buf.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ValueError("图片损坏、格式不支持或尺寸过大") from exc


def office(path, suffix):
    patterns = {
        ".docx": r"word/(document|header\d+|footer\d+)\.xml",
        ".pptx": r"ppt/slides/slide\d+\.xml",
        ".xlsx": r"xl/(sharedStrings|worksheets/sheet\d+)\.xml",
    }
    with zipfile.ZipFile(path) as archive:
        parts = [f for f in archive.infolist() if re.fullmatch(patterns[suffix], f.filename)]
        if not parts or len(parts) > 180 or sum(f.file_size for f in parts) > 16 * MIB:
            raise ValueError("文档展开后过大")
        parts.sort(
            key=lambda f: (
                int(re.search(r"(\d+)\.xml", f.filename)[1])
                if re.search(r"\d+\.xml", f.filename)
                else 0
            )
        )
        text = io.StringIO()
        shared = []
        for part in parts:
            xml = fromstring(archive.read(part), forbid_dtd=True)
            if part.filename == "xl/sharedStrings.xml":
                shared = ["".join(i.itertext()) for i in xml.findall("{*}si")]
                continue
            if suffix == ".xlsx":
                text.write("\n" + part.filename.split("/")[-1] + "\n")
                for row in xml.iterfind(".//{*}row"):
                    values = []
                    for cell in row.findall("{*}c"):
                        value = cell.findtext("{*}v") or "".join(cell.itertext())
                        if cell.get("t") == "s" and value.isdigit() and int(value) < len(shared):
                            value = shared[int(value)]
                        values.append(cell.get("r", "") + ":" + value[:2000])
                        if len(values) > 250:
                            break
                    text.write("\t".join(values) + "\n")
                    if text.tell() > MAX_TEXT:
                        break
            else:
                for paragraph in xml.iterfind(".//{*}p"):
                    text.write("".join(t.text or "" for t in paragraph.iterfind(".//{*}t")) + "\n")
                    if text.tell() > MAX_TEXT:
                        break
            if text.tell() > MAX_TEXT:
                break
        return text.getvalue()


def document(path, filename):
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix == ".pdf":
        command = (
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                str(Path(__file__).resolve().parents[1] / "server.py"),
                "--extract-pdf",
            ]
            if os.environ.get("SWARM_BUNDLED") == "1"
            else [sys.executable, "-m", "swarm.pdf_worker"]
        )
        return subprocess.run(
            command,
            input=path.read_bytes(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=True,
        ).stdout.decode()
    if suffix in {".docx", ".xlsx", ".pptx"}:
        return office(path, suffix)
    with path.open("rb") as stream:
        raw = stream.read(4 * (MAX_TEXT + 1))
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if b"\x00" in raw:
        return ""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        if len(raw) == 4 * (MAX_TEXT + 1):
            text = raw.decode("utf-8-sig", errors="replace")
        else:
            text = raw.decode("gb18030")
    if re.search(r"[\x01-\x08\x0e-\x1f]", text):
        return ""
    return text


def inspect(folder, file_id, name, data):
    path = folder / file_id
    write_bytes(path, data)
    result = {
        "id": file_id,
        "path": name,
        "size": len(data),
        "kind": "binary",
        "note": "仅保存，可下载原件",
    }
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in IMAGES or data.startswith(
        (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF89a", b"GIF87a")
    ):
        image = read_image(path)
        write_bytes(folder / (file_id + ".jpg"), image)
        result.update(kind="image", note="模型可查看图片首帧")
    else:
        try:
            text = document(path, name)
        except Exception:
            text = ""
        if text.strip():
            write_bytes(folder / (file_id + ".txt"), text[:MAX_TEXT].encode())
            result.update(
                kind="text",
                note=("仅提取前 16 万字" if len(text) > MAX_TEXT else "已提取文字"),
                chars=min(MAX_TEXT, len(text)),
            )
    return result


def discard(folder, file_id):
    if not re.fullmatch("[a-f0-9]{32}", file_id):
        return
    for suffix in ("", ".txt", ".jpg"):
        (folder / (file_id + suffix)).unlink(missing_ok=True)


async def stage(store, room, name, data):
    if now() >= store.next_upload_cleanup:
        await store.expire_pending()
    try:
        relative(name)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    if len(data) > FILE_LIMIT:
        raise HTTPException(413, "单个文件不能超过 20 MiB")
    file_id = uuid.uuid4().hex
    try:
        async with PROCESSING:
            item = await asyncio.to_thread(inspect, store.uploads, file_id, name, data)
        async with store.transaction() as cur:
            await cur.execute("SELECT id FROM rooms WHERE id=%s FOR UPDATE", (room,))
            await cur.fetchone()
            await cur.execute(
                "SELECT COUNT(*) AS n,COALESCE(SUM(size_bytes),0) AS size FROM swarm_uploads WHERE room=%s AND msg IS NULL",
                (room,),
            )
            stat = await cur.fetchone()
            if stat["n"] >= MAX_FILES * 4 or stat["size"] + len(data) > BATCH_LIMIT * 4:
                raise HTTPException(413, "待发送文件过多，请先移除一些文件或等待过期清理")
            await cur.execute(
                "INSERT INTO swarm_uploads(file_id,room,created,size_bytes,info) VALUES(%s,%s,%s,%s,%s)",
                (file_id, room, now(), len(data), encode(item)),
            )
        return item
    except BaseException as e:
        await asyncio.to_thread(discard, store.uploads, file_id)
        if isinstance(e, ValueError):
            raise HTTPException(422, str(e)) from e
        raise


async def selected_files(store, room, ids):
    if not ids:
        return []
    if len(ids) > MAX_FILES or len(ids) != len(set(ids)):
        raise HTTPException(422, "每条消息最多 100 个不同文件")
    marks = ",".join(["%s"] * len(ids))
    rows = await store.all(
        f"SELECT file_id,info FROM swarm_uploads WHERE room=%s AND msg IS NULL AND created>=%s AND file_id IN ({marks})",
        (room, now() - 86400000, *ids),
    )
    files = {row["file_id"]: json.loads(row["info"]) for row in rows}
    if len(files) != len(ids):
        raise HTTPException(409, "附件不可用、已发送或已过期，请重新上传")
    if sum(f["size"] for f in files.values()) > BATCH_LIMIT:
        raise HTTPException(413, "每条消息附件合计不能超过 64 MiB")
    return [files[k] for k in ids]


def folder_zip(folder, items):
    """ZIP files only from the same stored message. Retain the tree, avoid duplicate entries."""
    data = io.BytesIO()
    seen = set()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_STORED) as z:
        for item in items:
            name = relative(item["path"])
            path = PurePosixPath(name)
            suffix = 1
            while name.casefold() in seen:
                suffix += 1
                name = str(path.with_name(f"{path.stem} ({suffix}){path.suffix}"))
            seen.add(name.casefold())
            z.write(folder / item["id"], name)
    return data.getvalue()
