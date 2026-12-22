"""Opt-in real service check. Creates a room; uses the logged-in account's quota."""

import argparse
import asyncio
import getpass
import json
import time
from pathlib import Path
from uuid import uuid4

import httpx
import websockets

ORIGIN = "http://127.0.0.1:8080"


async def check(mode, count, credentials, origin=ORIGIN):
    async with httpx.AsyncClient(
        base_url=origin,
        headers={"X-Swarm-Local": "1", "Origin": origin},
        trust_env=False,
        timeout=40,
    ) as api:
        login = await api.post("/api/auth/login", json=credentials)
        login.raise_for_status()
        res = await api.get("/api/account")
        res.raise_for_status()
        print(
            "Codex",
            res.json()["plan"],
            "models",
            len(res.json()["models"]),
            "limits",
            len(res.json()["limits"]),
            flush=True,
        )
        cookie = "swarm_session=" + api.cookies.get("swarm_session")
        async with websockets.connect(
            origin.replace("http://", "ws://") + "/ws",
            origin=origin,
            additional_headers={"Cookie": cookie},
            proxy=None,
        ) as ws:
            room = (
                (
                    await api.post(
                        "/api/rooms",
                        json={
                            "name": {
                                "native": "蜂群架构评审",
                                "named": "团队协作方案",
                                "parallel": "群聊设计讨论",
                            }[mode]
                            + f" · {count} 人",
                            "scenario": "cto" if count > 3 and mode != "native" else "",
                        },
                    )
                )
                .raise_for_status()
                .json()["id"]
            )
            path = f"/api/rooms/{room}"
            members = (await api.get(path)).json()["members"][:count]
            question = (
                "设计一个本地多代理群聊，如何让每位成员的回复实时显示、互不串台，刷新后还能继续？"
                f"请 {count} 位子代理各写 500 字左右，用小标题说明具体措施和一个例子。最后由总指挥用 100 字以内总结。"
                if mode == "native"
                else "怎样避免一条群消息被重复发送？每位成员用两句话、80 字以内提出自己最看重的措施。"
            )
            if mode == "named":
                question = "我们要在一个周末做出 AI 群聊的首版，每位成员请从自己的职责出发给出一个关键交付项，限 90 字。总指挥用一句话定优先级。"
            if count > 3 and mode == "named":
                question = "公司准备上线本地多用户 AI 群聊，如何判断具备上线条件？各位结合本职工作给出两条具体的验收建议，每位 150 字左右。总指挥最后列出三项优先行动。"
            req = {
                "request_id": str(uuid4()),
                "text": question,
                "mode": "native" if mode == "named" else mode,
                "native_count": count,
                "limit": count,
                "members": [] if mode == "native" else [m["id"] for m in members],
            }
            response = await api.post(path + "/messages", json=req)
            response.raise_for_status()
            assert (await api.post(path + "/messages", json=req)).json() == response.json()
            states = {}
            start = time.monotonic()
            while True:
                data = json.loads(await asyncio.wait_for(ws.recv(), 120))
                if data["room"] != room:
                    continue
                if data["type"] == "busy" and not data["data"]:
                    break
                if data["type"] != "message" or not data["data"]["step"]:
                    continue
                m = data["data"]
                state = states.setdefault(m["id"], {"events": 0, "id": m["id"], "name": m["name"]})
                state["events"] += 1
                t = round(time.monotonic() - start, 3)
                if state.get("status") != m["status"]:
                    print(t, m["name"], m["status"], m["detail"][:100], m["chunks"], flush=True)
                if (
                    m["content"]
                    and m["content"] != state.get("content")
                    and m["status"] == "running"
                ):
                    state.setdefault("first", t)
                    state["last"] = t
                state.update(
                    status=m["status"],
                    chunks=m["chunks"],
                    content=m["content"],
                    thread=m["thread_id"],
                )
            db = (await api.get(path)).json()
            assert not db["busy"]
            assert len(db["messages"]) == 1 + len(states)
            for m in db["messages"]:
                if not m["step"]:
                    continue
                state = states[m["id"]]
                state["persisted"] = m["content"] == state["content"]
                del state["content"]
            print(json.dumps(states, ensure_ascii=False, indent=2))
            await asyncio.to_thread(Path(".runtime").mkdir, exist_ok=True, mode=0o700)
            await asyncio.to_thread(
                Path(".runtime", f"web-{mode}-{count}.json").write_text,
                json.dumps(states, ensure_ascii=False, indent=2),
            )
            assert all(
                x["status"] == "done"
                and x["persisted"]
                and x["chunks"] >= 2
                and x["last"] > x["first"]
                for x in states.values()
            )
            if mode == "named":
                assert {m["member"] for m in db["messages"] if m["member"]} == {
                    m["id"] for m in members
                }
            assert len({x["thread"] for x in states.values()}) == (
                count if mode == "parallel" else count + 1
            )
            agents = [x for x in states.values() if x["name"] != "总指挥"]
            await api.post("/api/auth/logout")
            print(
                "overlap",
                round(min(x["last"] for x in agents) - max(x["first"] for x in agents), 3),
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="新建验收群并消耗本机会员额度")
    parser.add_argument("mode", choices=["native", "parallel", "named"])
    parser.add_argument("--count", type=int, choices=range(1, 11), default=3)
    args = parser.parse_args()
    credentials = {
        "username": input("GPTBot 用户名 > ").strip(),
        "password": getpass.getpass("GPTBot 密码 > "),
    }
    asyncio.run(check(args.mode, args.count, credentials))
