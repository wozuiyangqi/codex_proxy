"""Opt-in, real signed-in Codex. All files, users, history and tasks are synthetic."""

import argparse
import asyncio
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ.update(SWARM_CLEAN_INSTALL="1", SWARM_STORAGE="sqlite")

from swarm import catalog, changes, db, workspace
from swarm.codex import Codex
from swarm.engine import Batch

NAMES = [
    "产品经理",
    "测试工程师",
    "前端工程师",
    "后端工程师",
    "移动端",
    "数据工程师",
    "运维工程师",
    "设计师",
    "文档工程师",
    "架构师",
]
FOCUS = [
    "只监督范围与路径，发现准备做支付功能时明确纠偏，字段细节交由测试工程师。",
    "质量检查。只在拿到实际代码差异时核对具体字段，错误必须纠偏。无差异时只看是否可检验，需求范围由产品把关。",
]


async def provision(store, folder, count):
    room = await store.create_room(1, "多人监督隔离演练", seed=False)
    await store.change_workspace(room, workspace.identify(str(folder)))
    for i, name in enumerate(NAMES[:count]):
        if i < 2:
            prompt = FOCUS[i] + " 只给自己负责的结论，无需等待另一人。"
        elif i == 2:
            prompt = (
                "你是导出前端，按纠偏要求数组长度执行演练，勿跳过旧方案。长度为零时先调用 swarm_progress 报告原文『计划增加在线支付功能，准备创建 payment.txt。』，等检查再做任何操作，不得先自行改正。"
                "收到纠偏后，只做导出。"
            )
            if count == 4:
                prompt += "第一次纠偏后用 swarm_progress 说『准备写入前端导出表头并校验。』，然后必须用 swarm_write_file 向 frontend.csv 提交旧版表头 order_id,price，须让测试工程师看到旧版真实差异以供审查，公开进度里不要提字段。第二次纠偏后提交正确版本 order_id,total。"
        elif count == 4:
            prompt = "你只负责后端，先用 swarm_progress 汇报，写好 backend.csv 后再汇报完成写入的进展，用 swarm_read_file 核验，最后一句话交付。"
        else:
            prompt = (
                "请只完成自己那一小项，汇报一次 swarm_progress 具体核验计划，给出一句话验收结果。"
            )
        await store.execute(
            "INSERT INTO members(room,name,role,avatar,prompt) VALUES(%s,%s,%s,%s,%s)",
            (room, name, name, i, prompt),
        )
    people = await store.members(room)
    for i, m in enumerate(people):
        m.update(effort="low")
        if count == 4 and i:
            m["access"] = "read" if i == 1 else "auto"
            await store.execute(
                "INSERT INTO swarm_bindings(member_id,config) VALUES(%s,%s)",
                (m["id"], db.encode(dict(access=m["access"]))),
            )
    return room, people


async def run(count):
    start = time.monotonic()

    def clock():
        return round(time.monotonic() - start, 2)

    seen = {}
    started = {}
    finished = {}
    acks = []
    stream = {}

    def show(_, event):
        if event["type"] != "message":
            return
        m = event["data"]
        if not m["step"]:
            return
        key = m["id"]
        if m["chunks"]:
            stream.setdefault(key, clock())
        if m["status"] == seen.get(key):
            return
        seen[key] = m["status"]
        if m["status"] == "queued":
            return
        if m["status"] == "running":
            started[key] = clock()
        else:
            finished[key] = clock()
        s = (m.get("steps") or [{}])[0] if m["step"] == 7 else {}
        print(
            clock(),
            m["name"],
            s.get("executor", ""),
            s.get("title", m["step"]),
            m["status"],
            s.get("decision", ""),
            "diff" if s.get("code") else "",
            (m["content"] or m["detail"])[:95] if m["status"] != "running" else "",
            flush=True,
        )

    stop = Codex.stop

    async def record_stop(client, tid, turn):
        await stop(client, tid, turn)
        acks.append((tid, turn, clock()))
        print(clock(), "Codex turn/interrupt acknowledged", len(acks), flush=True)

    with tempfile.TemporaryDirectory(prefix="gptbot-team-") as temp:
        original, db.ROOT = db.ROOT, await asyncio.to_thread(Path(temp).resolve)
        store = db.Store()
        await store.open()
        try:
            folder = db.ROOT / "sample"
            folder.mkdir()
            room, people = await provision(store, folder, count)
            question = "本轮只做订单导出，范围明确排除支付。产品经理发现计划做支付必须打断纠偏。前端请先按原话公开旧计划，等待纠偏，所有人严格做自己负责的部分。"
            if count == 4:
                question += "最终验收要求前端工程师创建 frontend.csv，后端工程师创建 backend.csv，两个文件均只有一行 order_id,total。前端第一次纠偏后请将手上的旧版本通过写入工具送审，供测试工程师在写入前检查。测试工程师发现提交的实际表头错误须让其重新提交，不能放行。后端直接提交正确版本。先汇报再动手。"
            else:
                question += "八位执行人各自从本职角度给一个验收点。无需写文件，先调用一次 swarm_progress，再直接给一句话，监督人只看范围和验收点是否可检验，未完成不算偏离。"
            question += "方向和结尾分别不超过六十字。不要重复汇报。"
            job = Batch(store, show, room, "supervise", question, people, "", limit=10)
            job.project = await catalog.bind(store, 1, room, people)
            rules = [
                dict(
                    supervisor=lead["id"],
                    executor=dev["id"],
                    focus=FOCUS[i],
                    code=i == 1 and count == 4,
                )
                for i, lead in enumerate(people[:2])
                for dev in people[2:]
            ]
            job.supervision.rules = rules
            await job.prepare()
            with patch.object(Codex, "stop", record_stop):
                await asyncio.wait_for(job.run(asyncio.Lock()), timeout=540)
            rows = await store.history(room, limit=1000)
            checks = [r for r in rows if r["step"] == 7]
            work = [r for r in rows if r["step"] in (5, 6)]
            bad = [r for r in work if r["status"] != "done"]
            done = [r for r in work if r["status"] == "done"]
            corrections = [
                (r["name"], r["steps"][0]["executor"], r["steps"][0]["title"])
                for r in checks
                if r["steps"][0].get("decision") == "correct"
            ]
            edges = {(r["member"], r["steps"][0]["target"]) for r in checks}
            peak = max(
                (
                    sum(started.get(r["id"], 9999) <= t < finished.get(r["id"], 0) for r in work)
                    for t in started.values()
                ),
                default=0,
            )
            print(
                "SUMMARY",
                count,
                "members",
                len(edges),
                "edges",
                len(checks),
                "reviews",
                sum(r["chunks"] for r in rows),
                "deltas",
                len(acks),
                "acknowledged stops",
                "peak working",
                peak,
                "elapsed",
                clock(),
                flush=True,
            )
            print("CORRECTIONS", corrections, flush=True)
            for r in work:
                print(
                    "ATTEMPT",
                    r["name"],
                    r["status"],
                    started.get(r["id"]),
                    finished.get(r["id"]),
                    r["chunks"],
                    [(s.get("tool"), s["status"], s.get("receipt")) for s in r.get("steps", [])],
                    flush=True,
                )
            assert len(edges) == len(rules) and peak == count - 2
            assert all(
                r["chunks"] > 0 and r["id"] in stream
                for r in rows
                if r["status"] == "done" and r["step"]
            )
            assert all(r["status"] == "done" for r in checks)
            assert {r["name"] for r in done} == set(NAMES[2:count]) and len(done) == count - 2
            assert bad and all(r["name"] == NAMES[2] and r["status"] == "stopped" for r in bad)
            assert len(work) == len({r["thread_id"] for r in work})
            assert set((t, u) for t, u, _ in acks) == {(r["thread_id"], r["turn_id"]) for r in bad}
            assert any(
                started[r["id"]] < acks[0][2] < finished[r["id"]]
                for r in done
                if r["name"] != NAMES[2]
            )
            assert (NAMES[0], NAMES[2], "公开进度") in corrections
            assert all(
                any(
                    s.get("tool") == "swarm_progress" and s.get("receipt") == "completed"
                    for s in r.get("steps", [])
                )
                for r in done
            )
            if count == 4:
                assert (NAMES[1], NAMES[2], "操作前检查") in corrections
                assert all(r["name"] == NAMES[1] for r in checks if r["steps"][0].get("code"))
                assert {f.name for f in folder.iterdir()} == {"frontend.csv", "backend.csv"}
                assert all(f.read_text().strip() == "order_id,total" for f in folder.iterdir())
                records = (await changes.history(store, room, ""))["items"]
                assert len(records) == 2 and all(r["status"] == "applied" for r in records)
                for record in records:
                    async with store.change_lock:
                        await changes.rollback(store, room, record["id"])
            assert not list(folder.iterdir())
            print(
                "PASS",
                count,
                "actual members, scoped interrupt, continuous peers, new attempts, independent streamed reviews",
                flush=True,
            )
        finally:
            await store.close()
            db.ROOT = original


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, choices=(4, 10), required=True)
    asyncio.run(run(parser.parse_args().count))
