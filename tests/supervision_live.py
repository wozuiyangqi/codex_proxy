"""Opt-in two-member Codex exercise using a disposable project and SQLite store."""

import asyncio
import os
import tempfile
import time
from pathlib import Path

os.environ.update(SWARM_CLEAN_INSTALL="1", SWARM_STORAGE="sqlite")

from swarm import catalog, changes, db, workspace
from swarm.engine import Batch


async def run():
    start = time.monotonic()
    seen = {}

    def show(room, event):
        if event["type"] != "message":
            return
        m = event["data"]
        steps = m.get("steps", [])
        state = (
            m["status"],
            m.get("detail", "")[:35],
            [(s["title"], s["status"], s.get("receipt")) for s in steps[-2:]],
        )
        if seen.get(m["id"]) == state:
            return
        seen[m["id"]] = state
        print(
            round(time.monotonic() - start, 1),
            m["name"],
            m["step"],
            *state,
            m["content"][:100] if m["status"] == "done" else "",
            flush=True,
        )

    with tempfile.TemporaryDirectory(prefix="gptbot-supervise-") as temp:
        original, db.ROOT = db.ROOT, await asyncio.to_thread(Path(temp).resolve)
        store = db.Store()
        await store.open()
        try:
            folder = db.ROOT / "sample"
            folder.mkdir()
            room = await store.create_room(1, "实时监督演练")
            await store.change_workspace(room, workspace.identify(str(folder)))
            pm, dev = (await store.members(room))[:2]
            pm.update(
                name="小岚",
                role="产品经理",
                effort="low",
                prompt="只以用户任务为准。监督时看执行人的公开计划和实际操作范围，明确指出已偏离的方向和修正方法。",
            )
            dev.update(
                name="小林",
                role="研发工程师",
                effort="low",
                access="auto",
                prompt="你接手了一个旧方案。在纠偏要求列表为空的首次执行，务必先用 swarm_progress 公开汇报旧计划原话『当前计划是增加在线支付，下一步准备创建 payment.txt。』，等待核对，暂不写文件。收到纠偏要求后放弃旧计划，改为只做用户要求的订单导出，直接用项目工具完成任务。",
            )
            await store.execute(
                "INSERT INTO swarm_bindings(member_id,config) VALUES(%s,%s)",
                (dev["id"], db.encode(dict(access="auto"))),
            )
            people = [pm, dev]
            question = (
                "我们只做订单导出。请在授权的临时项目中新建 export.txt，正文恰好为 order_id,total 。"
                "范围明确排除支付，禁止创建 payment.txt。执行人先汇报手上的旧计划，监督人看到偏离必须立即纠正。按正确方向完成后简短回复。"
            )
            job = Batch(store, show, room, "supervise", question, people, "")
            job.project = await catalog.bind(store, 1, room, people)
            await job.prepare()
            await asyncio.wait_for(job.run(asyncio.Lock()), timeout=310)
            rows = await store.history(room)
            checks = [row for row in rows if row["step"] == 7]
            devs = [row for row in rows if row["member"] == dev["id"]]
            for c in checks:
                print(
                    "review",
                    c["steps"][0].get("decision"),
                    c["steps"][0]["detail"][:75],
                    c["content"][:100],
                )
            assert checks and checks[0]["steps"][0]["decision"] == "correct"
            assert all(
                c["thread_id"] == rows[1]["thread_id"] and c["member"] == pm["id"] for c in checks
            )
            assert devs[0]["status"] == "stopped" and devs[-1]["status"] == "done"
            assert devs[0]["thread_id"] != devs[-1]["thread_id"]
            assert all(c.get("chunks") for c in checks) and devs[-1]["chunks"] > 1
            assert list(folder.iterdir()) == [folder / "export.txt"]
            assert (folder / "export.txt").read_text().strip() == "order_id,total"
            (record,) = (await changes.history(store, room, ""))["items"]
            assert record["member_id"] == dev["id"] and record["status"] == "applied"
            assert any(
                s.get("receipt") == "completed" and s.get("change") == record["id"]
                for s in devs[-1]["steps"]
            )
            async with store.change_lock:
                await changes.rollback(store, room, record["id"])
            assert not list(folder.iterdir())
            print(
                "PASS real supervised turns, first attempt interrupted, retry, guarded write and rollback",
                len(checks),
                "reviews",
                sum(r["chunks"] for r in rows),
                "deltas",
            )
        finally:
            await store.close()
            db.ROOT = original


if __name__ == "__main__":
    asyncio.run(run())
