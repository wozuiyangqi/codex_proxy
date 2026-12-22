"""Regression tests for private capability, attachment, action and document flows."""

import asyncio
import io
import json
import os
import secrets
import zipfile
from pathlib import Path
from uuid import uuid4

import pytest
from docx import Document
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

from swarm import api, catalog, db, engine, files, reports, workspace
from swarm.engine import Batch
from tests.test_engine import FakeCodex
from tests.test_mysql import mysql as mysql  # noqa: F401 - requested dynamically

HOST = "http://127.0.0.1:8080"
HEADERS = {"X-Swarm-Local": "1", "Origin": HOST}
USER = {"username": "新管理员", "password": secrets.token_urlsafe(16)}
OTHER = {"username": "乙", "password": secrets.token_urlsafe(16)}


def make_catalog(tmp_path, monkeypatch):
    home = tmp_path / "mock-codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    (home / "agents").mkdir(parents=True)
    (home / "agents" / "reviewer.toml").write_text(
        '# keep this line\nname="reviewer"\ndescription="测试"\ndeveloper_instructions="仅读取"\n'
    )
    for code in ("a", "b", "unbound"):
        path = home / "skills" / code
        path.mkdir(parents=True)
        (path / "SKILL.md").write_text(
            f"---\nname: {code}\ndescription: 做 {code}\n---\n只用 {code}"
        )
    return home


class Offline(FakeCodex):
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def turn(self, tid, prompt, effort=None):
        answer = "简答"
        if "长回复" in prompt.split("用户本轮问题：")[-1]:
            answer = (
                "## 评估\n\n建议先备份。\n\n| 名称 | 数量 |\n| ---- | ---- |\n| 样本 | 42 |\n\n"
                + "这是长内容。" * 180
                + "\n\n想问你：是否安排演练？"
            )
        self.events.put_nowait(
            ("item/agentMessage/delta", dict(threadId=tid, turnId=tid, itemId="part", delta=answer))
        )
        self.events.put_nowait(
            ("turn/completed", dict(threadId=tid, turn={"id": tid, "status": "completed"}))
        )
        return tid


@pytest.fixture(params=["sqlite", "mysql"])
def web(request, tmp_path, monkeypatch):
    if request.param == "mysql":
        if os.getenv("SWARM_MYSQL_TESTS") != "1":
            pytest.skip("opt-in temporary MySQL schema")
        request.getfixturevalue("mysql")
    else:
        monkeypatch.setattr(db, "ROOT", tmp_path)
        monkeypatch.setenv("SWARM_STORAGE", "sqlite")
    make_catalog(tmp_path, monkeypatch)
    monkeypatch.setattr(engine, "Codex", Offline)
    api.accounts.failures.clear()
    with TestClient(api.app, base_url=HOST, headers=HEADERS) as c:
        code = api.store.setup_path.read_text().strip()
        assert c.post("/api/auth/setup", json=USER | {"code": code}).status_code == 200
        c.post("/api/auth/create", json=OTHER).raise_for_status()
        rid = c.post("/api/rooms", json={"name": "测试"}).json()["id"]
        yield c, f"/api/rooms/{rid}"


def send(c, url, body):
    with c.websocket_connect(
        "ws://127.0.0.1:8080/ws",
        headers=HEADERS | {"Cookie": "swarm_session=" + c.cookies.get("swarm_session")},
    ) as ws:
        result = c.post(url + "/messages", json=body)
        assert result.status_code == 200, result.text[:150]
        frames = []
        while True:
            frame = ws.receive_json()
            frames.append(frame)
            if frame["type"] == "busy" and not frame["data"]:
                break
        assert any(f.get("type") == "message" and f["data"].get("chunks") for f in frames)
        c.post("/api/auth/logout").raise_for_status()
        assert ws.receive()["code"] == 4401
    c.post("/api/auth/login", json=USER).raise_for_status()
    return c.get(url).json()["messages"]


def upload(c, url, path, content):
    result = c.post(
        url + "/attachments", files={"file": (Path(path).name, content)}, data={"path": path}
    )
    assert result.status_code == 200, result.text
    return result.json()


def test_long_short_documents_and_ownership(web):
    c, url = web
    member = c.get(url).json()["members"][0]["id"]
    stream = io.BytesIO()
    Image.new("RGB", (90, 100), "blue").save(stream, format="PNG")
    image = upload(c, url, "蓝色.png", stream.getvalue())
    text = upload(c, url, "资料/子目录/测试.txt", "机密回执".encode())
    binary = upload(c, url, "sample.bin", b"\0\1\2")
    assert [image["kind"], text["kind"], binary["kind"]] == ["image", "text", "binary"]
    for item in (image, text):
        prev = c.get(url + "/attachments/" + item["id"] + "?preview=true")
        assert prev.status_code == 200 and prev.content
    assert c.delete(url + "/attachments/" + binary["id"]).status_code == 200
    batch = str(uuid4())
    body = dict(
        text="长回复，1000 字",
        request_id=batch,
        members=[member],
        attachments=[image["id"], text["id"]],
    )
    messages = send(c, url, body)
    assert len(messages) == 2
    user, reply = messages
    assert reply["status"] == "done"
    assert user["report"]["predicted"] and user["report"]["status"] == "ready"
    assert user["report"]["questions"][0]["text"] == "是否安排演练？"
    assert c.post(url + "/messages", json=body).json()["batch"] == batch
    assert c.post(url + "/messages", json=body | {"request_id": str(uuid4())}).status_code == 409
    assert c.delete(url + "/attachments/" + image["id"]).status_code == 404
    docurl = url + "/reports/" + batch + ".docx"
    output = c.get(docurl)
    assert output.status_code == 200 and output.headers["content-disposition"].startswith(
        "attachment"
    )
    doc = Document(io.BytesIO(output.content))
    assert doc.tables[0].cell(1, 1).text == "42"
    assert "长内容" in "".join(p.text for p in doc.paragraphs)
    assert "机密回执" not in "".join(p.text for p in doc.paragraphs)
    path = reports.output_path(api.store, user["room"], batch)
    assert path.stat().st_mode & 0o777 == 0o600
    path.unlink()
    assert c.get(docurl).status_code == 200 and path.is_file()
    zipped = url + "/messages/" + str(user["id"]) + "/files.zip"
    assert (
        zipfile.ZipFile(io.BytesIO(c.get(zipped).content)).read(text["path"]).decode() == "机密回执"
    )
    for out, expected in (("auto", "inline"), ("word", "ready")):
        short = send(
            c, url, dict(request_id=str(uuid4()), members=[member], text="一句话", output=out)
        )
        assert short[-2]["report"]["status"] == expected
    new = c.post("/api/rooms", json={"name": "不同群"}).json()["id"]
    assert c.get(f"/api/rooms/{new}/attachments/" + text["id"]).status_code == 404
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    for route in (
        docurl,
        zipped,
        url + "/attachments/" + text["id"],
        url + "/attachments/" + image["id"] + "?preview=true",
    ):
        assert c.get(route).status_code == 404


def test_profiles_and_guest_sharing(web, tmp_path):
    c, url = web
    data = c.get("/api/library").json()
    assert data["editable"] and len(data["agents"]) == 1 and len(data["skills"]) == 3
    person = dict(agent="reviewer", skills=["a", "b"], role="测试", avatar=1, name="澄清")
    mid = c.post(url + "/members", json=person).json()["id"]
    target = url + f"/members/{mid}"
    current = c.get(url).json()["members"][-1]
    assert current["skills"] == ["a", "b"] and current["agent"] == "reviewer"
    assert c.put(target, json=person | {"skills": ["a", "a"]}).status_code == 422
    assert c.put(target, json=person | {"agent": "missing"}).status_code == 409
    assert c.put(target, json=person | {"access": "read"}).status_code == 409
    assert c.put(target, json=person | {"tests": True}).status_code == 422
    profile = dict(name="draft", description="草稿", instructions="协助校对")
    created = c.post("/api/library/agents", json=profile).json()
    assert c.post("/api/library/agents", json=profile).status_code == 409
    assert c.post("/api/library/agents", json=profile | {"name": "../other"}).status_code == 422
    edit = profile | {"revision": created["revision"], "instructions": "修改标点"}
    c.post("/api/library/agents", json=edit).raise_for_status()
    assert c.post("/api/library/agents", json=edit).status_code == 409
    p = "/api/library/agents/reviewer"
    reviewer = data["agents"][0]
    c.put(
        p + "/sharing", json={"shared": True, "revision": reviewer["revision"]}
    ).raise_for_status()
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    guests = c.get("/api/library").json()
    assert len(guests["agents"]) == 1 and guests["skills"] == [] and not guests["editable"]
    assert c.get("/api/library/skills/a").status_code == 404
    assert c.post("/api/library/agents", json=profile).status_code == 403
    guest = "/api/rooms/" + str(c.get("/api/rooms").json()[0]["id"])
    assert c.put(guest + "/workspace", json={"path": str(tmp_path)}).status_code == 403
    assert c.post(guest + "/members", json=person).status_code == 409
    assert c.post(guest + "/members", json=person | {"skills": []}).status_code == 200
    c.post("/api/auth/login", json=USER).raise_for_status()
    c.post(
        "/api/library/agents",
        json=dict(
            name="reviewer",
            revision=reviewer["revision"],
            description="已改变",
            instructions="测试",
        ),
    ).raise_for_status()
    assert (tmp_path / "mock-codex/agents/reviewer.toml").read_text().startswith("# keep this line")
    assert not c.get(p).json()["shared"]
    assert c.delete(target).status_code == 200
    assert all(m["id"] != mid for m in c.get(url).json()["members"])


def test_approval_and_workspace_change(web, tmp_path):
    c, url = web
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.txt").write_text("old")
    c.put(url + "/workspace", json={"path": str(root)}).raise_for_status()
    person = dict(role="审查", avatar=1, name="阿七", access="propose", tests=True)
    mid = c.post(url + "/members", json=person).json()["id"]
    rid = int(url.rsplit("/", 1)[1])

    def stage(text):
        draft = workspace.proposal(workspace.identify(str(root)), "a.txt", text)
        key = uuid4().hex
        c.portal.call(
            api.store.execute,
            "INSERT INTO swarm_actions(action_id,room,msg,member_id,status,data) VALUES (%s,%s,0,%s,'pending',%s)",
            (key, rid, mid, db.encode(draft)),
        )
        return url + "/actions/" + key

    req = stage("new")
    assert "new" in c.get(req).json()["preview"]
    assert (root / "a.txt").read_text() == "old"
    assert c.post(req, json={"approve": False}).json()["status"] == "rejected"
    assert c.post(req, json={"approve": True}).status_code == 409
    assert (root / "a.txt").read_text() == "old"
    conflict = stage("second")
    good = stage("new")
    assert c.post(good, json={"approve": True}).json()["status"] == "approved"
    assert c.post(conflict, json={"approve": True}).json()["status"] == "failed"
    assert (root / "a.txt").read_text() == "new"
    expire = stage("later")
    c.put(url + "/workspace", json={"path": ""}).raise_for_status()
    assert c.post(expire, json={"approve": True}).status_code == 409
    m = c.get(url).json()["members"][-1]
    assert m["access"] == "none" and not m["tests"]
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    assert c.get(good).status_code == 404
    assert c.post(good, json={"approve": True}).status_code == 404


def test_traversal_filter_and_identity(tmp_path):
    parent = tmp_path / "inside"
    parent.mkdir()
    (tmp_path / "outside").write_text("private")
    (parent / "alias").symlink_to(tmp_path / "outside")
    (parent / "folder").symlink_to(tmp_path)
    (parent / ".env").write_text("secret")
    (parent / "read.txt").write_text("hello")
    root = workspace.identify(str(parent))
    assert workspace.listing(root) == ["read.txt"]
    assert workspace.read(root, "read.txt") == "hello"
    for p in (
        "../outside",
        "/etc/hosts",
        "..\\foo",
        ".env",
        "alias",
        "folder/outside",
        ".git/config",
        "node_modules/a",
        "secret.key",
    ):
        with pytest.raises((ValueError, OSError)):
            workspace.read(root, p)
        with pytest.raises((ValueError, OSError)):
            workspace.proposal(root, p, "blocked")
    draft = workspace.proposal(root, "next.txt", "new")
    assert not (parent / "next.txt").exists()
    workspace.apply_change(draft)
    assert (parent / "next.txt").read_text() == "new"
    parent.rename(tmp_path / "moved")
    parent.mkdir()
    with pytest.raises(ValueError):
        workspace.verify(root)


def test_documents_and_limits(tmp_path):
    doc = Document()
    doc.add_paragraph("正文检查")
    doc.save(tmp_path / "sample.docx")
    assert "正文检查" in files.document(tmp_path / "sample.docx", "sample.docx")
    pdf = PdfWriter()
    pdf.add_blank_page(width=240, height=300)
    pdf.write(tmp_path / "sample.pdf")
    assert files.document(tmp_path / "sample.pdf", "sample.pdf").strip() == ""
    with pytest.raises(ValueError):
        files.inspect(tmp_path, uuid4().hex, "坏图.png", b"not image")
    with zipfile.ZipFile(tmp_path / "sheet.xlsx", "w") as book:
        book.writestr("xl/sharedStrings.xml", "<sst><si><t>数值</t></si></sst>")
        book.writestr(
            "xl/worksheets/sheet1.xml",
            '<sheet><row><c r="A1" t="s"><v>0</v></c><c r="B1"><v>40</v></c></row></sheet>',
        )
    result = files.document(tmp_path / "sheet.xlsx", "sheet.xlsx")
    assert "A1:数值" in result and "B1:40" in result


def test_prediction_corrects_both_directions():
    assert reports.plan("给出详细方案", "parallel", 1, [], "auto")["predicted"]
    assert reports.plan("2 千字", "parallel", 1, [], "auto")["estimated"] == 2000
    assert not reports.plan("每人分析不超过 60 个汉字", "native", 10, [], "auto")["predicted"]
    plan = reports.plan("详细介绍行业", "review", 5, [], "auto")
    short = dict(step=1, content="好", status="done")
    assert plan["predicted"] and reports.decision(plan, [short] * 10)["status"] == "inline"
    shortplan = reports.plan("一句话", "parallel", 1, [], "auto")
    assert not shortplan["predicted"]
    long = short | {"content": "长" * 900}
    assert reports.decision(shortplan, [long])["status"] == "preparing"
    assert (
        reports.decision(shortplan, [short | {"content": "中" * 400}] * 6)["status"] == "preparing"
    )
    assert reports.decision(shortplan | {"output": "inline"}, [long])["status"] == "inline"
    assert reports.decision(plan | {"output": "word"}, [short])["status"] == "preparing"


async def test_role_and_skill_are_thread_scoped(tmp_path, monkeypatch):
    make_catalog(tmp_path, monkeypatch)
    monkeypatch.setattr(db, "ROOT", tmp_path)
    monkeypatch.setenv("SWARM_STORAGE", "sqlite")
    store = db.Store()
    await store.open()
    try:
        room = await store.create_room(1, "隔离")
        people = (await store.members(room))[:2]
        for p, k in zip(people, "ab", strict=True):
            p.update(agent="reviewer", skills=[k])
        await catalog.bind(store, 1, room, people)
        job = Batch(store, lambda *_: None, room, "parallel", "q", people, "")
        await job.prepare()
        reply = job.rows[1]
        job.attach(reply, "tid", "model")
        reply["turn_id"] = "a"

        async def invoke(name, turn="a"):
            fut = asyncio.get_running_loop().create_future()
            await job.tools.consume(
                reply,
                dict(
                    reply=fut,
                    tool="swarm_load_skill",
                    callId=uuid4().hex,
                    turnId=turn,
                    arguments={"name": name},
                ),
            )
            return await fut

        assert not (await invoke("b"))[2]
        assert not (await invoke("a", "expired"))[2]
        assert (await invoke("a"))[0].endswith("只用 a")
        await job.end(reply, "done")
        assert not (await invoke("a"))[2]
        saved = (await store.history(room))[1]
        assert [s["status"] for s in saved["steps"]] == ["failed", "done"]
        assert "只用 a" not in json.dumps(saved["steps"], ensure_ascii=False)
    finally:
        await store.close()


def test_private_delivery_preferences(web):
    c, url = web
    settings = {"limit": 4, "single_limit": 1500, "round_limit": 4000}
    assert c.get("/api/preferences").json() is None
    assert c.put("/api/preferences", json=settings).json() == settings
    assert c.put("/api/preferences", json=settings | {"single_limit": 0}).status_code == 422
    assert c.get("/api/preferences").json() == settings
    member = c.get(url).json()["members"][0]["id"]
    body = dict(text="长回复，1200 个汉字", request_id=str(uuid4()), members=[member])
    report = send(c, url, body | settings)[-2]["report"]
    assert report["status"] == "inline" and not report["predicted"]
    assert report["single"] == 1500 and report["total"] == 4000
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    assert c.get("/api/preferences").json() is None


async def test_recover_partial_word_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "ROOT", tmp_path)
    monkeypatch.setenv("SWARM_STORAGE", "sqlite")
    store = db.Store()
    await store.open()
    try:
        room = await store.create_room(1, "恢复文档")
        people = (await store.members(room))[:1]
        for n in (0, 210):
            job = Batch(store, lambda *_: None, room, "parallel", "测试", people, "")
            job.single_limit = 200
            await job.prepare()
            reply = job.rows[1]
            reply.update(
                status="running",
                content="测" * n,
                steps=[dict(status="done"), dict(status="running")],
            )
            await store.save(reply)
        await store.close()
        await store.open()
        history = await store.history(room)
        assert history[0]["report"]["status"] == "inline"
        assert history[2]["report"]["status"] == "ready" and history[2]["report"]["partial"]
        assert history[3]["status"] == "stopped"
        assert [s["status"] for s in history[3]["steps"]] == ["done", "failed"]
        doc = Document(reports.output_path(store, room, job.batch))
        assert "测" * 210 in [p.text for p in doc.paragraphs]
    finally:
        await store.close()


async def test_real_ten_word_when_available(tmp_path, monkeypatch):
    from tests.replay import CAPTURE, Replay

    if not CAPTURE.is_file():
        pytest.skip("run the opt-in 10-agent long probe first")
    monkeypatch.setattr(db, "ROOT", tmp_path)
    monkeypatch.setenv("SWARM_STORAGE", "sqlite")
    monkeypatch.setattr(engine, "Codex", Replay)
    store = db.Store()
    await store.open()
    try:
        room = await store.create_room(1, "十路长文")
        job = Batch(store, lambda *_: None, room, "native", "给出完整建议", [], "", native_count=10)
        await job.prepare()
        assert job.report["predicted"]
        await asyncio.wait_for(job.run(asyncio.Lock()), timeout=30)
        history = await store.history(room)
        info = history[0]["report"]
        assert await store.history(room, limit=5) == history
        assert info["replies"] == 11 and info["status"] == "ready" and not info["partial"]
        assert info["chars"] > 10000
        doc = Document(reports.output_path(store, room, job.batch))
        headings = [p.text for p in doc.paragraphs if p.style.name == "Heading 1"]
        assert headings[1].startswith("总指挥")
        for reply in history[2:]:
            assert reply["name"] + "，" + reply["role"] in headings
        assert len(list((store.private / reports.FOLDER).glob("*.docx"))) == 1
        print(
            "10-agent replay",
            info["chars"],
            "characters",
            info["size"],
            "docx bytes",
            sum(row["chunks"] for row in history[2:]),
            "child deltas",
        )
    finally:
        await store.close()
