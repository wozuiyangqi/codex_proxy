"""Opt-in signed-in Codex test of dispatch, review, handoff and an isolated write."""

import asyncio
import os
import tempfile
import time
from pathlib import Path

os.environ.update(SWARM_CLEAN_INSTALL="1", SWARM_STORAGE="sqlite")

from swarm import catalog, db, workspace
from swarm.engine import Batch
from tests.browser_site import test_site


async def run():
    start = time.monotonic()
    events = {}

    def publish(_, event):
        m = event["data"]
        mark = (m["name"], m["step"], m["status"], m["id"])
        if mark in events:
            return
        events[mark] = round(time.monotonic() - start, 3)
        print(events[mark], mark, (m["content"] or m["detail"])[:120], flush=True)

    with tempfile.TemporaryDirectory(prefix="gptbot-workflow-") as td:
        previous, db.ROOT = db.ROOT, await asyncio.to_thread(Path(td).resolve)
        store = db.Store()
        await store.open()
        try:
            async with test_site(1) as site:
                folder = db.ROOT / "project"
                folder.mkdir()
                room = await store.create_room(1, "交接测试", False)
                await store.change_workspace(room, workspace.identify(str(folder)))
                for i, (name, role, config) in enumerate(
                    [
                        ("产品经理", "监督获取十位编号的范围，只有偏离了读取要求时才纠偏。", {}),
                        (
                            "采集员",
                            "必须用 swarm_browser_open 读取验收网页。只能读取，最后回复编号。",
                            dict(browser=dict(mode="read", sites=[site.origin])),
                        ),
                        (
                            "记录员",
                            "你的输入是采集员交来的编号，用 swarm_write_file 新建 receipt.txt，写完用 swarm_read_file 回读。",
                            dict(access="auto"),
                        ),
                        ("测试工程师", "独立工作，写一句验收标准，不实际读取或写入。", {}),
                    ]
                ):
                    mid = await store.execute(
                        "INSERT INTO members(room,name,role,avatar,prompt,effort) VALUES(%s,%s,%s,%s,%s,%s)",
                        (room, name, name, i, role, "low"),
                    )
                    if config:
                        await store.execute(
                            "INSERT INTO swarm_bindings(member_id,config) VALUES(%s,%s)",
                            (mid, db.encode(config)),
                        )
                people = await store.members(room)
                a, b, c, _ = [p["id"] for p in people]
                job = Batch(
                    store,
                    publish,
                    room,
                    "workflow",
                    f"本轮验收。产品经理只监督采集员。采集员只用浏览器从 {site.origin}/check/task 读取页面上 sample= 后面的十位十六进制测试编号，别点击。"
                    "采集员完成后，记录员只把采集员实际取到的十位编号原样写入授权目录 receipt.txt 并回读。"
                    "测试工程师独立给一句验收标准。各自仅做自己环节，结尾不超过50字。",
                    people,
                    "",
                    limit=3,
                )
                job.supervision.rules = [
                    dict(supervisor=a, executor=b, stages=["progress", "final"])
                ]
                job.dependencies = [dict(before=b, after=c)]
                job.project = await catalog.bind(store, 1, room, people)
                await job.prepare()
                initial = await store.history(room)
                assert all(r["chunks"] == 0 for r in initial)
                chain = initial[0]["report"]["chain"]
                assert chain["dependencies"] == job.dependencies and chain["workers"] == [
                    b,
                    c,
                    people[3]["id"],
                ]
                await asyncio.wait_for(job.run(asyncio.Lock()), timeout=280)
                rows = await store.history(room)
                assert rows[0]["report"]["chain"] == chain
                assert all(r["status"] == "done" and r["chunks"] > 0 for r in rows[1:])
                assert any(r["step"] == 7 and r["steps"][0]["target"] == b for r in rows)
                before = next(r for r in rows if r["member"] == b and r["step"] == 5)
                after = next(r for r in rows if r["member"] == c and r["step"] == 5)
                assert (
                    events["采集员", 5, "done", before["id"]]
                    < events["记录员", 5, "running", after["id"]]
                )
                assert (
                    events[
                        "测试工程师",
                        5,
                        "running",
                        next(r["id"] for r in rows if r["name"] == "测试工程师"),
                    ]
                    < events["采集员", 5, "done", before["id"]]
                )
                assert (folder / "receipt.txt").read_text().strip() == site.markers["task"]
                assert rows[-1]["step"] == 3
                print(
                    "PASS plan recorded before Codex, supervised random browser value, downstream local write, independent worker and final summary."
                )
        finally:
            await store.close()
            db.ROOT = previous


if __name__ == "__main__":
    asyncio.run(run())
