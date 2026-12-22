"""Opt-in ChatGPT-login test. Chrome, cookies, test users and site are disposable."""

import argparse
import asyncio
import os
import tempfile
import time
from pathlib import Path

os.environ.update(SWARM_CLEAN_INSTALL="1", SWARM_STORAGE="sqlite")
from swarm import db
from swarm.engine import Batch
from tests.browser_site import test_site


async def run(count, native=False):
    start = time.monotonic()
    decisions = {}
    approvals = {}
    streamed = set()
    seen = set()

    def clock():
        return round(time.monotonic() - start, 2)

    def show(_, event):
        if event["type"] != "message":
            return
        m = event["data"]
        if m["step"] and m["chunks"]:
            streamed.add(m["member"])
        for step in m.get("steps", []):
            if request := step.get("browser_request"):
                if request not in decisions and step["status"] == "running":
                    decisions[request] = m["member"]
                    asyncio.create_task(
                        job.tools.browser.decide(
                            request, "approve" if approvals[m["member"]] else "reject"
                        )
                    )
            k = (m["id"], step.get("call"), step["status"])
            if k not in seen:
                seen.add(k)
                print(
                    clock(),
                    m["name"],
                    step["title"],
                    step["status"],
                    step["detail"][:80],
                    flush=True,
                )

    with tempfile.TemporaryDirectory(prefix="gptbot-browser-live-") as td:
        original, db.ROOT = db.ROOT, await asyncio.to_thread(Path(td).resolve)
        store = db.Store()
        await store.open()
        try:
            async with test_site(count) as site:
                room = await store.create_room(1, "浏览器临时验收", False)
                for i in range(count):
                    mode = ["read", "auto", "confirm", "confirm"][i % 4]
                    action = (
                        "无需点击。"
                        if mode == "read"
                        else "再用 swarm_browser_click 点击“登记测试”一次，被拒绝时不重试。"
                    )
                    if i == 0:
                        action += "并用 swarm_browser_screenshot 截取一次当前画面。"
                    role = (
                        f"仅打开 {site.origin}/check/{i} ，第一步立即调用 swarm_browser_open 获取自己的页面。"
                        + action
                        + "最后只答第一次打开时 sample= 后的十位编号和登记状态。"
                    )
                    mid = await store.execute(
                        "INSERT INTO members(room,name,role,avatar,prompt,effort) VALUES(%s,%s,%s,%s,%s,%s)",
                        (room, "验收员" + str(i), "测试", i % 8, role, "low"),
                    )
                    config = dict(
                        mode=mode, sites=[site.origin], actions=["submit"] if mode == "auto" else []
                    )
                    await store.execute(
                        "INSERT INTO swarm_bindings(member_id,config) VALUES(%s,%s)",
                        (mid, db.encode(dict(browser=config))),
                    )
                    approvals[mid] = i % 4 == 2
                roster = await store.members(room)
                job = Batch(
                    store,
                    show,
                    room,
                    "native" if native else "parallel",
                    "按每位成员各自职责立即用浏览器执行本地隔离测试。只访问分配给自己的网址，按职责点击或截图，拒绝后不要重复。每人最后只回复自己的页面编号和操作结果。",
                    roster,
                    "",
                    limit=count,
                )
                await job.prepare()
                if native:
                    # Native children are spawned one by one. Align the start of
                    # the actual HTTP test before the site's request deadlines.
                    ready = asyncio.Barrier(count)
                    execute = job.tools.browser.execute
                    arrivals = set()

                    async def aligned(m, person, tool, args, step, fut):
                        if tool == "swarm_browser_open" and m["id"] not in arrivals:
                            arrivals.add(m["id"])
                            await asyncio.wait_for(ready.wait(), 155)
                        return await execute(m, person, tool, args, step, fut)

                    job.tools.browser.execute = aligned
                await asyncio.wait_for(job.run(asyncio.Lock()), timeout=260)
                rows = await store.history(room)
                by_id = {r["member"]: r for r in rows if r["step"] and r["member"]}
                print(
                    "SUMMARY",
                    clock(),
                    job.mode,
                    count,
                    "peak HTTP",
                    site.peak,
                    "sessions",
                    len(site.markers),
                    "submitted",
                    len(site.posts),
                    "decisions",
                    len(decisions),
                    "streamed",
                    len(streamed - {None}),
                    flush=True,
                )
                for r in rows[1:]:
                    print(
                        r["name"],
                        r["status"],
                        r["chunks"],
                        (r["content"] or r["detail"])[:110],
                        [
                            (s.get("tool"), s["status"], s.get("receipt"))
                            for s in r.get("steps", [])
                        ],
                    )
                assert site.peak == count and len(set(site.markers.values())) == count
                assert len({r["thread_id"] for r in by_id.values()}) == count
                assert len(decisions) == sum(i % 4 >= 2 for i in range(count))
                for i, p in enumerate(roster):
                    row = by_id[p["id"]]
                    assert row["status"] == "done" and row["chunks"] > 0 and p["id"] in streamed
                    assert site.markers[str(i)] in row["content"].lower()
                    assert not any(
                        v in row["content"].lower() for k, v in site.markers.items() if k != str(i)
                    )
                    completed = [s["tool"] for s in row["steps"] if s.get("receipt") == "completed"]
                    assert "swarm_browser_open" in completed
                    if i == 0:
                        assert "swarm_browser_screenshot" in completed
                    if i % 4 in (1, 2):
                        assert "swarm_browser_click" in completed
                assert sorted(site.posts) == sorted(
                    (f"/done/{i}", "sample=" + site.markers[str(i)], "note=")
                    for i in range(count)
                    if i % 4 in (1, 2)
                )
                print(
                    "PASS",
                    count,
                    "isolated browsers and Codex streams, actual approvals, denials, DOM, screenshot and form submissions",
                )
        finally:
            await store.close()
            db.ROOT = original


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, choices=(4, 10), required=True)
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.count, args.native))
