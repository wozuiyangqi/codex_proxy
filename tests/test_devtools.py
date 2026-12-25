import os
import ssl

import pytest
from pydantic import ValidationError

from swarm import api, capabilities, devtools, engine, mysql_work, programs
from tests.test_commands_mysql import Operation
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_unattended import bind, finish, start

SSH = {"mode": "read", "host": "staging.example.org", "user": "reader", "port": 2222}
CONDA = {"mode": "run", "environment": "demo"}
PERSON = dict(name="运维", role="开发", avatar=1, access="read", ssh=SSH, conda=CONDA)


def test_distinct_bound_permissions_and_no_implicit_privilege():
    assert not set(devtools.TOOLS) & set(
        capabilities.allowed(dict(access="develop", shell="read"), [])
    )
    person = api.Person(**PERSON).model_dump()
    assert set(devtools.TOOLS) <= set(capabilities.allowed(person, []))
    assert "staging.example.org" not in capabilities.directions(person, [])
    with pytest.raises(ValidationError):
        api.Person(**(PERSON | {"access": "none"}))
    with pytest.raises(ValidationError):
        api.Person(**(PERSON | {"conda": CONDA | {"environment": "../env"}}))
    with pytest.raises(ValidationError):
        api.Person(**(PERSON | {"ssh": SSH | {"user": "-F"}}))


@pytest.mark.parametrize(
    "host",
    [
        "-oProxyCommand=x",
        "admin@host",
        "example.org:22",
        "http://127.0.0.1",
        "a b",
        "bad\nhost",
        ".",
        "foo;ls",
    ],
)
def test_invalid_targets_never_reach_driver(host):
    with pytest.raises(ValidationError):
        devtools.SshGrant(**(SSH | {"host": host}))
    with pytest.raises(ValidationError):
        mysql_work.Login(host=host, name="sales", user="demo", password="x")


def test_ssh_only_uses_bound_destination_and_known_hosts():
    grant = devtools.SshGrant(**SSH)
    args = devtools.ssh_arguments(grant, "df -h")
    assert args[0] == "/usr/bin/ssh" and args[-2:] == ["staging.example.org", "df -h"]
    assert "StrictHostKeyChecking=yes" in args and "BatchMode=yes" in args
    assert "ClearAllForwardings=yes" in args and "ForwardAgent=no" in args
    for bad in ("sudo ls", "pwd && id", "cat ~/.ssh/id_rsa", "df -h\npwd", "ssh other", "ls /"):
        with pytest.raises(ValueError):
            devtools.ssh_arguments(grant, bad)


def test_conda_only_accepts_fixed_actions_for_bound_environment():
    grant = devtools.CondaGrant(**CONDA)
    args = devtools.conda_arguments(grant, "pytest")
    assert "demo" in args and args[-3:] == ["python", "-m", "pytest"]
    for bad in ("install", "pip", "python -c 'pass'", "list -n other", "pytest -k x"):
        with pytest.raises(ValueError):
            devtools.conda_arguments(grant, bad)
    with pytest.raises(ValueError):
        devtools.conda_arguments(devtools.CondaGrant(mode="read", environment="demo"), "pytest")


def test_remote_database_host_is_part_of_authorization():
    login = mysql_work.Login(
        host="db.example.org", name="sales", user="dev", password="not-in-view"
    )
    target = mysql_work.Target(login, session="test")
    grant = mysql_work.Grant(mode="read", name="sales", user="dev")
    assert not target.matches(grant)
    assert target.matches(grant.model_copy(update=dict(host=login.host)))
    assert target.public()["host"] == "db.example.org" and "not-in-view" not in str(target.public())
    assert "db.example.org" in target.summary


async def test_remote_mysql_requires_verified_tls_before_authentication(monkeypatch):
    seen = []

    async def server_without_tls(conn):
        seen.append(conn._ssl_context)
        conn.server_capabilities = 0
        await conn._request_authentication()

    monkeypatch.setattr(mysql_work.RemoteConnection, "_connect", server_without_tls)
    login = mysql_work.Login(host="db.example.org", name="sales", user="dev", password="hidden")
    with pytest.raises(ValueError, match="TLS"):
        async with mysql_work.Target(login, session="test").cursor():
            pytest.fail("no connection without TLS")
    assert seen[0].check_hostname and seen[0].verify_mode == ssl.CERT_REQUIRED


def test_dispatch_uses_authorized_member_and_sanitized_cli(monkeypatch, web, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    mid = bind(web, root, PERSON)
    calls = []

    async def fake(argv, cwd, env, check, **kw):
        await check()
        assert not {"MYSQL_PASSWORD", "JAVA_TOOL_OPTIONS"} & env.keys()
        calls.append(argv)
        return 0, "disk free 80%\ntoken=secret-value"

    monkeypatch.setattr(programs, "run", fake)
    monkeypatch.setattr(engine, "Codex", lambda: Operation("ssh", {"command": "df -h"}))
    start(web, mid, mode="parallel").raise_for_status()
    row = finish(web)[-1]
    assert calls and calls[0][-2] == SSH["host"] and "disk free" in row["content"]
    assert row["steps"][0]["operation"] == "ssh" and "secret-value" not in row["content"]
    monkeypatch.setattr(
        engine, "Codex", lambda: Operation("ssh", {"command": "df -h", "host": "other"})
    )
    start(web, mid, mode="parallel").raise_for_status()
    assert finish(web)[-1]["steps"][0]["status"] == "failed" and len(calls) == 1


def test_unattended_diagnostics_are_explicit_and_limited_to_read_only(web, tmp_path, monkeypatch):
    from tests.test_maven import reactor
    from tests.test_unattended import FAIL, PASS, scenario
    from tests.test_unattended import PERSON as EDITOR

    root = tmp_path / "proj"
    reactor(root)
    mid = bind(web, root, PERSON | EDITOR | {"access": "develop"})
    for opt_in in (False, True):
        builds, agent = scenario(monkeypatch, [FAIL, PASS, PASS, PASS])
        start(web, mid, maven_diagnostics=opt_in).raise_for_status()
        assert finish(web)[-1]["status"] == "done"
        tools = {spec["name"] for spec in agent.threads[0]["tools"]}
        assert ("swarm_ssh" in tools) is opt_in and ("swarm_conda" in tools) is opt_in
        assert not (tools & {"swarm_shell", "swarm_run_check", "swarm_maven"})
        assert builds[-1] is None
    assert start(web, mid, mode="parallel", maven_diagnostics=True).status_code == 422


def test_diagnostics_dont_run_conda_tests_or_bypass_ssh_approval(web, tmp_path, monkeypatch):
    from tests.test_maven import reactor
    from tests.test_unattended import FAIL, PASS, scenario
    from tests.test_unattended import PERSON as EDITOR

    root = tmp_path / "proj"
    reactor(root)
    mid = bind(web, root, PERSON | EDITOR | {"ssh": SSH | {"mode": "confirm"}})
    calls = []

    async def fake(*args, **kwargs):
        calls.append(args)
        return 0, "ok"

    monkeypatch.setattr(devtools, "conda", fake)
    _, agent = scenario(
        monkeypatch, [FAIL, PASS, PASS, PASS], Operation("conda", {"action": "pytest"})
    )
    start(web, mid, maven_diagnostics=True).raise_for_status()
    assert finish(web)[-1]["steps"][0]["status"] == "failed"
    assert not calls and "swarm_ssh" not in {t["name"] for t in agent.threads[0]["tools"]}


def test_ssh_approval_is_single_use_and_cannot_retarget(web, tmp_path, monkeypatch):
    import time

    root = tmp_path / "demo"
    root.mkdir()
    c, url = web
    mid = bind(web, root, PERSON | {"ssh": SSH | {"mode": "confirm"}})
    calls = []

    async def fake(argv, cwd, env, check, **kwargs):
        await check()
        calls.append(argv[-2:])
        return 0, "result"

    monkeypatch.setattr(programs, "run", fake)
    monkeypatch.setattr(engine, "Codex", lambda: Operation("ssh", {"command": "pwd"}))
    for decision in (False, True):
        start(web, mid, mode="parallel").raise_for_status()
        for _ in range(150):
            row = c.get(url).json()["messages"][-1]
            if (row.get("steps") or [{}])[0].get("command_request"):
                break
            time.sleep(0.02)
        step = row["steps"][0]
        assert step["scope"] == "reader@staging.example.org:2222" and step["preview"] == "pwd"
        assert not calls
        route = url + "/commands/" + step["command_request"]
        c.post(route, json={"approve": decision}).raise_for_status()
        finish(web)
        assert c.post(route, json={"approve": True}).status_code == 409
    assert calls == [[SSH["host"], "pwd"]]


@pytest.mark.skipif(os.getenv("SWARM_MYSQL_TESTS") != "1", reason="opt-in temporary MySQL schema")
def test_unattended_database_diagnostics_cannot_send_ddl(web, tmp_path, monkeypatch):
    from tests.mysql_sandbox import temporary_schema
    from tests.test_maven import reactor
    from tests.test_unattended import FAIL, PASS, scenario
    from tests.test_unattended import PERSON as EDITOR

    root = tmp_path / "mysql"
    reactor(root)
    c, url = web
    with temporary_schema() as (cfg, cur):
        cur.execute("CREATE TABLE sample (id INT PRIMARY KEY)")
        c.put(url + "/database", json=cfg).raise_for_status()
        who = {k: cfg[k] for k in ("user", "name", "port")}
        mid = bind(web, root, EDITOR | {"database": {"mode": "confirm", **who}})
        for sql, ok in [
            ("SHOW TABLES", True),
            ("CREATE TABLE other (id BIGINT PRIMARY KEY)", False),
        ]:
            _, agent = scenario(
                monkeypatch, [FAIL, PASS, PASS, PASS], Operation("database", {"sql": sql})
            )
            start(web, mid, maven_diagnostics=True).raise_for_status()
            rows = finish(web)
            assert agent.answers[0].result()[2] is ok and rows[1]["status"] == "done"
        cur.execute("SHOW TABLES")
        assert cur.fetchall() == (("sample",),)


def test_supervision_receives_tool_summary_without_secrets_or_missing_paths():
    from swarm import supervision

    assert "Maven" in supervision.operation("swarm_maven", {"module": "app"})
    assert "Conda" in supervision.operation("swarm_conda", {"action": "pytest"})
    assert "SSH" in supervision.operation("swarm_ssh", {"command": "pwd"})
    assert not supervision.auto_review("swarm_ssh", {"command": "uptime"})
    assert not supervision.auto_review("swarm_conda", {"action": "list"})
    assert supervision.auto_review("swarm_conda", {"action": "pytest"})
    assert supervision.auto_review("swarm_maven", {"module": ""})
    for tool, args in [
        ("swarm_conda", {"action": "run -c bad"}),
        ("swarm_ssh", {"command": "cat /file"}),
        ("swarm_maven", {"module": "-DskipTests"}),
    ]:
        with pytest.raises(ValueError):
            supervision.operation(tool, args)
