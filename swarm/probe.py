"""One real, bounded test of fan-out and streamed child messages. Uses ChatGPT quota."""

import argparse
import asyncio
import json
import time
from pathlib import Path

from .codex import MAX_NATIVE, Codex, CodexError

TASKS = {
    "A": "架构师，说明消息路由",
    "B": "测试工程师，说明并发测试",
    "C": "产品经理，说明群聊交互",
}
TASKS.update(
    dict(
        D="前端工程师，说明实时消息展示",
        E="项目经理，说明迭代计划",
        F="数据库工程师，说明数据隔离",
        G="运维工程师，说明可观测性",
        H="用户研究员，说明用户访谈",
        I="设计师，说明多角色协作界面",
        J="研发负责人，说明上线验收",
    )
)


def prompt(tasks, extended=False):
    if extended:
        return (
            f"这是本地多用户 AI 群聊的并发长文测试。请立即同批派生 {len(tasks)} 个原生子代理。"
            "请向每位子代理单独传达其任务。每位子代理只回答自己编号的题目，"
            "正文以自己编号的方括号字母开头，例如 [A]。"
            "按所给岗位写一份有深度的实操评审，分十个独立验收场景，每个场景约 200 汉字，"
            "各自包括背景、具体输入、操作和预期结果，总计约 2000 汉字。不用工具，不再委派。"
            + " ".join(f"[{key}] {role}。" for key, role in tasks.items())
            + "主线程仅可使用 spawn_agent 和等待。本次为临时会话，每人用 fork_turns=none 独立上下文，"
            "task_name 为 agent_a、agent_b 等，message 仿照以下短句，按各自题目替换。"
            "「[A]开头，架构师写群聊消息路由验收10例，每例220字含步骤预期，禁工具」。全部发出再等待。"
            "子代理全都完成后主线程只回复 DONE。"
        )
    return (
        f"这是原生多代理验收。立即在同一批并行调用 spawn_agent 派生 {len(tasks)} 个原生子代理。"
        "临时会话用 fork_turns=none 独立上下文，任务名分别为 agent_a、agent_b 等，默认角色，不指定模型。"
        "必须全部发出后再等待，不要自己回答或模拟。传达下列每人各自的题目和要求。"
        "不许子代理用工具或再委派。为减少派生延迟，尽量缩短每个调用的参数。"
        + " ".join(f"[{key}] {role}。" for key, role in tasks.items())
        + "每人针对本地多用户 AI 群聊系统，按所给角色提出 5 条可执行建议，"
        "每人总共约 450 汉字，每条说明原因和验收条件。开头必须是分配的方括号字母（例如 [A]）。"
        "主线程只允许调用派生和等待工具，等所有人结束，只回复 DONE。"
    )


def peak(agents, a, b):
    events = [
        (x[k], step)
        for x in agents
        if x.get(a) is not None and x.get(b) is not None
        for k, step in ((a, 1), (b, -1))
    ]
    active = maximum = 0
    for _, step in sorted(events):
        active += step
        maximum = max(maximum, active)
    return maximum


def summary(records, parent, native, count=3):
    agents = []
    seconds = []
    for tid, r in records.items():
        items = [
            i for i in r["items"].values() if i.get("phase") != "commentary" and i.get("final")
        ]
        item = items[-1] if items else {}
        chunks = item.get("chunks", [])
        content = "".join(x[1] for x in chunks)
        seconds.append({int(t) for t, delta, _ in chunks if delta})
        agents.append(
            {
                "thread": tid,
                "parent": r.get("parent"),
                "path": r.get("path"),
                "turn": r.get("turn"),
                "item": item.get("id"),
                "started": r.get("started"),
                "first": chunks[0][0] if chunks else None,
                "last": chunks[-1][0] if chunks else None,
                "finished": r.get("finished"),
                "deltas": len(chunks),
                "matches": bool(content)
                and content == item.get("final")
                and all(x[2] == r.get("turn") for x in chunks),
                "status": r.get("status"),
                "text": content,
            }
        )

    def overlap(a, b):
        if not agents or any(x.get(k) is None for x in agents for k in (a, b)):
            return None
        return round(min(x[b] for x in agents) - max(x[a] for x in agents), 3)

    shared = overlap("started", "finished")
    passed = (
        len(agents) == count
        and len({x["turn"] for x in agents}) == count
        and {x["text"].strip()[:3] for x in agents} == {f"[{key}]" for key in list(TASKS)[:count]}
        and all(
            x["turn"]
            and x["item"]
            and x["deltas"] >= 2
            and x["matches"]
            and x["status"] == "completed"
            and (not native or (parent and x["parent"] == parent and x["thread"] != parent))
            for x in agents
        )
    )
    shared_seconds = set.intersection(*seconds) if len(seconds) == count else set()
    return dict(
        passed=passed and shared is not None and shared > 0,
        streams_verified=passed,
        expected=count,
        peak_tasks=peak(agents, "started", "finished"),
        peak_streams=peak(agents, "first", "last"),
        all_streams_in_same_second=len(shared_seconds),
        total_deltas=sum(a["deltas"] for a in agents),
        native=native,
        parent=parent,
        turn_overlap_s=shared,
        stream_overlap_s=overlap("first", "last"),
        agents=agents,
    )


async def probe(native=True, count=3, extended=False, verify=False):
    tasks = dict(list(TASKS.items())[:count])
    out = Path(".runtime")
    await asyncio.to_thread(out.mkdir, exist_ok=True, mode=0o700)
    mode = "native" if native else "threads"
    if count != 3:
        mode += f"-{count}"
    if extended:
        mode += "-long"
    if verify:
        trace = await asyncio.to_thread((out / f"{mode}-trace.json").read_text)
        records = json.loads(trace)
        parent = next((r["parent"] for r in records.values() if r.get("parent")), None)
        return report(summary(records, parent, native, count), extended)
    records = {}
    parent = None
    start = time.monotonic()

    def elapsed():
        return round(time.monotonic() - start, 4)

    def log(*args):
        print(f"{elapsed():7.3f}s", *args, flush=True)

    async with Codex(count) as c:
        log("ChatGPT", c.plan, mode)

        def watch(tid, pid=None):
            if tid not in records:
                records[tid] = {"items": {}}
            if pid:
                records[tid]["parent"] = pid

        if native:
            t = await c.start(native=True)
            parent = t["thread"]["id"]
            log("main", t["model"], parent)
            await c.turn(parent, prompt(tasks, extended), "low")
        else:

            async def begin(k, role):
                t = await c.start(role="你是" + role)
                tid = t["thread"]["id"]
                watch(tid)
                log("member", k, t["model"], tid)
                await c.turn(
                    tid,
                    f"用约 150 个汉字解释 AI 群聊中的相关设计。请以 [{k}] 开头。",
                    "low",
                )

            await asyncio.gather(*(begin(k, r) for k, r in tasks.items()))
        while True:
            event, p = await asyncio.wait_for(c.events.get(), timeout=120)
            if event == "disconnected":
                raise CodexError("连接中断")
            if event == "thread/started":
                th = p["thread"]
                log("thread", th["id"], th.get("parentThreadId"))
                if native and th.get("parentThreadId") == parent:
                    log("spawned", th["id"], th.get("agentNickname"))
                    watch(th["id"], parent)
                continue
            tid = p.get("threadId")
            item = p.get("item", {})
            turn = p.get("turn", {})
            if event == "error":
                log("error", tid, str(p.get("error", {}).get("message"))[:210])
            if parent and tid == parent:
                if (
                    event in ("item/started", "item/completed")
                    and item["type"] == "subAgentActivity"
                ):
                    log(
                        "activity",
                        item["kind"],
                        item["agentThreadId"],
                        item.get("agentPath"),
                    )
                    if item["kind"] == "started":
                        watch(item["agentThreadId"], parent)
                        records[item["agentThreadId"]]["path"] = item.get("agentPath")
                if event == "item/completed" and item["type"] not in (
                    "agentMessage",
                    "subAgentActivity",
                    "reasoning",
                    "collabAgentToolCall",
                ):
                    log("main item", item["type"])
                if event == "item/completed" and item["type"] == "collabAgentToolCall":
                    log(item["tool"], item["status"], item["receiverThreadIds"])
                    if item["tool"] == "spawnAgent":
                        for child in item["receiverThreadIds"]:
                            watch(child)
                if event == "item/completed" and item["type"] == "agentMessage":
                    log("main", item["text"][:150])
                if event == "turn/completed":
                    log("main", turn["status"], str(turn.get("error"))[:240])
                    break
            if tid not in records:
                continue
            r = records[tid]
            if event == "turn/started":
                r.update(turn=turn["id"], started=elapsed())
                log(tid, "start", turn["id"])
            elif event == "item/agentMessage/delta":
                i = r["items"].setdefault(p["itemId"], {"chunks": []})
                i["chunks"].append([elapsed(), p["delta"], p["turnId"]])
                if len(i["chunks"]) <= 2:
                    log(tid, "delta", repr(p["delta"]))
            elif event == "item/completed" and item["type"] == "agentMessage":
                i = r["items"].setdefault(item["id"], {"chunks": []})
                i.update(final=item["text"], phase=item.get("phase"), id=item["id"])
                log(
                    tid,
                    "message",
                    item.get("phase"),
                    len(i["chunks"]),
                    item["text"][:40],
                )
            elif event == "turn/completed":
                r.update(status=turn["status"], finished=elapsed(), turn=turn["id"])
                log(tid, "end", turn["status"], turn.get("durationMs"))
                if "started" not in r and turn.get("durationMs"):
                    r["started"] = round(r["finished"] - turn["durationMs"] / 1000, 4)
                if not native and all(a.get("status") for a in records.values()):
                    break
    result = summary(records, parent, native, count)
    passed = report(result, extended)
    await asyncio.to_thread(
        (out / f"{mode}-trace.json").write_text, json.dumps(records, ensure_ascii=False, indent=2)
    )
    await asyncio.to_thread(
        (out / f"{mode}-summary.json").write_text, json.dumps(result, ensure_ascii=False, indent=2)
    )
    return passed


def report(result, extended):
    if extended:
        result["passed"] = (
            result["passed"]
            and result["peak_streams"] == result["expected"]
            and result["all_streams_in_same_second"] > 0
        )
    print(json.dumps({k: v for k, v in result.items() if k != "agents"}, ensure_ascii=False))
    return result["passed"]


async def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--threads", action="store_true", help="改测独立成员，不派生原生子代理")
    mode.add_argument("--long", action="store_true", help="测试原生长回复的同时出字情况")
    parser.add_argument("--verify", action="store_true", help="仅复核现有 trace，不消耗会员额度")
    parser.add_argument("--count", type=int, choices=range(1, MAX_NATIVE + 1), default=3)
    args = parser.parse_args()
    async with asyncio.timeout(480):
        return await probe(not args.threads, args.count, args.long, args.verify)


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
