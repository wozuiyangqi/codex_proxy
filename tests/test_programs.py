import os
import sys
from pathlib import Path

import pytest

from swarm import maven, programs
from tests.test_maven import reactor, report


@pytest.fixture
def fake_installation(tmp_path, monkeypatch):
    # Tests with a simulated child process can also run on non-macOS CI.
    monkeypatch.setattr(programs, "SANDBOX", Path(__file__))
    monkeypatch.setattr(
        maven,
        "installation",
        lambda *a: (tmp_path / "bin/mvn", tmp_path / "jdk", tmp_path / "repo"),
    )


async def test_cancel_kills_process_tree_and_checks_authority(tmp_path):
    async def revoked():
        if (tmp_path / "pid").exists():
            raise ValueError("授权已撤销")

    with pytest.raises(ValueError, match="撤销"):
        await programs.run(
            [
                sys.executable,
                "-c",
                "import os,time;open('pid','w').write(str(os.getpid()));time.sleep(30)",
            ],
            tmp_path,
            {},
            revoked,
            seconds=5,
        )
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "pid").read_text()), 0)


async def test_short_timeout_and_bounded_output(tmp_path):
    with pytest.raises(ValueError, match="超时"):
        await programs.run(
            [sys.executable, "-c", "import time;time.sleep(30)"], tmp_path, {}, seconds=0.1
        )
    code, text = await programs.run(
        [sys.executable, "-c", "print('x' * 900000); print('last error'); quit(1)"], tmp_path, {}
    )
    assert code == 1 and len(text) < 65536 and "last error" in text


async def test_stream_detects_skips_even_when_middle_of_output_is_discarded(tmp_path):
    marks = maven.BuildLog()
    code, text = await programs.run(
        [
            sys.executable,
            "-c",
            "print('x' * 100000); print('Tests are skipped.'); print('x' * 100000)",
        ],
        tmp_path,
        {},
        observe=marks.feed,
    )
    assert not code and "skipped" not in text and marks.skipped
    split = maven.BuildLog()
    split.feed(b"[WARNING] Tests run: 1, Failures: 0, Errors: 0, Skip")
    split.feed(b"ped: 1")
    assert split.skipped and not split.failed


def test_sandbox_is_mandatory(tmp_path, monkeypatch):
    monkeypatch.setattr(programs, "SANDBOX", tmp_path / "missing")
    with pytest.raises(ValueError, match="隔离"):
        programs.isolate(["mvn"], tmp_path, [])


async def test_verify_uses_new_snapshot_and_no_ambient_secrets(
    tmp_path, monkeypatch, fake_installation
):
    project = reactor(tmp_path / "project")
    report(tmp_path / "project", "app")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/secret")
    monkeypatch.setenv("MAVEN_OPTS", "-Dmaven.test.skip=true")
    monkeypatch.setenv("MYSQL_PASSWORD", "secret")
    seen = []

    async def fake(args, cwd, env, check, **limits):
        assert args[-2:] == ["clean", "verify"] and "-am" in args
        assert (
            "MYSQL_PASSWORD" not in env and "MAVEN_OPTS" not in env and "SSH_AUTH_SOCK" not in env
        )
        assert not (cwd / "app/target").exists()
        assert cwd != Path(project["path"]) and (cwd / "app/pom.xml").exists()
        seen.append(cwd)
        if len(seen) == 1:
            report(cwd, "app")
        return 0, "ok"

    monkeypatch.setattr(programs, "run", fake)
    first = await maven.verify(project, maven.Grant(mode="verify"), "app")
    assert first.ok
    second = await maven.verify(project, maven.Grant(mode="verify"), "app")
    assert not second.ok and not any(path.exists() for path in seen)


async def test_no_unbound_or_unknown_module(tmp_path):
    project = reactor(tmp_path)
    with pytest.raises(ValueError, match="授权"):
        await maven.verify(project, maven.Grant(), "app")
    with pytest.raises(ValueError, match="模块"):
        await maven.verify(project, maven.Grant(mode="verify"), "other")


async def test_discard_build_on_external_change(tmp_path, monkeypatch, fake_installation):
    root = tmp_path / "reactor"
    project = reactor(root)

    async def change(argv, cwd, *args, **kw):
        report(cwd, "app")
        (root / "app/pom.xml").write_text("replaced")
        return 0, "BUILD SUCCESS"

    monkeypatch.setattr(programs, "run", change)
    with pytest.raises(ValueError, match="变化"):
        await maven.verify(project, maven.Grant(mode="verify"), "app")


async def test_changed_tests_between_attempts_or_inside_copy_cannot_pass(
    tmp_path, monkeypatch, fake_installation
):
    root = tmp_path / "reactor"
    project = reactor(root)
    target = "app/src/test/java/OriginalTest.java"
    (root / target).parent.mkdir(parents=True)
    (root / target).write_text("existing")
    guard = maven.snapshot(project).protected
    called = []

    async def change(argv, cwd, *args, **kw):
        called.append(1)
        (cwd / target).write_text("modified")
        report(cwd, "app")
        return 0, "BUILD SUCCESS"

    monkeypatch.setattr(programs, "run", change)
    grant = maven.Grant(mode="auto")
    with pytest.raises(ValueError, match="测试"):
        await maven.verify(project, grant, "app", protected=guard)
    (root / target).write_text("externally modified")
    with pytest.raises(ValueError, match="测试"):
        await maven.verify(project, grant, "app", protected=guard)
    assert len(called) == 1


def test_finder_can_discover_maven_from_explicit_home_without_shell_profile(tmp_path, monkeypatch):
    home = tmp_path / "tools/apache-maven"
    binary = home / "bin/mvn"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\nexit 0")
    binary.chmod(0o700)
    jdk = tmp_path / "jdk"
    (jdk / "bin").mkdir(parents=True)
    (jdk / "bin/javac").touch()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("MAVEN_HOME", str(home))
    monkeypatch.setattr(programs.shutil, "which", lambda *_: None)
    project = reactor(tmp_path / "source")
    grant = maven.Grant(mode="verify", java_home=str(jdk), repository=str(repo))
    assert maven.installation(grant, project)[0] == binary


async def test_native_and_normal_limits_cover_a_full_build(monkeypatch, tmp_path):
    import asyncio
    from types import SimpleNamespace

    from swarm.codex import Codex
    from tests.test_engine import create

    seen = {}

    async def rpc(method, params):
        if method == "config/read":
            return {"config": {}}
        seen.update(params)
        return {"modelProvider": "openai"}

    client = Codex()
    client.work = SimpleNamespace(name=str(tmp_path))
    client.bridge_url = "http://127.0.0.1:10000"
    client.bridge_writes = ("swarm_maven",)
    monkeypatch.setattr(client, "rpc", rpc)
    await client.start(native=True)
    assert seen["config"]["mcp_servers"]["swarm"]["tool_timeout_sec"] > 1200
    job = create(1, "native")
    async with asyncio.timeout(600) as timer:
        job.screen_timer = timer
        job.build_progress()
        await asyncio.sleep(0)
        assert timer.when() - asyncio.get_running_loop().time() > 1200
