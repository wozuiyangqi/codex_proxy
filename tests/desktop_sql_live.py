"""Opt-in: signed-in Codex, embedded application and scoped one-off MySQL target.

Only two exact command forms can be approved. The test cannot accept a command against
an existing project or a named application, system or business schema.
"""

import asyncio
import json
import re
import secrets
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from websockets.asyncio.client import connect

from swarm import schema_sql
from tests.desktop_live import server
from tests.mysql_sandbox import temporary_schema

DDL = "CREATE TABLE orders (id BIGINT PRIMARY KEY, amount DECIMAL(12,2) NOT NULL) ENGINE=InnoDB;"
canonical = schema_sql.parse(DDL).sql


async def design_only(c, base, rid, mid):
    """A successful read approval should not cause a second conversational gate."""
    url = f"/api/rooms/{rid}"
    prompt = (
        "设计订单数据库的示例。后端先用受限 Shell 执行一次 wc -l orders.sql 核对行数，等我审批。"
        "然后在聊天里用 sql 代码块交付只有 id 主键的 orders 建表示例并附行数。只读，不改文件，不执行 SQL。"
    )
    request_id = str(uuid4())
    seen = set()
    async with connect(
        base.replace("http", "ws") + "/ws",
        origin=base,
        additional_headers={"Cookie": "swarm_session=" + c.cookies["swarm_session"]},
        proxy=None,
    ) as ws:
        (
            await c.post(
                url + "/messages",
                json=dict(mode="auto", members=[], text=prompt, request_id=request_id),
            )
        ).raise_for_status()
        async with asyncio.timeout(210):
            while True:
                e = json.loads(await ws.recv())
                if e.get("room") != rid:
                    continue
                if e["type"] == "busy" and not e["data"]:
                    break
                if e["type"] != "message":
                    continue
                m = e["data"]
                for step in m.get("steps", ()):
                    token = step.get("command_request")
                    if not token or token in seen:
                        continue
                    assert not seen and m["member"] == mid
                    assert step["preview"] == "wc -l orders.sql" and step["operation"] == "shell"
                    seen.add(token)
                    (
                        await c.post(url + "/commands/" + token, json={"approve": True})
                    ).raise_for_status()
    rows = [m for m in (await c.get(url)).json()["messages"] if m["batch"] == request_id]
    final = next(m for m in reversed(rows) if m["member"] == mid and m["step"] in (5, 6))
    assert len(seen) == 1 and final["status"] == "done"
    assert re.search(r"(?:`{3}|~{3})(?:my)?sql\s+CREATE\s+TABLE", final["content"], re.I), final[
        "content"
    ][:250]
    assert not any(s.get("dispatched") or s.get("change") for m in rows for s in m.get("steps", ()))
    print("PASS one read approval returned a fenced SQL answer. No project edit or SQL execution.")


async def run():
    with (
        tempfile.TemporaryDirectory(prefix="gptbot-sql-integration-") as root,
        temporary_schema() as (cfg, cur),
    ):
        root = await asyncio.to_thread(Path(root).resolve)
        project = root / "授权测试项目"
        folder = root / "独立数据"
        project.mkdir()
        folder.mkdir()
        account = dict(username="验收管理员", password=secrets.token_urlsafe(16))
        target = {k: cfg[k] for k in ("name", "user", "port")}
        async with server(folder) as (info, base, c):
            page = (await c.get("/")).raise_for_status().text
            asset = (
                (await c.get(re.search(r'src="(/assets/[^"]+.js)"', page)[1]))
                .raise_for_status()
                .text
            )
            assert all(
                s in asset
                for s in (
                    "智能分配",
                    "受限 Shell",
                    "本群数据库",
                    "成员可以直接查询表结构、索引和行数",
                    "新建表、增加可空列或普通索引都要逐条批准",
                    "批准本条 SQL",
                    "保存 SQL",
                    "自动选人",
                )
            )
            setup = await asyncio.to_thread(Path(info["setup"]).read_text)
            (
                await c.post("/api/auth/setup", json=account | dict(code=setup.strip()))
            ).raise_for_status()
            rid = (
                (await c.post("/api/rooms", json=dict(name="智能分配验收", seed=False)))
                .raise_for_status()
                .json()["id"]
            )
            url = f"/api/rooms/{rid}"
            (await c.put(url + "/workspace", json=dict(path=str(project)))).raise_for_status()
            result = (await c.put(url + "/database", json=cfg)).raise_for_status().json()
            assert (
                result["connected"]
                and result["name"] == target["name"]
                and "password" not in result
            )
            roster = {}
            for idx, name in enumerate(("产品经理", "架构师", "后端开发", "前端开发")):
                person = dict(
                    name=name,
                    role=name,
                    avatar=idx,
                    effort="low",
                    prompt="按本轮分工处理，只回一句简短结论。",
                )
                if name == "后端开发":
                    person.update(
                        access="auto", shell="confirm", database=target | dict(mode="confirm")
                    )
                roster[name] = (
                    (await c.post(url + "/members", json=person)).raise_for_status().json()["id"]
                )
            prompt = (
                "设计 MySQL 订单数据库并实际在授权的独立临时库执行一次建表。"
                "约定审核只按以下步骤验收，后续步骤尚未开始并非偏离。仅后端动手，先 swarm_progress 说明计划。"
                f"第一步用 swarm_write_file 新建 orders.sql，内容为 {DDL} 单行带末尾换行，不要注释。"
                "第二步调用一次 swarm_shell 执行 wc -l orders.sql ，待我审批。第三步仅用一次 swarm_shell 命令 mysql < orders.sql 申请执行建表，等我审批。"
                "第四步获批成功后，使用 swarm_database 执行 DESCRIBE orders 回读结构。"
                "以上四步依次完成，不能同时提交工具。不做其他改动，不要发送任何连接信息。最终仅简述核实的表名和字段名。"
            )
            request_id = str(uuid4())
            body = dict(text=prompt, mode="auto", output="auto", members=[], request_id=request_id)
            start = time.monotonic()
            observed = set()
            selecting = plan = None
            seen = set()
            approved = []
            first = None
            async with connect(
                base.replace("http", "ws") + "/ws",
                origin=base,
                additional_headers={"Cookie": "swarm_session=" + c.cookies["swarm_session"]},
                proxy=None,
            ) as ws:
                (await c.post(url + "/messages", json=body)).raise_for_status()
                async with asyncio.timeout(340):
                    while True:
                        event = json.loads(await ws.recv())
                        if event.get("room") != rid:
                            continue
                        if event["type"] == "busy" and not event["data"]:
                            break
                        if event["type"] != "message":
                            continue
                        row = event["data"]
                        elapsed = round(time.monotonic() - start, 3)
                        status = (row["step"], row["id"], row["status"])
                        if status not in observed:
                            observed.add(status)
                            print(elapsed, row["name"], status, flush=True)
                        if not row["step"]:
                            chain = row["report"]["chain"]
                            assert not row["report"].get("exports")
                            if chain["selecting"]:
                                selecting = elapsed
                            elif plan is None:
                                assert chain["primary"] == roster["后端开发"]
                                assert chain["rules"][0]["supervisor"] == roster["架构师"]
                                assert {p["id"] for p in chain["people"]} == {
                                    roster["后端开发"],
                                    roster["架构师"],
                                }
                                plan = elapsed
                        if row["chunks"] and first is None:
                            first = elapsed
                            assert selecting is not None and plan is not None
                        for s in row.get("steps", []):
                            token = s.get("command_request")
                            if not token or token in seen:
                                continue
                            seen.add(token)
                            assert (
                                row["member"] == roster["后端开发"] and s["tool"] == "swarm_shell"
                            )
                            assert (
                                schema_sql.parse((project / "orders.sql").read_text()).sql
                                == canonical
                            )
                            cur.execute("SHOW TABLES")
                            assert not cur.fetchall()
                            if not approved:
                                assert (
                                    s["operation"] == "shell" and s["preview"] == "wc -l orders.sql"
                                )
                                assert Path(s["scope"]) == project
                            else:
                                assert approved == ["shell"] and s["operation"] == "ddl"
                                assert (
                                    s["scope"]
                                    == f"{cfg['user']}@127.0.0.1:{cfg['port']}/{cfg['name']}"
                                )
                                assert (
                                    s["source_path"] == "orders.sql" and s["preview"] == canonical
                                )
                            endpoint = url + "/commands/" + token
                            (await c.post(endpoint, json={"approve": True})).raise_for_status()
                            assert (
                                await c.post(endpoint, json={"approve": True})
                            ).status_code == 409
                            approved.append(s["operation"])
                            print(
                                elapsed, "verified request, approved once", approved[-1], flush=True
                            )
            rows = (await c.get(url)).raise_for_status().json()["messages"]
            assert approved == ["shell", "ddl"], [
                (
                    m["name"],
                    m["status"],
                    m["detail"][:80],
                    [
                        (s["tool"], s["status"], s.get("detail", "")[:80])
                        for s in m.get("steps", ())
                        if "tool" in s
                    ],
                )
                for m in rows
            ]
            assert all(
                not m["member"] or m["member"] in (roster["后端开发"], roster["架构师"])
                for m in rows
            )
            work = next(
                m
                for m in reversed(rows)
                if m["member"] == roster["后端开发"] and m["step"] in (5, 6)
            )
            assert work["status"] == "done" and work["chunks"]
            assert any(
                s["tool"] == "swarm_database"
                and s["status"] == "done"
                and s.get("operation") == "metadata"
                for s in work["steps"]
            )
            assert any(m["step"] == 7 and m["steps"][0]["decision"] == "pass" for m in rows)
            cur.execute("DESCRIBE orders")
            assert [r[0] for r in cur.fetchall()] == ["id", "amount"]
            print("Captured selecting, frozen plan, first model response", selecting, plan, first)
            await design_only(c, base, rid, roster["后端开发"])
            (await c.post("/api/auth/logout")).raise_for_status()
        async with server(folder) as (_, base, c):
            (await c.post("/api/auth/login", json=account)).raise_for_status()
            view = (await c.get(url)).raise_for_status().json()
            assert not view["database"]["connected"]
            serialized = json.dumps(view)
            assert (
                not any(token in serialized for token in seen) and cfg["password"] not in serialized
            )
            saved = next(m for m in view["messages"] if m["id"] == work["id"])
            assert [s["operation"] for s in saved["steps"] if s.get("approved")] == approved
        print(
            "PASS embedded dispatch, architect supervision, project file, bounded shell, one-shot MySQL, metadata readback, no replay/credentials after restart."
        )


if __name__ == "__main__":
    asyncio.run(run())
