"""Opt-in genuine Codex dispatch, in a new temporary SQLite store and project."""

import asyncio
import os
import tempfile
import time
from pathlib import Path

os.environ.update(SWARM_STORAGE="sqlite", SWARM_CLEAN_INSTALL="1")
from swarm import db, workspace
from swarm.engine import Batch


async def run():
    with tempfile.TemporaryDirectory(prefix="gptbot-match-") as td:
        old, db.ROOT = db.ROOT, await asyncio.to_thread(Path(td).resolve)
        store = db.Store()
        await store.open()
        try:
            folder = db.ROOT / "sample"
            folder.mkdir()
            rid = await store.create_room(1, "自动派单", False)
            await store.change_workspace(rid, workspace.identify(str(folder)))
            for i, name in enumerate(("产品经理", "架构师", "后端开发", "前端开发")):
                mid = await store.execute(
                    "INSERT INTO members(room,name,role,avatar,prompt,effort) VALUES(%s,%s,%s,%s,%s,%s)",
                    (rid, name, name, i, "按本轮分工处理，仅回一句可核对的结果。", "low"),
                )
                if name == "后端开发":
                    await store.execute(
                        "INSERT INTO swarm_bindings(member_id,config) VALUES(%s,%s)",
                        (mid, db.encode({"access": "auto"})),
                    )
            for question, expected in [
                (
                    "设计一个测试用的 MySQL 订单数据库。只在授权项目的 orders.sql 中新建一条 CREATE TABLE orders，"
                    "字段为 id BIGINT 主键和 amount DECIMAL(12,2) 非空，使用 InnoDB。不连接数据库也不执行 SQL。"
                    "写入后回读。请尽量简短。",
                    "后端开发",
                ),
                (
                    "我们移动网站上有个跨端样式问题，只要给出一段 CSS 解决 iPhone 安全区下方被固定按钮遮挡的问题，80 字以内。",
                    "前端开发",
                ),
            ]:
                start = time.monotonic()
                states = set()

                def show(_, event, states=states, start=start):
                    m = event["data"]
                    key = (m["id"], m["status"])
                    if key in states:
                        return
                    states.add(key)
                    print(
                        round(time.monotonic() - start, 3),
                        m["name"],
                        m["step"],
                        m["status"],
                        (m["content"] or m["detail"])[:160],
                        flush=True,
                    )

                job = Batch(store, show, rid, "auto", question, await store.members(rid), "", 3)
                job.owner_id = 1
                await job.prepare()
                assert job.rows[0]["report"]["chain"]["selecting"]
                await asyncio.wait_for(job.run(asyncio.Lock()), timeout=240)
                rows = [m for m in await store.history(rid) if m["batch"] == job.batch]
                chain = rows[0]["report"]["chain"]
                workers = {m["member"]: m for m in rows if m["step"] in (5, 6)}
                assert (
                    workers[chain["primary"]]["name"] == expected
                    and workers[chain["primary"]]["status"] == "done"
                )
                if expected == "后端开发":
                    assert {m["name"] for m in rows if m["member"]} == {"后端开发", "架构师"}
                    assert any(m["step"] == 7 and m["steps"][0]["decision"] == "pass" for m in rows)
                    content = (folder / "orders.sql").read_text().upper()
                    assert "CREATE TABLE" in content and "AMOUNT" in content
                else:
                    assert rows[1]["chunks"] > 0 and len(workers) == 1
            print(
                "PASS automatic DB design assignment, local write and architect review. Model-based CSS routing and reply verified."
            )
        finally:
            await store.close()
            db.ROOT = old


if __name__ == "__main__":
    asyncio.run(run())
