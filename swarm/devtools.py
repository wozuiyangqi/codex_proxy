"""Owner-selected, non-interactive Conda environments and SSH targets."""

import asyncio
import ipaddress
import os
import re
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import maven, programs
from .db import now

TOOLS = {"swarm_conda", "swarm_ssh"}
REMOTE = (
    "pwd",
    "whoami",
    "hostname",
    "uname -a",
    "uptime",
    "df -h",
    "ls -la",
    "java -version",
    "mvn -version",
    "python3 --version",
)
PYTHON = {
    "version": ["--version"],
    "pytest": ["-m", "pytest"],
    "unittest": ["-m", "unittest", "discover"],
    "compileall": ["-m", "compileall", "-q", "."],
}


def hostname(value):
    if not value or len(value) > 253 or "%" in value:
        raise ValueError("请输入有效主机名或 IP 地址")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        if not all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", name)
            for name in value.split(".")
        ):
            raise ValueError("请只填写主机名或 IP 地址，不含协议、用户名和端口") from None
        return value.lower()


class SshGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["none", "read", "confirm"] = "none"
    host: str = ""
    user: str = ""
    port: int = Field(default=22, ge=1, le=65535)

    @model_validator(mode="after")
    def target(self):
        if self.mode == "none":
            self.host = self.user = ""
            self.port = 22
        else:
            self.host = hostname(self.host)
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", self.user):
                raise ValueError("请填写 SSH 用户名")
        return self


class CondaGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["none", "read", "run"] = "none"
    environment: str = "base"
    executable: str = ""

    @model_validator(mode="after")
    def environment_name(self):
        if self.mode == "none":
            self.environment = "base"
            self.executable = ""
        elif not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", self.environment):
            raise ValueError("请填写 Conda 环境名称，不接受路径或参数")
        programs.validate_path(self.executable)
        return self


def ssh_arguments(grant, command):
    if grant.mode == "none" or command not in REMOTE:
        raise ValueError("仅允许授权主机的预设只读命令")
    return [
        "/usr/bin/ssh",
        "-F",
        "/dev/null",
        "-n",
        "-T",
        "-x",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "PreferredAuthentications=publickey",
        "-o",
        "PermitLocalCommand=no",
        "-p",
        str(grant.port),
        "-l",
        grant.user,
        grant.host,
        command,
    ]


def conda_arguments(grant, action):
    if grant.mode != "none":
        if action == "list":
            return ["list", "-n", grant.environment, "--no-pip", "--no-show-channel-urls"]
        if action == "version" or (grant.mode == "run" and action in PYTHON):
            return [
                "run",
                "--no-capture-output",
                "-n",
                grant.environment,
                "python",
                *PYTHON[action],
            ]
    raise ValueError("仅允许已绑定 Conda 环境的包清单、Python 版本或已授权的项目检查")


async def conda(project, grant, action, check):
    args = conda_arguments(grant, action)
    binary = await asyncio.to_thread(
        programs.executable,
        "conda",
        grant.executable,
        project,
        (
            os.environ.get("CONDA_EXE"),
            "/opt/homebrew/anaconda3/bin/conda",
            "/opt/anaconda3/bin/conda",
            "/opt/homebrew/Caskroom/miniconda/base/bin/conda",
            "~/miniconda3/bin/conda",
            "~/anaconda3/bin/conda",
            "~/miniforge3/bin/conda",
        ),
    )
    home = programs.trusted(binary.parent.parent, project)
    with tempfile.TemporaryDirectory(prefix="gptbot-conda-") as temp:
        base = await asyncio.to_thread(Path(temp).resolve)
        cwd = base / "project"
        cwd.mkdir()
        if action not in {"list", "version"}:
            await maven.capture(project, cwd)
        env = programs.environment(base) | {
            "CONDA_NO_PLUGINS": "true",
            "CONDA_OFFLINE": "true",
            "CONDA_AUTO_UPDATE_CONDA": "false",
            "CONDA_ENVS_PATH": str(home / "envs"),
            "PATH": str(home / "bin") + ":" + programs.PATH,
        }
        argv = programs.isolate([binary, *args], base, [home])
        return await programs.run(argv, cwd, env, check, seconds=150)


async def execute(controller, m, person, tool, args, step, fut):
    name = tool.removeprefix("swarm_")

    async def check():
        await controller.check_grant(m, person, name, fut)

    await check()
    if name == "ssh":
        grant = SshGrant.model_validate(person[name])
        argv = ssh_arguments(grant, args["command"])
        step.update(
            operation=name,
            scope=f"{grant.user}@{grant.host}:{grant.port}",
            preview=args["command"],
            impact="在绑定主机执行本条只读命令，输出将交给当前成员。",
        )
        if grant.mode == "confirm":
            await controller.review(m, step)
    else:
        grant = CondaGrant.model_validate(person[name])
        if person.get("_maven_diagnostics"):
            grant = grant.model_copy(update={"mode": "read"})
        words = conda_arguments(grant, args["action"])
        step.update(operation=name, scope=grant.environment, preview="conda " + " ".join(words))
    step.update(detail="正在执行授权命令")
    await controller.job.flush(m, True)
    await check()
    if name == "ssh":
        env = {"PATH": programs.PATH, "LANG": "en_US.UTF-8"}
        if sock := os.environ.get("SSH_AUTH_SOCK"):
            env["SSH_AUTH_SOCK"] = sock
        code, raw = await programs.run(argv, "/", env, check, seconds=30)
    else:
        code, raw = await conda(controller.job.project, grant, args["action"], check)
    await check()
    text = maven.clean_log(raw) or "无输出"
    if name == "ssh" and code == 255:
        text = "SSH 未连接，请核对已信任的主机、公钥登录和网络"
    step.update(
        status="failed" if code else "done", detail=f"退出码 {code}", duration=now() - step["time"]
    )
    return f"退出码 {code}\n{text}", None, code == 0
