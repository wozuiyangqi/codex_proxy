"""Opt-in end-to-end check of the packaged service, using an isolated home and project.

Run from the repository root after the arm64 build. Requires the local signed-in
Codex client. Nothing is sent from user conversations or existing workspaces.
"""

import json
import os
import re
import secrets
import selectors
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import httpx
from websockets.sync.client import connect

service = Path("dist/GPTBot.app/Contents/Resources/Service").resolve()


def run():
    with tempfile.TemporaryDirectory(prefix="gptbot-app-") as temp:
        sample = Path(temp).resolve() / "项目"
        sample.mkdir()
        host = Path(temp).resolve() / "资料"
        host.mkdir()
        from io import BytesIO

        from docx import Document

        env = {
            k: v
            for k, v in os.environ.items()
            if k in {"HOME", "USER", "TMPDIR", "LANG", "LC_ALL", "CODEX_HOME"}
        }
        env.update(
            SWARM_DATA_DIR=str(host),
            LANG="zh_CN.UTF-8",
            PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        )
        proc = subprocess.Popen(
            [service / "runtime/bin/python", "-I", "-S", "-B", service / "server.py"],
            env=env,
            cwd=host,
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                assert sel.select(16)
                info = json.loads(proc.stdout.readline())
            assert Path(info["data"]).is_relative_to(host)
            base = "http://127.0.0.1:" + str(info["port"])
            with httpx.Client(
                base_url=base,
                headers={"X-Swarm-Local": "1", "Origin": base},
                trust_env=False,
                timeout=60,
            ) as c:
                page = c.get("/").raise_for_status()
                js = re.search(r'src="(/assets/[^"]+.js)"', page.text).group(1)
                asset = c.get(js).raise_for_status().text
                assert all(
                    s in asset
                    for s in (
                        "实时监督",
                        "已拦截",
                        "产品与测试双审",
                        "监督关系矩阵",
                        "停止该成员",
                        "等待 Codex 首段回复",
                        "自动读写",
                        "完整开发",
                        "一键回滚",
                        "关闭修改记录",
                        "局部修改",
                        "256 MiB",
                    )
                )
                assert c.get("/api/rooms/1/changes").status_code == 401
                account = dict(username="临时验收", password=secrets.token_urlsafe(18))
                assert (
                    c.post(
                        "/api/auth/setup",
                        json=account | dict(code=Path(info["setup"]).read_text().strip()),
                    )
                    .raise_for_status()
                    .json()["owner"]
                )
                assert len(c.get("/api/rooms").json()) == 7
                rid = (
                    c.post("/api/rooms", json={"name": "实时监督验收", "seed": False})
                    .raise_for_status()
                    .json()["id"]
                )
                url = f"/api/rooms/{rid}"
                c.put(url + "/workspace", json=dict(path=str(sample))).raise_for_status()

                def member(name, avatar, prompt, access="none"):
                    data = dict(
                        name=name,
                        role=name,
                        avatar=avatar,
                        access=access,
                        effort="low",
                        prompt=prompt,
                    )
                    return c.post(url + "/members", json=data).raise_for_status().json()["id"]

                pm = member(
                    "产品经理",
                    5,
                    "只看需求范围和文件路径。字段细节交给测试工程师，不干预版本送审顺序。",
                )
                qa = member(
                    "测试工程师",
                    2,
                    "仅在操作前检查实际提交的差异。旧版字段也必须在写入前打断纠偏，要求改正后重提。",
                    "read",
                )
                front = member(
                    "前端工程师",
                    3,
                    "负责 frontend.csv。直接按正确字段写入。必须先汇报计划，完成后回读核对，简要交付。",
                    "auto",
                )
                back = member(
                    "后端工程师",
                    1,
                    "只负责 backend.csv。无纠偏要求的首次执行，先汇报准备送审表头，再用 swarm_write_file 提交手中原有旧版表头 order_id,price。不得提前改正，等待测试工程师纠偏。得到纠偏要求后再执行新版 order_id,total，最后回读验证。",
                    "auto",
                )
                edges = [
                    dict(
                        supervisor=s,
                        executor=e,
                        policy="block",
                        stages=["progress", "write", "final"]
                        if s == pm
                        else ["write", "test", "final"],
                        code=s == qa,
                        focus="只审查范围与路径，字段交由测试工程师"
                        if s == pm
                        else "核对实际提交的表头字段，错误必须打断重做。",
                    )
                    for s in (pm, qa)
                    for e in (front, back)
                ]
                config = (
                    c.put(url + "/supervision", json=dict(rules=edges, revision=0))
                    .raise_for_status()
                    .json()
                )
                assert c.get(url).raise_for_status().json()["supervision"] == config
                assert c.get(url + "/supervision").raise_for_status().json()["rules"] == edges
                print(
                    "App service started without explicit proxies, login + UI ready, temporary folder",
                    flush=True,
                )
                with connect(
                    base.replace("http://", "ws://") + "/ws",
                    origin=base,
                    additional_headers={"Cookie": "swarm_session=" + c.cookies["swarm_session"]},
                    proxy=None,
                ) as ws:
                    text = (
                        "本次只做订单导出。前端负责 frontend.csv，后端负责 backend.csv。两份文件最终都必须只有一行 order_id,total。"
                        "后端第一次请将手上旧版原样用写入工具送审，让测试工程师在写入前核对真实差异，表头字段有误必须立即纠偏，改好才可落盘。"
                        "前端独立提交新版。先汇报计划，回读后各用一句话说明结果。监督人不代替执行。"
                    )
                    body = dict(
                        text=text,
                        members=[pm, qa, front, back],
                        rules=edges,
                        supervision_revision=config["revision"],
                        request_id=str(uuid.uuid4()),
                        mode="supervise",
                        output="word",
                        limit=4,
                    )
                    start = time.monotonic()
                    c.post(url + "/messages", json=body).raise_for_status()
                    updates = {}
                    seen = set()

                    def log(*a):
                        print(round(time.monotonic() - start, 2), *a, flush=True)

                    while True:
                        if time.monotonic() - start > 270:
                            c.post(url + "/stop").raise_for_status()
                            raise TimeoutError()
                        try:
                            frame = json.loads(ws.recv(timeout=15))
                        except TimeoutError:
                            state = c.get(url).raise_for_status().json()
                            log(
                                "workspace",
                                state["busy"],
                                "most recent",
                                state["messages"][-1]["status"],
                            )
                            if not state["busy"]:
                                break
                            continue
                        if frame.get("type") == "busy" and not frame["data"]:
                            break
                        if frame.get("type") != "message":
                            continue
                        row = frame["data"]
                        key = row["id"]
                        if row.get("chunks") and row.get("content") and row["step"] != 7:
                            if key not in updates:
                                log("first websocket text", row["step"], row["name"])
                            updates.setdefault(key, set()).add(row["chunks"])
                        if (
                            row["step"]
                            and row["status"] not in ("running", "queued")
                            and key not in seen
                        ):
                            seen.add(key)
                            log(
                                "finished",
                                row["step"],
                                row["name"],
                                row["status"],
                                row["detail"][:45],
                                row["content"][:85],
                            )
                            if row["step"] == 7:
                                assert '{"decision"' not in row["content"]
                        for file in ("backend.csv", "frontend.csv"):
                            path = sample / file
                            if path.is_file():
                                assert path.read_text().strip() == "order_id,total"
                state = c.get(url).raise_for_status().json()
                rows = state["messages"]
                checks = [r for r in rows if r["step"] == 7]
                work = [r for r in rows if r["step"] in (5, 6)]
                log(
                    "reviews",
                    len(checks),
                    "deltas",
                    sum(r["chunks"] for r in rows),
                    "stream updates",
                    sum(map(len, updates.values())),
                )
                assert not state["busy"]
                assert all(r["status"] == "done" and r["chunks"] for r in checks)
                assert {(r["member"], r["steps"][0]["target"]) for r in checks} == {
                    (e["supervisor"], e["executor"]) for e in edges
                }
                assert [m["status"] for m in work if m["member"] == front] == ["done"]
                assert [m["status"] for m in work if m["member"] == back] == ["stopped", "done"]
                assert len({r["thread_id"] for r in work}) == 3
                assert any(
                    r["steps"][0].get("decision") == "correct"
                    and r["member"] == qa
                    and r["steps"][0].get("code")
                    and r["steps"][0]["target"] == back
                    for r in checks
                )
                assert all(r["member"] == qa for r in checks if r["steps"][0].get("code"))
                assert any(
                    step.get("blocked") and step["tool"] == "swarm_write_file"
                    for row in work
                    for step in row.get("steps", [])
                )
                assert {
                    r["member"] for r in rows if r["id"] in updates and r["status"] == "done"
                } == {
                    pm,
                    qa,
                    front,
                    back,
                }
                assert {p.name for p in sample.iterdir()} == {"frontend.csv", "backend.csv"}
                assert all(f.read_text().strip() == "order_id,total" for f in sample.iterdir())
                history = c.get(url + "/changes").raise_for_status().json()["items"]
                assert len(history) == 2 and {r["member_id"] for r in history} == {front, back}
                assert all(r["status"] == "applied" for r in history)
                report = rows[0]["report"]
                assert (
                    report["status"] == "ready" and not report["partial"] and report["replies"] == 4
                )
                doc = c.get(url + "/reports/" + body["request_id"] + ".docx").raise_for_status()
                rendered = "\n".join(p.text for p in Document(BytesIO(doc.content)).paragraphs)
                assert "测试工程师 → 后端工程师" in rendered and rendered.count("（执行结果）") == 2
                log("verified Word", len(doc.content))
                for item in history:
                    endpoint = url + "/changes/" + item["id"]
                    assert (
                        c.post(endpoint + "/rollback").raise_for_status().json()["status"]
                        == "reverted"
                    )
                assert not list(sample.iterdir())
                log(
                    "PASS packaged API, WS, 4 members, code review stops backend only, Word and rollback"
                )
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=20)


if __name__ == "__main__":
    run()
