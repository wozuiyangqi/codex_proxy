"""Maven reactor planning and verification, independent of model responses."""

import asyncio
import hashlib
import os
import re
import stat
import subprocess
import tempfile
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import programs, workspace
from .files import relative

XML_ERRORS = (ParseError, DefusedXmlException, ValueError)
LIMIT = 100
FLAGS = [
    "-B",
    "-ntp",
    "-o",
    "-DskipTests=false",
    "-Dmaven.test.skip=false",
    "-Dmaven.test.skip.exec=false",
    "-DskipITs=false",
    "-Dmaven.test.failure.ignore=false",
    "-DtestFailureIgnore=false",
    "-Dstyle.color=never",
]


def module_path(path):
    if path == ".":
        return path
    if not re.fullmatch(r"[\w][\w.+-]*(?:/[\w][\w.+-]*)*", path):
        raise ValueError("模块必须是项目内的相对目录，不接受 Maven 参数")
    return relative(path, project=True)


def arguments(module):
    selection = ["-pl", module_path(module), "-am"] if module not in (None, ".") else []
    return [*FLAGS, *selection, "clean", "verify"]


def check_write(module, path, directory=False):
    """An unattended turn gets no control over tests, resources, plugins or reports."""
    workspace.writable(path)
    prefix = "" if module == "." else module_path(module) + "/"
    for lang, suffixes in (("java", (".java",)), ("kotlin", (".kt",)), ("scala", (".scala",))):
        tree = f"{prefix}src/main/{lang}"
        if directory and (
            path == tree or path.startswith(tree + "/") or tree.startswith(path + "/")
        ):
            if path not in ("", module) and path.startswith(prefix):
                return
        if not directory and path.startswith(tree + "/") and path.endswith(suffixes):
            return
    raise ValueError("无人值守仅可写入当前模块 src/main 下的 Java、Kotlin 或 Scala 源码")


def _read_pom(project, folder):
    path = f"{folder}/pom.xml" if folder else "pom.xml"
    try:
        root = fromstring(workspace.read(project, path), forbid_dtd=True)
    except (OSError, *XML_ERRORS) as exc:
        raise ValueError(f"无法读取 {path}，请检查项目目录及 POM") from exc
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    if root.tag != "project" or not root.findtext("artifactId"):
        raise ValueError(f"{path} 不是有效的 Maven 项目")
    switches = {
        "skipTests",
        "skipITs",
        "maven.test.skip",
        "maven.test.skip.exec",
        "maven.test.failure.ignore",
        "testFailureIgnore",
    }
    for element in root.iter():
        if element.tag in switches and (element.text or "").strip().lower() in ("true", "yes", "1"):
            raise ValueError(f"{path} 声明跳过测试或忽略失败，请先移除该设置")
    for plugin in root.iter("plugin"):
        if plugin.findtext("artifactId") in ("maven-surefire-plugin", "maven-failsafe-plugin"):
            for skip in plugin.iter("skip"):
                if (skip.text or "").strip().lower() not in ("false", "0"):
                    raise ValueError(f"{path} 配置了跳过测试")
    if root.findall("profiles/profile/modules/module"):
        raise ValueError(f"{path} 含按 Profile 启用的模块，无法确定全部测试范围")
    return root


def plan(project):
    """Traverse static aggregators and sort by reactor dependencies, keeping declaration order."""
    artifacts, deps, modules = {}, {}, []

    def visit(folder):
        if len(artifacts) >= LIMIT:
            raise ValueError(f"单次最多处理 {LIMIT} 个 POM")
        root = _read_pom(project, folder)
        group = root.findtext("groupId") or root.findtext("parent/groupId") or ""
        key = group, root.findtext("artifactId")
        if key in artifacts:
            raise ValueError("项目存在重复模块，无法确定执行顺序")
        path = folder or "."
        artifacts[key] = path
        items = root.findall("dependencies/dependency") + root.findall("build/plugins/plugin")
        deps[path] = [
            (
                group
                if (item.findtext("groupId") or "") in ("${project.groupId}", "${pom.groupId}")
                else item.findtext("groupId"),
                item.findtext("artifactId"),
            )
            for item in items
        ]
        if (root.findtext("packaging") or "jar").strip() != "pom":
            modules.append(path)
        for item in root.findall("modules/module"):
            name = (item.text or "").strip().removeprefix("./").removesuffix("/")
            if name in ("", "."):
                raise ValueError("模块目录无效")
            visit(module_path(f"{folder}/{name}" if folder else name))

    visit("")
    ordered, visiting = [], set()

    def add(path):
        if path in visiting:
            raise ValueError("项目模块存在循环依赖")
        if path not in ordered:
            visiting.add(path)
            for key in deps[path]:
                if (dep := artifacts.get(key)) in modules:
                    add(dep)
            visiting.remove(path)
            ordered.append(path)

    for path in modules:
        add(path)
    if not ordered:
        raise ValueError("未发现可执行测试的 Maven 模块")
    return ordered


def failed_module(project, modules, log):
    """Resolve exactly one reactor artifact. Ambiguous diagnostics cannot expand write scope."""
    match = re.search(r"\[ERROR\] Failed to execute goal [^\n]+? on project ([\w.+-]+):", log)
    if not match:
        return ""
    hits = [
        path
        for path in modules
        if _read_pom(project, "" if path == "." else path).findtext("artifactId") == match[1]
    ]
    return hits[0] if len(hits) == 1 else ""


@dataclass(frozen=True)
class Fingerprint:
    all_files: str
    protected: str


def snapshot(project, destination=None, stop=None, *, protected_only=False):
    """Copy from verified descriptors. Never copy build output, hidden state or private keys."""
    folders = [""]
    count = total = 0
    digest = hashlib.sha256()
    locked = hashlib.sha256()
    while folders:
        folder = folders.pop()
        with workspace.directory(project, folder) as fd:
            for name in sorted(os.listdir(fd)):
                workspace.check_running(stop)
                rel = f"{folder}/{name}" if folder else name
                try:
                    relative(rel, project=True)
                except ValueError:
                    if "/src/test/" in "/" + rel and not name.startswith("."):
                        raise ValueError("测试目录含受保护的路径，无法完整复制测试") from None
                    continue
                count += 1
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if count > 50000:
                    raise ValueError("项目文件过多，单次最多 5 万项")
                dest = destination / rel if destination else None
                if stat.S_ISDIR(info.st_mode):
                    folders.append(rel)
                    if dest:
                        dest.mkdir()
                    continue
                protected = name == "pom.xml" or bool(
                    re.search(r"(?:^|/)src/(test[^/]*|it|integrationTest)/", rel)
                )
                if protected_only and not protected:
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError(f"项目包含链接或非常规文件，无法隔离构建 · {rel[:120]}")
                handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(handle, "rb") as source:
                    current = os.fstat(handle)
                    if (
                        workspace.revision(current) != workspace.revision(info)
                        or current.st_nlink != 1
                    ):
                        raise workspace.Conflict("复制时项目已变化")
                    total += info.st_size
                    if total > 512 * 1024**2 or info.st_size > 32 * 1024**2:
                        raise ValueError("项目超过 512 MiB 或单文件超过 32 MiB")
                    data = source.read(info.st_size + 1)
                    if len(data) != info.st_size or workspace.revision(
                        os.fstat(handle)
                    ) != workspace.revision(info):
                        raise workspace.Conflict("复制时项目已变化")
                record = rel.encode() + b"\0" + hashlib.sha256(data).digest()
                digest.update(record)
                if protected:
                    locked.update(record)
                if dest:
                    dest.write_bytes(data)
    return Fingerprint(digest.hexdigest(), locked.hexdigest())


async def capture(project, destination=None, *, protected_only=False):
    """A cancelled copy must finish before its temporary directory is reclaimed."""
    stop = threading.Event()
    task = asyncio.create_task(
        asyncio.to_thread(snapshot, project, destination, stop, protected_only=protected_only)
    )
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.gather(task, return_exceptions=True)
        raise


@dataclass(frozen=True)
class Result:
    ok: bool
    detail: str
    tests: int = 0
    repairable: bool = False
    module: str = ""


ANSI = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
SKIPPED = re.compile(
    r"\btests? (?:are |were )?skipped\b|skipping (?:execution of )?tests\b|"
    r"\b(?:Skipped|Disabled):\s*[1-9]",
    re.I,
)
FAILED = re.compile(r"\b(?:Failures|Errors):\s*[1-9]", re.I)


class BuildLog:
    """Remember test outcomes across read boundaries without retaining the complete log."""

    def __init__(self):
        self.tail = ""
        self.skipped = False
        self.failed = False

    def feed(self, chunk):
        text = self.tail + chunk.decode("utf-8", errors="replace")
        self.tail = text[-512:]
        visible = ANSI.sub("", text)
        self.skipped |= SKIPPED.search(visible) is not None
        self.failed |= FAILED.search(visible) is not None


def clean_log(raw, root=None):
    raw = ANSI.sub("", raw)
    if root:
        raw = raw.replace(str(root) + "/", "")
    raw = raw.replace(str(Path.home()) + "/", "~/")
    raw = re.sub(
        r"(?i)(?:password|passwd|token|secret|authorization|api[_-]?key)\s*[:=].*", "[已隐藏]", raw
    )
    raw = re.sub(r"(://)[^/\s@]+:[^/\s@]+@", r"\1[已隐藏]@", raw)
    raw = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", raw)
    return raw[-12000:].strip()


def _report(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 32 * 1024**2:
        raise ValueError("报告文件无效")
    return fromstring(path.read_bytes(), forbid_dtd=True)


def _evidence(root, module):
    folder = root / module_path(module) / "target"
    if folder.resolve() != folder.absolute():
        raise ValueError("报告目录含链接")
    total = 0
    for kind in ("surefire", "failsafe"):
        reports = folder / (kind + "-reports")
        if reports.is_symlink():
            raise ValueError("报告目录含链接")
        subtotal = 0
        for path in reports.glob("TEST-*.xml"):
            suite = _report(path)
            if suite.tag != "testsuite":
                raise ValueError("未知测试报告格式")
            count = int(suite.attrib["tests"])
            if (
                count < 0
                or count != len(suite.findall("testcase"))
                or any(
                    int(suite.get(k, "0")) != 0
                    for k in ("errors", "failures", "skipped", "disabled")
                )
                or any(
                    node.tag in {"failure", "error", "skipped", "flakyFailure", "flakyError"}
                    for node in suite.iter()
                )
            ):
                raise ValueError("存在失败、跳过或不完整的测试")
            subtotal += count
        if kind == "failsafe" and (summary := reports / "failsafe-summary.xml").exists():
            result = _report(summary)
            if (
                result.tag != "failsafe-summary"
                or not subtotal
                or int(result.findtext("completed", "0")) != subtotal
                or any(int(result.findtext(k, "0")) for k in ("skipped", "errors", "failures"))
            ):
                raise ValueError("集成测试报告缺失、跳过或未通过")
        total += subtotal
    if not total:
        raise ValueError("未找到本次实际执行的测试，需生成 Surefire 或 Failsafe XML 报告")
    return total


def verdict(root, modules, code, output, *, reactor=(), marks=None):
    """Zero exit alone is insufficient. Count only reports in this run's new build tree."""
    if marks is None:
        marks = BuildLog()
        marks.feed(output.encode())
    if marks.skipped:
        return Result(False, "Maven 日志显示跳过测试，已停止验收")
    log = clean_log(output, root)
    if code:
        infra = re.search(
            r"offline mode|could not resolve dependencies|non-resolvable parent|"
            r"pluginresolutionexception|no compiler is provided|invalid target release|"
            r"release version .* not supported|could not find artifact|sandbox_apply",
            log,
            re.I,
        )
        return Result(False, f"Maven 退出码 {code}\n{log}", repairable=not infra)
    if marks.failed:
        return Result(False, "Maven 日志显示测试未通过")
    total = 0
    # -am can rebuild upstream modules. Validate their fresh output without double-counting it.
    for module in dict.fromkeys([*modules, *reactor]):
        try:
            if module not in modules and not (root / module_path(module) / "target").exists():
                continue
            count = _evidence(root, module)
            if module in modules:
                total += count
        except (OSError, KeyError, *XML_ERRORS) as exc:
            reason = str(exc) if type(exc) is ValueError else "测试报告无效或不完整"
            return Result(False, f"{module} · {reason[:150]}", module=module)
    return Result(total > 0, f"验证通过，共 {total} 项测试，失败和跳过均为 0", total)


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["none", "verify", "auto"] = "none"
    executable: str = ""
    java_home: str = ""
    repository: str = ""
    retries: int = Field(default=3, ge=1, le=10)

    @field_validator("executable", "java_home", "repository")
    @classmethod
    def paths(cls, value):
        return programs.validate_path(value)


def installation(grant, project):
    homes = [
        Path(os.environ[k]) / "bin/mvn" for k in ("MAVEN_HOME", "M2_HOME") if os.environ.get(k)
    ]
    mvn = programs.executable(
        "mvn", grant.executable, project, (*homes, "/opt/homebrew/bin/mvn", "/usr/local/bin/mvn")
    )
    home = grant.java_home or os.environ.get("JAVA_HOME")
    if not home:
        try:
            home = subprocess.check_output(
                ["/usr/libexec/java_home"], text=True, timeout=8, stderr=subprocess.DEVNULL
            ).strip()
        except OSError, subprocess.SubprocessError:
            raise ValueError("未找到 JDK，请在成员设置中填写 JAVA_HOME") from None
    jdk = programs.trusted(home, project)
    if not (jdk / "bin/javac").is_file():
        raise ValueError("请配置安装了 javac 的 JDK 目录")
    repository = programs.trusted(grant.repository or "~/.m2/repository", project)
    if not repository.is_dir():
        raise ValueError("未找到 Maven 本地仓库，请先准备依赖缓存或指定仓库路径")
    return mvn, jdk, repository


def inspect_project(project, grant):
    if not project:
        raise ValueError("请先为本群绑定 Maven 项目目录")
    modules = plan(project)
    executable, jdk, repository = installation(grant, project)
    if not programs.SANDBOX.is_file():
        raise ValueError("当前系统不支持 macOS 隔离执行")
    return dict(
        modules=modules, executable=str(executable), java_home=str(jdk), repository=str(repository)
    )


async def verify(project, grant, module=None, check=None, *, protected=None):
    if not project or grant.mode == "none":
        raise ValueError("没有 Maven 项目授权")
    if check:
        await check()
    with tempfile.TemporaryDirectory(prefix="gptbot-mvn-") as temp:
        base = await asyncio.to_thread(Path(temp).resolve)
        root = base / "project"
        root.mkdir()
        fingerprint = await capture(project, root)
        if protected is not None and protected != fingerprint.protected:
            raise ValueError("运行期间 POM 或测试文件已变化，已停止验收")
        copied = await asyncio.to_thread(workspace.identify, str(root))
        modules = await asyncio.to_thread(plan, copied)
        if module is not None and module not in modules:
            raise ValueError("未知的 Maven 模块，请使用 POM 中声明的模块目录")
        mvn, jdk, repo = await asyncio.to_thread(installation, grant, project)
        settings = base / "settings.xml"
        settings.write_text("<settings><offline>true</offline></settings>")
        toolchains = base / "toolchains.xml"
        toolchains.write_text("<toolchains/>")
        env = programs.environment(base) | {
            "JAVA_HOME": str(jdk),
            "MAVEN_SKIP_RC": "true",
            "JAVA_TOOL_OPTIONS": f'"-Duser.home={base}" "-Djava.io.tmpdir={base}" -XX:-UsePerfData',
        }
        argv = [
            mvn,
            "-s",
            settings,
            "-gs",
            settings,
            "-t",
            toolchains,
            "-gt",
            toolchains,
            "-Dmaven.repo.local=" + str(repo),
            *arguments(module),
        ]
        read = [
            jdk,
            repo,
            *(
                mvn.parent.parent / item
                for item in ("bin", "lib", "boot", "conf/logging", "libexec")
            ),
        ]
        marks = BuildLog()
        code, text = await programs.run(
            programs.isolate(argv, base, read),
            root,
            env,
            check,
            seconds=programs.MAVEN_SECONDS,
            observe=marks.feed,
        )
        if check:
            await check()
        if fingerprint != await capture(project):
            raise ValueError("构建期间项目内容已变化，本轮验证作废")
        if fingerprint.protected != (await capture(copied, protected_only=True)).protected:
            raise ValueError("构建修改了副本中的 POM 或测试文件，本轮验证作废")
        result = await asyncio.to_thread(
            verdict, root, [module] if module else modules, code, text, reactor=modules, marks=marks
        )
        if result.repairable:
            target = await asyncio.to_thread(failed_module, project, modules, result.detail)
            result = replace(result, module=target)
        return result
