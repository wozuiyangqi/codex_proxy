"""Drive the real rooms API, callback queue and member file tools without spending quota."""

import time
from uuid import uuid4

import pytest
from pydantic import ValidationError

from swarm import api, capabilities, engine, maven
from tests.test_features import web as web
from tests.test_maven import reactor
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_supervision import Pair

PERSON = dict(
    name="实现者", role="后端", avatar=2, access="auto", maven=dict(mode="auto", retries=2)
)


def test_maven_permission_is_independent_of_shell():
    with pytest.raises(ValidationError):
        api.Person(**(PERSON | {"access": "read"}))
    with pytest.raises(ValidationError):
        api.Person(**(PERSON | {"access": "none", "maven": {"mode": "verify"}}))
    p = api.Person(**PERSON).model_dump()
    assert "swarm_maven" in capabilities.allowed(p, [])
    assert "swarm_shell" not in capabilities.allowed(p, [])
    assert "swarm_maven" not in capabilities.allowed({"access": "develop", "shell": "read"}, [])


def bind(web, root, person=PERSON):
    c, url = web
    c.put(url + "/workspace", json=dict(path=str(root.resolve()))).raise_for_status()
    response = c.post(url + "/members", json=person)
    assert response.status_code == 200, response.text[:160]
    return response.json()["id"]


def start(web, mid, **kw):
    c, url = web
    return c.post(
        url + "/messages",
        json={
            "request_id": str(uuid4()),
            "mode": "maven",
            "text": "保持接口不变",
            "members": [mid],
        }
        | kw,
    )


def finish(web):
    c, url = web
    for _ in range(400):
        body = c.get(url).json()
        if not body["busy"]:
            return body["messages"]
        time.sleep(0.02)
    raise AssertionError("Maven batch did not finish")


class Developer(Pair):
    async def turn(self, tid, prompt, effort=None, **kw):
        self.inputs.append(prompt)
        turn = f"turn-{tid}"
        self.say(tid, turn, "我说测试通过")
        return turn


def scenario(monkeypatch, results, agent=None):
    monkeypatch.setattr(maven, "installation", lambda *a: ("mvn", "jdk", "repo"))
    monkeypatch.setattr(maven.programs, "SANDBOX", maven.Path(__file__))
    agent = agent or Developer()
    monkeypatch.setattr(engine, "Codex", lambda: agent)
    builds = []

    async def verify(project, grant, module=None, check=None, **kw):
        await check()
        builds.append(module)
        return results.pop(0)

    monkeypatch.setattr(maven, "verify", verify)
    return builds, agent


PASS = maven.Result(True, "执行 1 项测试", 1)
FAIL = maven.Result(False, "Sample.java:23 编译错误", repairable=True)


def test_auto_repairs_same_module_until_real_pass_and_rechecks_all(web, tmp_path, monkeypatch):
    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root)
    builds, agent = scenario(monkeypatch, [FAIL, FAIL, PASS, PASS, PASS])
    start(web, mid).raise_for_status()
    rows = finish(web)
    assert builds == ["components/core"] * 3 + ["app", None]
    assert len(agent.inputs) == 2 and all("Sample.java:23" in p for p in agent.inputs)
    assert "components/core" in agent.inputs[0]
    assert all(
        not (
            {"swarm_maven", "swarm_ssh", "swarm_shell", "swarm_run_check"}
            & {tool["name"] for tool in call["tools"]}
        )
        for call in agent.threads
    )
    assert rows[1]["status"] == "done" and "全量验证通过" in rows[1]["content"]
    assert rows[0]["report"]["chain"]["mode"] == "maven"


def test_no_next_module_after_repair_budget_or_missing_test_report(web, tmp_path, monkeypatch):
    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root)
    builds, agent = scenario(monkeypatch, [FAIL] * 3)
    start(web, mid).raise_for_status()
    rows = finish(web)
    assert builds == ["components/core"] * 3 and len(agent.inputs) == 2
    assert rows[1]["status"] == "failed" and "2 次" in rows[1]["detail"]
    builds, agent = scenario(monkeypatch, [maven.Result(False, "缺少测试报告")])
    start(web, mid).raise_for_status()
    rows = finish(web)
    assert builds == ["components/core"] and not agent.inputs
    assert rows[-1]["status"] == "failed" and "测试报告" in rows[-1]["content"]


def test_full_reactor_failure_cannot_be_reported_as_success(web, tmp_path, monkeypatch):
    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root)
    builds, agent = scenario(monkeypatch, [PASS, PASS, maven.Result(False, "全量回归失败")])
    start(web, mid, maven_change=True).raise_for_status()
    rows = finish(web)
    assert builds == ["components/core", "app", None] and len(agent.inputs) == 2
    assert rows[1]["status"] == "failed" and "全量回归失败" in rows[1]["content"]


def test_no_implicit_grant_or_mixing_members(web, tmp_path):
    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root, PERSON | {"maven": {"mode": "verify"}})
    assert start(web, mid).status_code == 422
    assert start(web, mid, members=[mid, mid]).status_code == 422
    assert start(web, mid, mode="parallel", maven_change=True).status_code == 422
    c, url = web
    second = tmp_path / "other"
    second.mkdir()
    c.put(url + "/workspace", json=dict(path=str(second.resolve()))).raise_for_status()
    assert (
        next(p for p in c.get(url).json()["members"] if p["id"] == mid)["maven"]["mode"] == "none"
    )


def test_write_tools_cannot_edit_tests_or_other_modules(web, tmp_path, monkeypatch):
    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root)
    paths = [
        "components/core/src/test/java/SkipTest.java",
        "app/src/main/java/Other.java",
        "components/core/src/main/java/Allowed.java",
    ]

    class Writer(Developer):
        async def turn(self, tid, prompt, effort=None, **kw):
            turn = "try-write"
            for path in paths:
                self.tool(tid, turn, "write_file", path=path, content="class Allowed {}")
            self.say(tid, turn, "已提交修改")
            return turn

    builds, agent = scenario(monkeypatch, [FAIL, PASS, PASS, PASS], Writer())
    start(web, mid).raise_for_status()
    rows = finish(web)
    assert [future.result()[2] for future in agent.answers] == [False, False, True]
    assert not any((root / path).exists() for path in paths[:2])
    assert (root / paths[2]).read_text() == "class Allowed {}"
    assert rows[1]["status"] == "done"


def test_preview_checks_paths_and_lists_modules_without_building(web, tmp_path, monkeypatch):
    root = tmp_path / "reactor"
    reactor(root)
    bind(web, root)
    c, url = web
    commands = []
    monkeypatch.setattr(maven.programs, "SANDBOX", maven.Path(__file__))
    monkeypatch.setattr(maven.programs, "run", lambda *a, **kw: commands.append(a))
    monkeypatch.setattr(
        maven,
        "installation",
        lambda *a: (tmp_path / "bin/mvn", tmp_path / "jdk", tmp_path / "repo"),
    )
    result = c.post(url + "/maven/check", json={"mode": "auto"})
    assert result.status_code == 200
    assert result.json()["modules"] == ["components/core", "app"] and not commands
    assert result.json()["executable"].endswith("bin/mvn")


def test_rebuilt_dependency_failure_returns_to_prior_module_then_resumes(
    web, tmp_path, monkeypatch
):
    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root)
    core = "components/core"
    regression = maven.Result(False, "CoreTest regression", repairable=True, module=core)
    builds, agent = scenario(monkeypatch, [PASS, regression, PASS, PASS, PASS])
    start(web, mid, maven_change=True).raise_for_status()
    rows = finish(web)
    assert builds == [core, "app", core, "app", None]
    assert len(agent.inputs) == 3  # The user's requested refactor ran just once per module.
    assert "CoreTest regression" in agent.inputs[-1] and core in agent.inputs[-1]
    assert rows[1]["status"] == "done" and rows[1]["steps"][1]["recovered"]


def test_failure_cannot_jump_ahead_to_an_unverified_module(web, tmp_path, monkeypatch):
    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root)
    wrong = maven.Result(False, "unexpected module", repairable=True, module="app")
    builds, agent = scenario(monkeypatch, [wrong])
    start(web, mid).raise_for_status()
    rows = finish(web)
    assert builds == ["components/core"] and not agent.inputs
    assert rows[1]["status"] == "failed"


def test_full_build_regression_repaired_only_in_identified_module(web, tmp_path, monkeypatch):
    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root)
    builds, agent = scenario(
        monkeypatch,
        [
            PASS,
            PASS,
            maven.Result(False, "AppTest failed", repairable=True, module="app"),
            PASS,
            PASS,
        ],
    )
    start(web, mid).raise_for_status()
    rows = finish(web)
    assert builds == ["components/core", "app", None, "app", None]
    assert len(agent.inputs) == 1 and "AppTest failed" in agent.inputs[0]
    assert rows[1]["status"] == "done"


def test_manual_verify_tool_returns_machine_evidence(web, tmp_path, monkeypatch):
    from tests.test_commands_mysql import Operation

    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root, PERSON | {"maven": {"mode": "verify"}})
    builds, _ = scenario(monkeypatch, [PASS], Operation("maven", {"module": "app"}))
    start(web, mid, mode="parallel").raise_for_status()
    row = finish(web)[-1]
    assert builds == ["app"] and "执行 1 项测试" in row["content"]
    assert row["steps"][0]["operation"] == "maven"
    builds, _ = scenario(monkeypatch, [], Operation("maven", {"module": "-DskipTests"}))
    start(web, mid, mode="parallel").raise_for_status()
    assert finish(web)[-1]["steps"][0]["status"] == "failed" and not builds


def test_finished_status_keeps_distinct_role_and_resolved_history(web, tmp_path, monkeypatch):
    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root)
    scenario(monkeypatch, [FAIL, PASS, PASS, PASS])
    start(web, mid).raise_for_status()
    status = finish(web)[1]
    assert status["role"] == "无人值守验收"
    assert status["steps"][0]["status"] == "failed"
    assert status["steps"][0]["recovered"] is True
    assert status["detail"] not in status["content"] or not status["detail"]


@pytest.mark.parametrize("action", ["stop", "logout", "member"])
def test_stop_logout_or_remove_interrupts_active_maven(web, tmp_path, monkeypatch, action):
    import asyncio
    import threading

    from tests.test_features import USER

    root = tmp_path / "reactor"
    reactor(root)
    mid = bind(web, root)
    scenario(monkeypatch, [])
    started, ended = threading.Event(), threading.Event()
    calls = []

    async def pause(project, grant, module=None, check=None, **kw):
        calls.append(module)
        await check()
        started.set()
        try:
            await asyncio.sleep(100)
        finally:
            ended.set()

    monkeypatch.setattr(maven, "verify", pause)
    start(web, mid).raise_for_status()
    c, url = web
    assert started.wait(4)
    if action == "stop":
        c.post(url + "/stop").raise_for_status()
    elif action == "member":
        c.delete(url + f"/members/{mid}").raise_for_status()
    else:
        c.post("/api/auth/logout").raise_for_status()
        c.post("/api/auth/login", json=USER).raise_for_status()
    assert ended.wait(3) and calls == ["components/core"]
    assert finish(web)[1]["status"] == "stopped"
