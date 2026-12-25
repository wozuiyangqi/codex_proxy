"""Opt-in. Real macOS windows, Cocoa pipe, bundled service, and optionally signed-in Codex.

Only the fixture process can be selected. No other windows are enumerated or captured.
Run 'python -m tests.screen_live --live' for the actual model and screenshot test.
"""

import argparse
import asyncio
import json
import os
import secrets
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import httpx
from websockets.asyncio.client import connect

from tests.desktop_live import SERVICE


async def fixture(root):
    executable = root / "QA"
    process = await asyncio.create_subprocess_exec(
        "swiftc",
        "-target",
        "arm64-apple-macos14.0",
        "-module-cache-path",
        ".runtime/macbuild/clang",
        "macos/ScreenWindow.swift",
        "macos/ScreenChannel.swift",
        "macos/tests/TestWindow.swift",
        "macos/tests/WindowService.swift",
        "-o",
        executable,
    )
    assert await process.wait() == 0
    return executable


async def run_ui(root, account, port, live, previews):
    ui = root / "UI"
    compiler = await asyncio.create_subprocess_exec(
        "swiftc",
        "-parse-as-library",
        "-target",
        "arm64-apple-macos14.0",
        "-module-cache-path",
        ".runtime/macbuild/clang",
        "macos/tests/WindowUI.swift",
        "-o",
        ui,
    )
    assert await compiler.wait() == 0
    if previews:
        destination = (Path(".runtime/screen-qa") / uuid4().hex).resolve()
        destination.mkdir(parents=True)
        print("WebKit previews:", destination, flush=True)
    client = await asyncio.create_subprocess_exec(ui, stdin=asyncio.subprocess.PIPE)
    try:
        body = account | {
            "port": port,
            "live": live,
            "previews": str(destination) if previews else None,
        }
        await client.communicate(json.dumps(body).encode())
        assert client.returncode == 0
    finally:
        if client.returncode is None:
            client.terminate()
            await client.wait()


async def run(service, live, native=False, prebuilt=False, confirm=False, ui=False, previews=False):
    with tempfile.TemporaryDirectory(prefix="gptbot-screen-fixture-") as root:
        root = await asyncio.to_thread(Path(root).resolve)
        data = root / "Data"
        await asyncio.to_thread(data.mkdir)
        binary = Path(".runtime/screen-qa/WindowService") if prebuilt else await fixture(root)
        env = {
            k: v
            for k, v in os.environ.items()
            if k in {"HOME", "USER", "TMPDIR", "LANG", "LC_ALL", "CODEX_HOME"}
        }
        env.update(PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/sbin", LANG="zh_CN.UTF-8")
        proc = await asyncio.create_subprocess_exec(
            binary,
            service.resolve(),
            data,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )

        async def state(action="state"):
            if action:
                proc.stdin.write((action + "\n").encode())
                await proc.stdin.drain()
            line = await asyncio.wait_for(proc.stdout.readline(), 25)
            if not line:
                raise RuntimeError("测试程序已退出")
            return json.loads(line)

        try:
            info = await state(None)
            print("Embedded service ready.", flush=True)
            assert Path(info["data"]).is_relative_to(data)
            base = "http://127.0.0.1:" + str(info["port"])
            async with httpx.AsyncClient(
                base_url=base,
                headers={"X-Swarm-Local": "1", "Origin": base},
                trust_env=False,
                timeout=30,
            ) as c:
                setup = await asyncio.to_thread(Path(info["setup"]).resolve)
                assert setup.is_relative_to(data)
                code = (await asyncio.to_thread(setup.read_text)).strip()
                account = dict(username="桌面验收", password=secrets.token_urlsafe(16))
                (await c.post("/api/auth/setup", json=account | dict(code=code))).raise_for_status()
                room = (
                    (await c.post("/api/rooms", json=dict(name="窗口验收", seed=False)))
                    .raise_for_status()
                    .json()["id"]
                )
                url = f"/api/rooms/{room}"
                mid = (
                    (
                        await c.post(
                            url + "/members",
                            json=dict(
                                name="验收员",
                                role="桌面测试",
                                prompt="只操作本次授权的测试窗口，按用户要求使用窗口工具。",
                                avatar=1,
                                effort="low",
                                screen="none" if ui else "auto",
                            ),
                        )
                    )
                    .raise_for_status()
                    .json()["id"]
                )
                path = url + "/screen"
                assert (await c.get(path)).json() == {"available": True}
                initial = await state()
                print("Fixture ready.", flush=True)
                if ui:
                    await run_ui(root, account, info["port"], live, previews)
                    record = await state()
                    if live:
                        records = (await c.get(url)).raise_for_status().json()["messages"]
                        worker = next(m for m in records if m["member"] == mid)
                        log = [
                            (s.get("tool"), s["status"], s.get("detail", "")[:90])
                            for s in worker["steps"]
                        ]
                        print("UI fixture receipts:", log, flush=True)
                        assert worker["status"] == "done", worker["detail"][:160]
                        assert [s[1] for s in log if s[0] == "swarm_screen_fill"] == ["done"], (
                            record
                        )
                    assert (
                        record["text"] == ("春季计划" if live else "") and record["clicks"] == 0
                    ), record
                    assert "id" not in (await c.get(path)).json()
                    print("PASS fixture verified independently.", flush=True)
                    return

                async def pick(mode, seconds):
                    response = await c.post(path, json=dict(mode=mode, member=mid, seconds=seconds))
                    assert response.status_code == 200, response.text[:180]
                    selected = response.json()
                    assert (
                        not selected["started"]
                        and selected["app"] == "测试便笺"
                        and selected["seconds"] == seconds
                    )
                    return selected

                first = await pick("read", 60)
                assert (await c.get(path + "/" + first["id"] + "/frame")).status_code == 409
                assert (await state("stop")) == initial
                for _ in range(40):
                    if "id" not in (await c.get(path)).json():
                        break
                    await asyncio.sleep(0.025)
                assert "id" not in (await c.get(path)).json()
                second = await pick("confirm", 180)
                (await c.delete(path + "/" + second["id"])).raise_for_status()
                assert (await c.delete(path + "/" + second["id"])).status_code == 409
                print(
                    "PASS private channel, two selections, native stop, app stop and no pre-send capture.",
                    flush=True,
                )
                if not live:
                    return
                chosen = await pick("confirm" if confirm else "auto", 0)
                # The fixture is the only target. Approve only the expected test
                # gestures, in order, with the exact code shown by that fixture.
                expected = [
                    ("fill", "项目名", initial["code"]),
                    ("click", "预览", ""),
                    ("scroll", "垂直滚动条", "down"),
                ]
                approvals = []
                req = str(uuid4())
                message = (
                    "在已共享的测试窗口中完成实际验收。第一步调用 swarm_screen_view，读出画面顶部验收编号后的六位大写字母或数字。"
                    "第二步使用 swarm_screen_fill 在项目名里只填入该编号。重新识别后，按最新 ref 用 swarm_screen_click 点击一次“预览”。"
                    "无论系统是否确认点击，只点一次，一定再用 swarm_screen_view 读取预览结果。看到“预览已完成”和相同编号就算成功。"
                    "然后使用 swarm_screen_scroll 向下滚动一次，重新看图核实。最后简述实际编号、预览和滚动结果。"
                )
                ticket = path + "/" + chosen["id"]
                shots = set()
                start = time.monotonic()
                async with connect(
                    base.replace("http", "ws") + "/ws",
                    origin=base,
                    additional_headers={"Cookie": "swarm_session=" + c.cookies["swarm_session"]},
                    proxy=None,
                ) as ws:
                    (
                        await c.post(
                            url + "/messages",
                            json=dict(
                                text=message,
                                mode="native" if native else "auto",
                                request_id=req,
                                screen_id=chosen["id"],
                                members=[mid] if native else [],
                            ),
                        )
                    ).raise_for_status()
                    latest = (await c.get(path)).raise_for_status().json()
                    assert latest["started"] and latest["expires"] is None
                    async with asyncio.timeout(225):
                        while True:
                            event = json.loads(await ws.recv())
                            if event.get("room") != room:
                                continue
                            if event["type"] == "busy" and not event["data"]:
                                break
                            if event["type"] != "message":
                                continue
                            msg = event["data"]
                            steps = msg.get("steps", [])
                            for i, step in enumerate(steps):
                                status = (
                                    msg["id"],
                                    i,
                                    step.get("status"),
                                    bool(step.get("awaiting_screen")),
                                )
                                if "screen_" not in step.get("tool", "") or status in shots:
                                    continue
                                shots.add(status)
                                print(
                                    round(time.monotonic() - start, 2),
                                    step["tool"],
                                    step["status"],
                                    step.get("detail", "")[:75],
                                    flush=True,
                                )
                                if (
                                    step["tool"] == "swarm_screen_view"
                                    and step["status"] == "done"
                                    and i == 0
                                ):
                                    picture = (await c.get(ticket + "/frame")).raise_for_status()
                                    assert picture.content.startswith(b"\xff\xd8")
                                if step.get("awaiting_screen"):
                                    assert confirm
                                    decision = (
                                        (await c.get(path)).raise_for_status().json()["pending"]
                                    )
                                    token = decision["token"]
                                    assert token not in json.dumps(event) and token not in approvals
                                    assert (
                                        decision["message"] == msg["id"]
                                        and len(decision["rect"]) == 4
                                    )
                                    assert (
                                        tuple(decision[k] for k in ("kind", "label", "value"))
                                        == expected[len(approvals)]
                                    )
                                    image = (await c.get(ticket + "/frame")).raise_for_status()
                                    assert image.headers[
                                        "cache-control"
                                    ] == "no-store" and image.content.startswith(b"\xff\xd8")
                                    approve = ticket + "/decision/" + token
                                    (
                                        await c.post(approve, json={"approve": True})
                                    ).raise_for_status()
                                    assert (
                                        await c.post(approve, json={"approve": True})
                                    ).status_code == 409
                                    approvals.append(token)
                record = await state()
                rows = (await c.get(url)).json()["messages"]
                worker = next(m for m in rows if m["member"] == mid)
                print("Message:", worker["status"], worker["content"][:200], flush=True)
                assert worker["chunks"] and worker["status"] == "done"
                assert initial["code"] in worker["content"].upper()
                assert record["text"] == initial["code"] and record["clicks"] == 1, record
                assert record["text"] in record["result"] and record["y"] > 0
                assert [
                    s["status"] for s in worker["steps"] if s.get("tool") == "swarm_screen_scroll"
                ] == ["done"]
                assert (
                    len(
                        [
                            s
                            for s in worker["steps"]
                            if s.get("tool") == "swarm_screen_view" and s["status"] == "done"
                        ]
                    )
                    >= 4
                )
                assert len(approvals) == (3 if confirm else 0)
                assert all(
                    key not in json.dumps(rows)
                    for key in [chosen["id"], *approvals, "awaiting_screen"]
                )
                assert (
                    "id" not in (await c.get(path)).json()
                    and (await c.get(ticket + "/frame")).status_code == 409
                )
                print(
                    "PASS signed-in Codex read fixture pixels, filled the random code, pressed once, scrolled, verified and released.",
                    flush=True,
                )
        finally:
            if proc.returncode is None:
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 8)
                except TimeoutError:
                    proc.terminate()
                    await proc.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--service", type=Path, default=SERVICE)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument(
        "--ui", action="store_true", help="Exercise the same app frontend in an isolated WKWebView."
    )
    parser.add_argument(
        "--previews", action="store_true", help="Save only synthetic WebKit test views to .runtime."
    )
    parser.add_argument("--prebuilt", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(**vars(args)))
