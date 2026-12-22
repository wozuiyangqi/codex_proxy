import pytest
from pydantic import ValidationError

from swarm.api import Person, Question, local
from swarm.db import settings


@pytest.mark.parametrize(
    "host,origin,expected",
    [
        ("localhost:8080", "http://localhost:8080", True),
        ("127.0.0.1:8080", "http://127.0.0.1:8080", True),
        ("localhost:8080", "http://127.0.0.1:8080", False),
        ("localhost:8080", "http://elsewhere.invalid", False),
        ("127.0.0.1.attacker.invalid", "http://127.0.0.1.attacker.invalid", False),
        ("localhost:8080", None, False),
    ],
)
def test_socket_origin_and_host(host, origin, expected):
    assert local({"host": host, "origin": origin}, True) == expected


def test_local_database_only(monkeypatch):
    monkeypatch.setenv("MYSQL_HOST", "remote.invalid")
    with pytest.raises(ValueError):
        settings()
    monkeypatch.setenv("MYSQL_HOST", "localhost")
    monkeypatch.setenv("MYSQL_DATABASE", "db; drop")
    with pytest.raises(ValueError):
        settings()


def test_disallow_external_command_overrides():
    with pytest.raises(ValidationError):
        Person(name="a", role="b", avatar=0, approvalPolicy="never", cwd="/")
    with pytest.raises(ValidationError):
        Question(text="abc", limit=200, request_id="e4cd2156-b21e-4d0d-b5fa-e29f1776bfc4")


def test_seven_independent_scenarios():
    from swarm.scenarios import SCENARIOS

    assert {v.role for v in SCENARIOS.values()} == {
        "CEO",
        "CTO",
        "产品经理",
        "研发工程师",
        "测试工程师",
        "前端工程师",
        "项目经理",
    }
    prompts = set()
    for scenario in SCENARIOS.values():
        members = list(scenario.members())
        assert 7 <= len(members) == len({m[0] for m in members}) <= 10
        for name, role, avatar, prompt in members:
            Person(name=name, role=role, avatar=avatar, prompt=prompt)
            assert scenario.role in prompt and role in prompt
        assert len(scenario.examples) == 3
        prompts.update(q for _, q in scenario.examples)
    assert len(prompts) == 21


@pytest.mark.parametrize("count", [0, 11, 1.5])
def test_invalid_native_count(count):
    with pytest.raises(ValidationError):
        Question(text="test", native_count=count, request_id="e4cd2156-b21e-4d0d-b5fa-e29f1776bfc4")


def test_password_and_session_protection():
    from swarm.auth import digest, hash_password, matches

    secret = "password for test"
    one, two = hash_password(secret), hash_password(secret)
    assert one != two and one.startswith("$argon2id$")
    assert matches(secret, one) and not matches(secret.strip() + "x", one)
    assert len(digest(secret)) == 64 and digest(secret) != secret
