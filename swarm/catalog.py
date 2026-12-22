"""Discover local Codex profiles. Only explicitly shared revisions are visible to guests."""

import asyncio
import hashlib
import os
import re
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

import tomlkit
import yaml
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .migration import OWNER

IDENTIFIER = r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$"
MAX_PROFILE = 64 * 1024
AGENT_KEYS = {
    "name",
    "description",
    "developer_instructions",
    "model",
    "model_reasoning_effort",
    "nickname_candidates",
}


def home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(pattern=IDENTIFIER)
    description: str = Field(min_length=1, max_length=2048)
    instructions: str = Field(min_length=1, max_length=50000)
    revision: str = Field(default="", pattern="^([a-f0-9]{64})?$")


@dataclass(frozen=True)
class Profile:
    name: str
    description: str
    instructions: str
    raw: str
    revision: str
    path: Path
    model: str = ""
    effort: str = ""

    def summary(self, shared):
        return dict(
            name=self.name,
            description=self.description,
            revision=self.revision,
            shared=shared,
            model=self.model,
            effort=self.effort,
        )


def digest(data):
    return hashlib.sha256(data).hexdigest()


def parse(path, kind):
    if (
        path.is_symlink()
        or path.parent.is_symlink()
        or not path.is_file()
        or path.stat().st_size > MAX_PROFILE
    ):
        raise ValueError("文件不安全或超过 64 KiB")
    data = path.read_bytes()
    raw = data.decode("utf-8-sig")
    if kind == "agents":
        obj = tomllib.loads(raw)
        if set(obj) - AGENT_KEYS:
            raise ValueError("含额外运行配置，请在本机 Codex 管理")
        instructions = obj["developer_instructions"]
        expected = path.stem
    else:
        parts = re.split(r"^---[ \t]*\r?$", raw, maxsplit=2, flags=re.MULTILINE)
        if len(parts) != 3 or parts[0].strip() or len(parts[1]) > 8192:
            raise ValueError("SKILL.md 缺少有效的 YAML 说明")
        obj = yaml.safe_load(parts[1])
        instructions = parts[2].strip()
        expected = path.parent.name
    if (
        not isinstance(obj, dict)
        or obj.get("name") != expected
        or not re.fullmatch(IDENTIFIER, expected)
    ):
        raise ValueError("名称应与文件或目录名一致")
    if not all(isinstance(v, str) and v.strip() for v in (obj.get("description"), instructions)):
        raise ValueError("缺少说明或正文")
    model = obj.get("model", "") if kind == "agents" else ""
    effort = obj.get("model_reasoning_effort", "") if kind == "agents" else ""
    if not isinstance(model, str) or not isinstance(effort, str):
        raise ValueError("模型配置无效")
    return Profile(
        expected, obj["description"], instructions, raw, digest(data), path, model, effort
    )


def scan():
    result = {"agents": {}, "skills": {}}
    warnings = []
    for kind, pattern in (("agents", "*.toml"), ("skills", "*/SKILL.md")):
        root = home() / kind
        if root.is_symlink():
            warnings.append(f"已跳过符号链接 {kind}")
            continue
        for path in sorted(root.glob(pattern)):
            if any(part.startswith(".") for part in path.relative_to(root).parts):
                continue
            try:
                profile = parse(path, kind)
                result[kind][profile.name] = profile
            except ValueError, KeyError, OSError, TypeError, yaml.YAMLError, RecursionError:
                warnings.append(
                    f"已跳过 {path.relative_to(root)}，请检查名称、权限、格式或高级运行配置"
                )
    return result, warnings


async def library(store, uid):
    items, warnings = await asyncio.to_thread(scan)
    shared = {r["profile"]: r["revision"] for r in await store.all("SELECT * FROM swarm_shared")}
    result = {"editable": uid == OWNER, "warnings": warnings if uid == OWNER else []}
    visible = {}
    for kind, profiles in items.items():
        visible[kind] = {}
        result[kind] = []
        for name, p in profiles.items():
            public = shared.get(f"{kind}/{name}") == p.revision
            if public or uid == OWNER:
                visible[kind][name] = p
                result[kind].append(p.summary(public))
    return result, visible


def admin(user):
    if user.id != OWNER:
        raise HTTPException(403, "只有管理员可以管理本机文件和项目目录")


def save_agent(data, private):
    root = home() / "agents"
    if root.is_symlink():
        raise HTTPException(422, "不能通过符号链接修改 Agent")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = root / (data.name + ".toml")
    if target.is_symlink():
        raise HTTPException(422, "不能修改符号链接")
    if target.exists():
        if not data.revision:
            raise HTTPException(409, "该 Agent 名称已存在")
        try:
            current = parse(target, "agents")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Agent 已变更或使用了高级配置，请在 Codex 中检查") from exc
        if current.revision != data.revision or current.name != data.name:
            raise HTTPException(409, "文件已变更，请刷新再编辑")
        obj = tomlkit.parse(current.raw)
        backup = private / "backups" / "agents"
        backup.mkdir(mode=0o700, parents=True, exist_ok=True)
        copy = backup / (data.name + "-" + current.revision + ".toml")
        if not copy.exists():
            with copy.open("xb") as fp:
                fp.write(target.read_bytes())
            copy.chmod(0o600)
    elif data.revision:
        raise HTTPException(409, "源文件已移除")
    else:
        obj = tomlkit.document()
    obj["name"] = data.name
    obj["description"] = data.description
    obj["developer_instructions"] = data.instructions
    payload = tomlkit.dumps(obj).encode()
    if (
        len(payload) > MAX_PROFILE
        or tomllib.loads(payload.decode())["developer_instructions"] != data.instructions
    ):
        raise HTTPException(422, "Agent 配置无效或超过 64 KiB")
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as out:
        out.write(payload)
    try:
        if data.revision:
            if target.is_symlink() or digest(target.read_bytes()) != data.revision:
                raise HTTPException(409, "文件已变更，请重新打开")
            os.replace(out.name, target)
        else:
            try:
                os.link(out.name, target)
            except FileExistsError as exc:
                raise HTTPException(409, "Agent 已存在") from exc
    finally:
        Path(out.name).unlink(missing_ok=True)
    return parse(target, "agents").summary(False)


async def bind(store, uid, room, people):
    """Create immutable per-batch snapshots without putting private instructions in chat rows."""
    project = None
    if any(p.get("access", "none") != "none" or p.get("tests") for p in people):
        from .workspace import verify

        if uid != OWNER or not (project := await store.workspace(room)):
            raise HTTPException(409, "请先为本群绑定项目目录")
        try:
            await asyncio.to_thread(verify, project)
        except (ValueError, OSError) as exc:
            raise HTTPException(409, "项目目录已移动或发生变化，请重新授权") from exc
    if any(p.get("agent") or p.get("skills") for p in people):
        _, profiles = await library(store, uid)
        for p in people:
            if len(set(p.get("skills", []))) != len(p.get("skills", [])):
                raise HTTPException(422, "请勿重复绑定同一个 Skill")
            try:
                if p.get("agent"):
                    a = profiles["agents"][p["agent"]]
                    p["_profile"] = a
                    p["model"] = p.get("model") or a.model
                    p["effort"] = p.get("effort") or a.effort
                p["_skills"] = {k: profiles["skills"][k] for k in p.get("skills", [])}
            except KeyError as exc:
                raise HTTPException(
                    409, f"{p['name']} 绑定的 {exc.args[0]} 不可用，请刷新能力库或修改绑定"
                ) from exc
    return project
