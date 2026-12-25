"""Opt-in Finder integration on a private clone of the signed release.

Only a throwaway login and test clicks are added to the temporary WebKit page.
LaunchServices, application delegate, native transfer, Vue and speech are real.
"""

import asyncio
import hashlib
import json
import os
import plistlib
import re
import secrets
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import httpx

from tests.desktop_live import SERVICE, server
from tests.meeting_live import DIGEST, SAMPLE

DRIVER = """
const q = selector => document.querySelector(selector)
const wait = async fn => {
  for(let n = 0; n < 500; n++) {
    if(fn()) return
    await new Promise(r => setTimeout(r, 100))
  }
  throw new Error('timeout')
}
const fill = (selector, value) => {
  const e = q(selector)
  e.value = value
  e.dispatchEvent(new Event('input', {bubbles: true}))
}
async function exercise() {
  await wait(() => q('input[autocomplete=current-password]'))
  fill('input[autocomplete=username]', account.username)
  fill('input[autocomplete=current-password]', account.password)
  q('.login-action').click()
  for (const name of files) {
    await wait(() => q('dialog.mtg[open] .mt-file b')?.textContent === name &&
                     q('.mt-hero .mt-primary:not(:disabled)'))
    if (name === files[1]) {
      const room = q('.mt-options select')
      room.selectedIndex = room.selectedIndex ? 0 : 1
      room.dispatchEvent(new Event('change', {bubbles: true}))
      await new Promise(r => setTimeout(r, 100))
    }
    q('.mt-hero .mt-primary').click()
    await wait(() => !q('.mt-file'))
  }
}
void exercise()
"""


async def create(data, account):
    async with server(data) as (info, _, c):
        code = (await asyncio.to_thread(Path(info["setup"]).read_text)).strip()
        (await c.post("/api/auth/setup", json=account | {"code": code})).raise_for_status()
        rooms = (await c.get("/api/rooms")).raise_for_status().json()
        assert len(rooms) == 7
        (await c.post("/api/auth/logout")).raise_for_status()
        return Path(info["data"])


def pids(program):
    result = subprocess.run(
        ["pgrep", "-f", "^" + re.escape(str(program)) + "( |$)"], text=True, capture_output=True
    )
    return list(map(int, result.stdout.split()))


def session(binary, account):
    for _ in range(140):
        for pid in pids(binary):
            child = subprocess.run(
                ["pgrep", "-P", str(pid), "-f", "Service/runtime/bin/python"],
                capture_output=True,
                text=True,
            ).stdout.strip()
            if child.isdecimal():
                out = subprocess.run(
                    ["lsof", "-n", "-P", "-a", "-p", child, "-iTCP", "-sTCP:LISTEN"],
                    capture_output=True,
                    text=True,
                ).stdout
                port = re.search(r"127\.0\.0\.1:(\d+) \(LISTEN\)", out)
                if port:
                    base = "http://127.0.0.1:" + port[1]
                    c = httpx.Client(
                        base_url=base,
                        headers={"Origin": base, "X-Swarm-Local": "1"},
                        timeout=12,
                        trust_env=False,
                    )
                    (c.post("/api/auth/login", json=account)).raise_for_status()
                    return c
        time.sleep(0.2)
    raise RuntimeError("no test service")


def exercise(root):
    assert hashlib.sha256(SAMPLE.read_bytes()).hexdigest() == DIGEST
    data = root / "data"
    data.mkdir()
    account = {"username": "打开录音验收", "password": secrets.token_urlsafe(20)}
    private = asyncio.run(create(data, account))
    names = ["从访达打开.m4a", "运行中打开.mp3"]
    for file in names:
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", SAMPLE, root / file], check=True)
    qa = root / "MeetingQA.app"
    prod = SERVICE.parents[2]
    subprocess.run(["ditto", prod, qa], check=True)
    plist = qa / "Contents/Info.plist"
    properties = plistlib.loads(plist.read_bytes())
    properties["CFBundleIdentifier"] = "local.codexswarm.meetingqa." + uuid4().hex
    properties["CFBundleDisplayName"] = "GPTBot 录音验收"
    plist.write_bytes(plistlib.dumps(properties))
    ui = qa / "Contents/Resources/Service/frontend/dist"
    (ui / "assets/qa.js").write_text(
        "const account=" + json.dumps(account) + ", files=" + json.dumps(names) + "\n" + DRIVER
    )
    page = ui / "index.html"
    page.write_text(
        page.read_text().replace(
            "</body>", '<script type="module" src="/assets/qa.js"></script></body>'
        )
    )
    binary = qa / "Contents/MacOS/GPTBot"
    assert binary.read_bytes() == (prod / "Contents/MacOS/GPTBot").read_bytes()
    subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", qa], check=True)
    c = None
    try:
        active = None
        for n, file in enumerate(names):
            args = ["open", "-a", str(qa)]
            if n == 0:
                args += ["-n", "--env", "SWARM_DATA_DIR=" + str(data)]
            subprocess.run([*args, str(root / file)], check=True, timeout=20)
            if not c:
                c = session(binary, account)
                rooms = c.get("/api/rooms").raise_for_status().json()
                assert len(rooms) == 7
            deadline = time.monotonic() + 60
            while True:
                rows = []
                for room in rooms:
                    rid = room["id"]
                    recordings = c.get(f"/api/rooms/{rid}/meetings").raise_for_status().json()
                    rows.extend(
                        (r["title"], rid, r["status"], r["created"]) for r in recordings["items"]
                    )
                rows.sort(key=lambda r: r[-1])
                if len(rows) == n + 1 and rows[-1][2] == "ready":
                    break
                if time.monotonic() > deadline or any(r[2] == "failed" for r in rows):
                    raise RuntimeError("Open failed", n, rows, len(pids(binary)))
                time.sleep(0.25)
            matching = pids(binary)
            assert len(matching) == 1 and active in (None, matching[0])
            active = matching[0]
            assert rows[-1][0] == Path(file).stem
            print("PASS", "warm" if n else "cold", file, "ready", flush=True)
        assert len({r[1] for r in rows}) == 2
        assert len(list((private / "meetings").glob("*/audio.wav"))) == 2
        print("PASS LaunchServices, login, room choice and two transcriptions in the same app")
    finally:
        if c:
            c.close()
        # Only terminate processes whose executable is the uniquely named test copy.
        for pid in pids(binary):
            os.kill(pid, signal.SIGTERM)
        for _ in range(60):
            if not pids(binary):
                break
            time.sleep(0.1)
        time.sleep(1.5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="gptbot-open-") as base:
        exercise(Path(base).resolve())
