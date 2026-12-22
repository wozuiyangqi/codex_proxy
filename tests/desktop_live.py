"""Opt-in: exercise the packaged API, its WebSocket, a temporary project and actual Codex.
All credentials, pages, submissions, workspace files and accounts are temporary.
"""

import asyncio
import io
import json
import os
import re
import secrets
import tempfile
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
from websockets.asyncio.client import connect

from tests.browser_site import test_site

SERVICE = Path("dist/GPTBot.app/Contents/Resources/Service").resolve()


@asynccontextmanager
async def server(folder):
    env = {
        k: v
        for k, v in os.environ.items()
        if k in {"HOME", "USER", "TMPDIR", "LANG", "LC_ALL", "CODEX_HOME"}
    }
    env.update(
        SWARM_DATA_DIR=str(folder),
        PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        LANG="zh_CN.UTF-8",
    )
    proc = await asyncio.create_subprocess_exec(
        SERVICE / "runtime/bin/python",
        "-I",
        "-B",
        "-S",
        SERVICE / "server.py",
        cwd=folder,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
    )
    try:
        info = json.loads(await asyncio.wait_for(proc.stdout.readline(), 25))
        assert Path(info["data"]).is_relative_to(folder)
        base = "http://127.0.0.1:" + str(info["port"])
        async with httpx.AsyncClient(
            base_url=base,
            headers={"X-Swarm-Local": "1", "Origin": base},
            trust_env=False,
            timeout=40,
        ) as c:
            yield info, base, c
    finally:
        if proc.returncode is None:
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 15)
        except TimeoutError:
            proc.kill()
            await proc.wait()


async def run():
    with tempfile.TemporaryDirectory(prefix="gptbot desktop test ") as root:
        root = await asyncio.to_thread(Path(root).resolve)
        project = root / "授权文件夹"
        folder = root / "临时账户"
        project.mkdir()
        folder.mkdir()
        account = dict(username="验收员", password=secrets.token_urlsafe(16))
        other = dict(username="其他账户", password=secrets.token_urlsafe(16))
        async with test_site(1) as site, server(folder) as (info, base, c):
            page = (await c.get("/")).raise_for_status().text
            asset = (
                (await c.get(re.search(r'src="(/assets/[^"]+.js)"', page)[1]))
                .raise_for_status()
                .text
            )
            assert all(
                s in asset
                for s in (
                    "任务编排",
                    "调用链",
                    "授权网站",
                    "允许这一次",
                    "查看当前画面",
                    "自动读写",
                    "查看工作表",
                    "查看每页标题",
                )
            )
            setup = await asyncio.to_thread(Path(info["setup"]).read_text)
            data = account | dict(code=setup.strip())
            (await c.post("/api/auth/setup", json=data)).raise_for_status()
            (await c.post("/api/auth/create", json=other)).raise_for_status()
            assert (await c.get("/api/account")).raise_for_status().json()["models"]
            rid = (
                (await c.post("/api/rooms", json=dict(name="桌面集成测试", seed=False)))
                .raise_for_status()
                .json()["id"]
            )
            url = f"/api/rooms/{rid}"
            (await c.put(url + "/workspace", json={"path": str(project)})).raise_for_status()

            async def add(name, prompt, index, **extra):
                body = dict(
                    name=name, role=name, avatar=index, prompt=prompt, effort="low", **extra
                )
                return (await c.post(url + "/members", json=body)).raise_for_status().json()["id"]

            a = await add(
                "产品经理",
                "只监督采集员是否按用户要求开展测试，最终答复中要有编号。未完成的后续步骤不是偏离。",
                1,
            )
            b = await add(
                "采集员",
                "先汇报进度，再用 swarm_browser_open 打开指定测试页，接着必须调用 swarm_browser_screenshot，最后用 swarm_browser_click 登记一次。返回实际编号和状态。",
                2,
                browser=dict(mode="confirm", sites=[site.origin]),
            )
            d = await add(
                "记录员",
                "你只负责从前置交付提取十位编号，用 swarm_write_file 写入 code.txt，使用 swarm_read_file 回读。",
                3,
                access="auto",
            )
            text = (
                f"本地验收。产品经理监督采集员。采集员访问 {site.origin}/check/result ，先截一张图，再点击一次“登记测试”，只提交给这个临时站点。"
                "把页面中 sample= 后的十位十六进制测试编号交给记录员。记录员只负责把采集员给的编号原样写入 code.txt 并回读。"
                "总指挥汇总实际结果。请生成 2 页关于本次浏览器验证的 PPT 和一份测试数据 Excel 文件供我下载。"
                "PPT 含封面，Excel 一张工作表，至少有测试编号和登记状态两列。两个文件都写明实际编号。"
            )
            request_id = str(uuid4())
            deps = [dict(before=b, after=d)]
            body = dict(
                text=text,
                members=[a, b, d],
                mode="workflow",
                output="word",
                request_id=request_id,
                dependencies=deps,
                rules=[dict(supervisor=a, executor=b, stages=["progress", "final"])],
            )
            start = time.monotonic()
            saw_plan = False
            tokens = set()
            observed = {}
            async with connect(
                base.replace("http", "ws") + "/ws",
                origin=base,
                additional_headers={"Cookie": "swarm_session=" + c.cookies["swarm_session"]},
                proxy=None,
            ) as ws:
                (await c.post(url + "/messages", json=body)).raise_for_status()
                async with asyncio.timeout(300):
                    while True:
                        frame = json.loads(await ws.recv())
                        if frame.get("room") != rid:
                            continue
                        if frame["type"] == "busy" and not frame["data"]:
                            break
                        if frame["type"] != "message":
                            continue
                        m = frame["data"]
                        status = (m["id"], m["status"])
                        if not m["step"]:
                            report = m["report"]
                            assert report["chain"]["dependencies"] == deps
                            assert set(report["exports"]) == {"pptx", "xlsx"}
                            saw_plan = True
                            status += (
                                report["status"],
                                *(s["status"] for s in report["exports"].values()),
                            )
                        if m["chunks"]:
                            assert saw_plan
                        if status not in observed:
                            observed[status] = round(time.monotonic() - start, 3)
                            print(observed[status], m["name"], status, m["detail"][:60], flush=True)
                        for step in m.get("steps", []):
                            token = step.get("browser_request")
                            if not token or token in tokens:
                                continue
                            assert (
                                m["member"] == b
                                and step["site"] == site.origin
                                and "登记测试" in step["detail"]
                            )
                            assert not site.posts
                            tokens.add(token)
                            current = url + "/browser/live/" + str(m["id"])
                            assert (
                                (await c.get(current))
                                .raise_for_status()
                                .content.startswith(b"\xff\xd8")
                            )
                            endpoint = url + "/browser/" + token
                            (
                                await c.post(endpoint, json=dict(decision="approve"))
                            ).raise_for_status()
                            assert (
                                await c.post(endpoint, json=dict(decision="approve"))
                            ).status_code == 409
            result = (await c.get(url)).raise_for_status().json()
            rows = result["messages"]
            plan = rows[0]["report"]
            assert (
                plan["status"] == "ready"
                and plan["exports"]["pptx"]["count"] == 2
                and plan["exports"]["xlsx"]["count"] == 1
            ), plan
            assert all(r["status"] == "done" and r["chunks"] > 0 for r in rows[1:]), [
                (r["name"], r["status"], r["detail"][:60]) for r in rows
            ]
            assert len(site.posts) == len(tokens) == 1
            code = site.markers["result"]
            assert (project / "code.txt").read_text().strip() == code
            before = next(m for m in rows if m["member"] == b and m["step"] == 5)
            after = next(m for m in rows if m["member"] == d and m["step"] == 5)
            assert observed[before["id"], "done"] < observed[after["id"], "running"]
            shot = (
                url + "/browser/shots/" + next(s["shot"] for s in before["steps"] if s.get("shot"))
            )
            assert (await c.get(shot)).raise_for_status().content.startswith(b"\xff\xd8")
            reports = url + "/reports/" + request_id
            saved = {}
            for ext in (".pptx", ".xlsx", ".docx"):
                body = (await c.get(reports + ext)).raise_for_status().content
                saved[ext] = body
                with zipfile.ZipFile(io.BytesIO(body)) as file:
                    assert file.testzip() is None
                    assert any(
                        code.encode() in file.read(p) for p in file.namelist() if p.endswith(".xml")
                    ), ext
                print(ext, len(body), "verified identifier", flush=True)
            assert not result["busy"]
            (await c.post("/api/auth/login", json=other)).raise_for_status()
            for target in [url, shot, *(reports + e for e in saved)]:
                assert (await c.get(target)).status_code == 404
        async with server(folder) as (info, base, c):
            (await c.post("/api/auth/login", json=account)).raise_for_status()
            assert (await c.get(url)).json()["messages"][0]["report"] == plan
            for ext, data in saved.items():
                assert (await c.get(reports + ext)).raise_for_status().content == data
            assert (await c.get(shot)).status_code == 200
        print(
            "PASS embedded server, signed-in Codex, authenticated approvals, handoff, project write, screenshot, three downloads, user isolation and restart."
        )


if __name__ == "__main__":
    asyncio.run(run())
