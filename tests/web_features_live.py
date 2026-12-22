"""First-run verification for an isolated local .app service. Does not touch the real DB."""

import argparse
import io
import json
import secrets
import time
import zipfile
from pathlib import Path
from uuid import uuid4

import httpx
from docx import Document
from websockets.sync.client import connect

from tests.binding_live import example


def run(port, root, live):
    assert port != 8080 and root.resolve().is_relative_to(Path(".runtime").resolve())
    assert root.resolve().name.startswith(("app-test", "smoke-"))
    base = f"http://127.0.0.1:{port}"
    with httpx.Client(
        base_url=base + "/api",
        headers={"Origin": base, "X-Swarm-Local": "1"},
        trust_env=False,
        timeout=80,
    ) as c:
        status = c.get("/auth/status").raise_for_status().json()
        assert status["setup"] and not status["user"]
        assert status["setup_path"] == ".runtime/local-db/owner-setup.txt"
        code = (root / status["setup_path"]).read_text().strip()
        data = {"username": "本机验证", "password": secrets.token_urlsafe(18)}
        assert c.post("/auth/setup", json=data | {"code": code}).raise_for_status().json()["owner"]
        rooms = c.get("/rooms").raise_for_status().json()
        assert len(rooms) == 7 and not any(r["preview"] for r in rooms)
        print("7 clean rooms, no sample messages", flush=True)
        catalog = c.get("/library").raise_for_status().json()
        print("library", len(catalog["agents"]), len(catalog["skills"]), flush=True)
        url = "/rooms/" + str(rooms[0]["id"])
        person = c.get(url).raise_for_status().json()["members"][0]
        mid = person.pop("id")
        person.pop("room")
        person.update(
            agent="backend_reviewer",
            skills=["kafka-development", "database-migration"],
            effort="low",
        )
        c.put(url + "/members/" + str(mid), json=person).raise_for_status()
        marker = secrets.token_hex(3)
        stages = []
        for name, payload in (("红图.png", example()), ("测试文件夹/回执.txt", marker.encode())):
            resp = c.post(
                url + "/attachments",
                files={"file": (name.split("/")[-1], payload)},
                data={"path": name},
            )
            item = resp.raise_for_status().json()
            stages.append(item)
            preview = c.get(url + "/attachments/" + item["id"] + "?preview=true").raise_for_status()
            assert preview.content
        assert [s["kind"] for s in stages] == ["image", "text"]
        print("images, nested path, previews and binding ok", flush=True)
        if not live:
            return
        plan = c.get("/account").raise_for_status().json()
        print("Codex", plan["plan"], len(plan["models"]), "models", flush=True)
        batch = str(uuid4())
        body = dict(
            text="请逐个加载两个绑定技能，读取附件 1 和 2。首句写出图中颜色、图形和文本回执。详细评审 Kafka 重投时订单去重表的在线迁移方案，正文 1000 至 1300 个汉字，包括一张表格。末尾用‘想问你：’提一个澄清问题。",
            mode="parallel",
            request_id=batch,
            members=[mid],
            attachments=[s["id"] for s in stages],
        )
        seen = []
        with connect(
            base.replace("http", "ws", 1) + "/ws",
            origin=base,
            additional_headers={"Cookie": "swarm_session=" + c.cookies.get("swarm_session")},
            proxy=None,
        ) as ws:
            c.post(url + "/messages", json=body).raise_for_status()
            started = time.monotonic()
            while time.monotonic() - started < 700:
                frame = json.loads(ws.recv(timeout=650))
                if frame["type"] == "busy" and frame["data"] is False:
                    break
                if frame["type"] == "message":
                    m = frame["data"]
                    if m["member"] == mid and m["chunks"]:
                        seen.append(m["chunks"])
                        if len(seen) % 60 == 1:
                            print("received", m["chunks"], "deltas", flush=True)
        data = c.get(url).raise_for_status().json()
        question, reply = data["messages"][-2:]
        print(
            "stream",
            len(set(seen)),
            reply["chunks"],
            reply["status"],
            reply["detail"][:150],
            "report",
            question["report"],
            flush=True,
        )
        assert len(set(seen)) > 2 and reply["status"] == "done"
        assert all(term in reply["content"] for term in (marker, "红", "三角"))
        assert question["report"]["status"] == "ready" and question["report"]["predicted"]
        payload = c.get(url + "/reports/" + batch + ".docx").raise_for_status().content
        (root / "download.docx").write_bytes(payload)
        doc = Document(io.BytesIO(payload))
        assert marker in "".join(p.text for p in doc.paragraphs)
        zipped = c.get(url + f"/messages/{question['id']}/files.zip").raise_for_status().content
        assert zipfile.ZipFile(io.BytesIO(zipped)).read("测试文件夹/回执.txt") == marker.encode()
        print("Word bytes", len(payload), "tables", len(doc.tables), "zip ok", flush=True)
        (root / "trace.json").write_text(
            json.dumps(
                {
                    "report": question["report"],
                    "messages": len(data["messages"]),
                    "steps": reply["steps"],
                    "ws_updates": len(set(seen)),
                    "chunks": reply["chunks"],
                    "passed": True,
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("port", type=int)
    parser.add_argument("root", type=Path)
    parser.add_argument("--live", action="store_true")
    options = parser.parse_args()
    run(options.port, options.root, options.live)
