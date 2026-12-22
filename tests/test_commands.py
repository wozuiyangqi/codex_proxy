"""Capability boundaries for the bounded command and MySQL adapters."""

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from swarm import api, capabilities, commands, workspace
from swarm.mysql_work import parse
from tests.test_features import OTHER
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401


def test_no_capabilities_by_default_and_shell_requires_read():
    for mode in ("none", "read", "auto", "develop"):
        p = dict(access=mode)
        assert not (set(commands.TOOLS) & set(capabilities.allowed(p, [])))
    base = dict(name="记录", role="后端", avatar=1)
    with pytest.raises(ValidationError):
        api.Person(**base, shell="read")
    with pytest.raises(ValidationError):
        api.Person(**base, database={"mode": "confirm", "name": "mysql"})
    p = api.Person(
        **base,
        access="read",
        shell="confirm",
        database=dict(mode="read", name="sales", port=3306, user="dev"),
    ).model_dump()
    assert set(commands.TOOLS) <= set(capabilities.allowed(p, []))
    assert "3306" not in capabilities.directions(p, [])
    assert "不再要求用户在聊天里确认" in capabilities.directions(p, [])


@pytest.mark.parametrize(
    "bad",
    [
        "rm -rf .",
        "cat .env",
        "cat ../secrets",
        "cat /etc/hosts",
        "sudo ls",
        "echo abc > query.sql",
        "curl https://example.org",
        "sh -c 'pwd'",
        "mysql -uroot -pbad",
        "mysql -e 'SELECT 1' && ls",
        "mysql < ../test.sql",
        "mysql < .env",
        "mysql < scratch.txt",
        "find . -exec pwd",
        "ls; pwd",
        "python -c 'pass'",
        "cat $(echo hi)",
        "grep -rn test .",
        "cat --version",
        "head -n 9999990 a",
        "pwd\nls",
        "ls -l /",
        "cat .git/config",
        "mysql --host=example.org -e 'SHOW TABLES'",
    ],
)
def test_rejects_unregistered_programs_compounds_options_and_paths(bad):
    with pytest.raises(ValueError):
        commands.command(bad)


def test_restricted_shell_reads_only_permitted_data(tmp_path):
    project = workspace.identify(str(tmp_path.resolve()))
    (tmp_path / "订单表.sql").write_text("订单\nitems\n")
    (tmp_path / ".env").write_text("forbidden\n")
    (tmp_path / "alias").symlink_to(tmp_path / ".env")

    def run(line):
        return commands.run(commands.command(line), project)

    assert "订单" in run("head -n 1 订单表.sql") and "items" not in run("head -n 1 订单表.sql")
    assert "2" in run("wc -l 订单表.sql")
    assert "2:items" in run("grep -n items 订单表.sql")
    assert "订单表.sql" in run("ls") and ".env" not in run("ls") and "alias" not in run("ls")
    with pytest.raises((ValueError, OSError)):
        run("cat alias")
    assert commands.command("mysql < 订单表.sql").path == "订单表.sql"
    assert commands.command("mysql -e 'SHOW TABLES'").sql == "SHOW TABLES"


@pytest.mark.parametrize(
    "value",
    [
        "SELECT * FROM users",
        "SELECT COUNT(*) FROM mysql.user",
        "SHOW DATABASES",
        "USE test",
        "DELETE FROM t",
        "UPDATE t SET x=0",
        "DROP TABLE foo",
        "TRUNCATE TABLE foo",
        "RENAME TABLE x TO y",
        "CREATE TABLE foo LIKE users",
        "CREATE TABLE x AS SELECT 1",
        "CREATE TABLE mysql.user (id int)",
        "CREATE TABLE ok (id INT); DROP TABLE ok",
        "CREATE TABLE t (x CHAR(4)) DATA DIRECTORY='/tmp'",
        "CREATE TABLE t (x VARCHAR(10) DEFAULT (UUID()))",
        "ALTER TABLE a DROP x",
        "ALTER TABLE a ADD x INT NOT NULL",
        "CREATE TABLE a (n INT /*! ENGINE=MyISAM */)",
        "CREATE TABLE a (n INT, n VARCHAR(255))",
        "CREATE TABLE a (id INT) ENGINE=MyISAM",
        "CREATE UNIQUE INDEX idx ON t(x)",
        "ALTER TABLE x RENAME TO y",
        "SHOW CREATE TABLE a.b",
        "DESCRIBE t;SELECT 1",
        "SHOW TABLES /*annotation*/",
        "CREATE TABLE t (id INT) SELECT 1",
        "CREATE TABLE t (id INT,KEY k (unknown))",
        "CREATE TABLE swarm_reports (name VARCHAR(10))",
        "CREATE TABLE ab (x INT DEFAULT 10) COLLATE=fake",
        "SHOW TABLES; --",
        "SET GLOBAL foo=1",
    ],
)
def test_sql_accepts_only_bounded_metadata_and_additive_changes(value):
    with pytest.raises(ValueError):
        parse(value)


def test_ddl_outputs_a_single_canonical_statement():
    table = parse("""CREATE TABLE IF NOT EXISTS orders (
      id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
      customer_id BIGINT UNSIGNED NOT NULL,
      amount DECIMAL(12,2) NOT NULL DEFAULT 0.00 COMMENT '金额',
      order_no VARCHAR(32) NOT NULL,
      created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
      UNIQUE KEY uk_no(order_no), INDEX idx_customer(customer_id,created_at)
      ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='订单';""")
    assert table.write and table.table == "orders"
    assert "CREATE TABLE " in table.sql and "\x60orders\x60" in table.sql and "InnoDB" in table.sql
    assert parse(table.sql).sql == table.sql
    column = parse("ALTER TABLE orders ADD COLUMN note VARCHAR(80) NULL;")
    assert column.write and "ALGORITHM=INSTANT" in column.sql
    index = parse("CREATE INDEX idx_date ON orders(created_at)")
    assert index.write and "LOCK=NONE" in index.sql
    for query in (
        "show tables",
        "desc orders",
        "SHOW INDEX FROM orders",
        "show create table orders;",
        "SELECT COUNT(*) FROM orders",
    ):
        assert not parse(query).write


async def test_approval_is_one_shot_isolated_and_stops_without_execution():
    seen = []

    async def flush(m, _):
        seen.append(m["steps"][0].copy())

    job = SimpleNamespace(stopping=False, ignored=set(), flush=flush)
    gate = commands.Controller(job)
    s = dict(status="running")
    m = dict(id=1, member=2, status="running", steps=[s])
    pending = asyncio.create_task(gate.review(m, s))
    await asyncio.sleep(0)
    token = s["command_request"]
    gate.decide(token, True)
    with pytest.raises(ValueError):
        gate.decide(token, True)
    await pending
    waiting = asyncio.create_task(gate.review(m, s))
    await asyncio.sleep(0)
    gate.cancel(m)
    with pytest.raises(ValueError):
        await waiting
    assert not gate.pending and "command_request" not in s


def test_database_secrets_never_echo_and_non_admin_cannot_connect(web):
    c, url = web
    body = dict(name="mysql", user="dev", password="not-a-password", port=3306)
    response = c.put(url + "/database", json=body)
    assert response.status_code == 422 and body["password"] not in response.text
    assert (c.get(url + "/database").json()) == {"connected": False}
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    own = c.post("/api/rooms", json=dict(name="另一个群")).json()["id"]
    ownurl = f"/api/rooms/{own}"
    assert c.get(url + "/database").status_code == 404
    assert c.put(ownurl + "/database", json=body | dict(name="sample_db")).status_code == 403
    assert (
        c.post(
            ownurl + "/members",
            json=dict(
                name="脚本",
                role="测试",
                avatar=2,
                database=dict(mode="read", name="sample_db", port=3306, user="dev"),
            ),
        ).status_code
        == 403
    )


@pytest.mark.parametrize(
    "tool,args,requires",
    [
        ("swarm_shell", {"command": "wc -l orders.sql"}, False),
        ("swarm_shell", {"command": "mysql -e 'SHOW TABLES'"}, False),
        ("swarm_database", {"sql": "DESCRIBE orders"}, False),
        ("swarm_shell", {"command": "mysql < orders.sql"}, True),
        ("swarm_database", {"sql": "CREATE TABLE orders (id BIGINT)"}, True),
    ],
)
def test_auto_mode_only_rechecks_potential_changes(tool, args, requires):
    from swarm.supervision import auto_review

    assert auto_review(tool, args) == requires
    assert auto_review("swarm_write_file", {"content": "x", "path": "a.txt"})


async def test_expired_login_forgets_target_and_voids_all_requests():
    from swarm import mysql_work
    from swarm.db import now

    login = mysql_work.Login(name="orders", port=3306, user="agent", password="never-echo")
    store = SimpleNamespace(
        database_links={1: mysql_work.Target(login, "session", expires=now() - 1)}
    )
    assert mysql_work.connection(store, 1, "session") is None
    assert not store.database_links

    async def flush(m, _):
        pass

    job = SimpleNamespace(stopping=False, ignored=set(), flush=flush)
    gate = commands.Controller(job)
    m = dict(id=123, member=4, status="running")
    step = dict(operation="ddl", preview="CREATE TABLE orders")
    pending = asyncio.create_task(gate.review(m, step))
    await asyncio.sleep(0)
    token = step["command_request"]
    gate.revoke(database_only=True)
    with pytest.raises(ValueError):
        gate.decide(token, True)
    with pytest.raises(ValueError):
        await pending
    assert "command_request" not in step and "approved" in step and not step["approved"]
