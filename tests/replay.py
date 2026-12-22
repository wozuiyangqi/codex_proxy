"""Offline fixture for testing the native event router using local probe captures."""

import asyncio
import json
from pathlib import Path

from swarm.engine import EXPERTS

CAPTURE = Path(".runtime/native-10-long-trace.json")


class Replay:
    delay = 0
    plan = "replay"

    def __init__(self, count=3):
        self.count = count
        self.events = asyncio.Queue()
        self.task = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def rpc(self, method, params, **kw):
        return {"data": [], "rateLimits": {}}

    async def start(self, **_):
        return {"thread": {"id": "replay-root"}, "model": "本机回放"}

    async def stop(self, *_):
        pass

    async def turn(self, tid, prompt, effort=None):
        records = json.loads(await asyncio.to_thread(CAPTURE.read_text))
        self.task = asyncio.create_task(self.play(tid, records))
        return "replay-turn"

    async def play(self, parent, records):
        schedule = []
        keys = list(EXPERTS)
        for n, (tid, agent) in enumerate(list(records.items())[: self.count]):
            item = {
                "type": "subAgentActivity",
                "agentPath": "/root/" + keys[n],
                "kind": "started",
                "agentThreadId": tid,
            }
            t = agent["started"]
            schedule.append((t, "item/started", {"threadId": parent, "item": item}))
            schedule.append((t, "turn/started", {"threadId": tid, "turn": {"id": agent["turn"]}}))
            for answer in agent["items"].values():
                if answer.get("phase") == "commentary" or not answer.get("final"):
                    continue
                for stamp, delta, turn in answer["chunks"]:
                    schedule.append(
                        (
                            stamp,
                            "item/agentMessage/delta",
                            dict(threadId=tid, turnId=turn, itemId=answer["id"], delta=delta),
                        )
                    )
                schedule.append(
                    (
                        answer["chunks"][-1][0],
                        "item/completed",
                        dict(
                            threadId=tid,
                            turnId=agent["turn"],
                            item=dict(
                                type="agentMessage",
                                id=answer["id"],
                                text=answer["final"],
                                phase="final_answer",
                            ),
                        ),
                    )
                )
            schedule.append(
                (
                    agent["finished"],
                    "turn/completed",
                    dict(threadId=tid, turn=dict(id=agent["turn"], status=agent["status"])),
                )
            )
        start = asyncio.get_running_loop().time()
        for stamp, event, data in sorted(schedule, key=lambda event: event[0]):
            dt = start + stamp * self.delay - asyncio.get_running_loop().time()
            if dt > 0.015:
                await asyncio.sleep(dt)
            self.events.put_nowait((event, data))
        self.events.put_nowait(
            (
                "item/agentMessage/delta",
                dict(
                    threadId=parent,
                    turnId="replay-turn",
                    itemId="final",
                    delta="本机测试回放完毕。",
                ),
            )
        )
        self.events.put_nowait(
            (
                "turn/completed",
                dict(threadId=parent, turn=dict(id="replay-turn", status="completed")),
            )
        )
