"""A meeting note is an isolated, cited read-only turn, never an agent action."""

import asyncio
import io
import json
import zipfile

import pytest
from docx import Document

from swarm import meeting_notes as notes
from tests.test_features import OTHER, USER
from tests.test_features import web as web  # noqa: F401
from tests.test_meetings import annotated, poll, upload
from tests.test_meetings import speech as speech  # noqa: F401
from tests.test_mysql import mysql as mysql  # noqa: F401


def answer(ids):
    return {
        "summary": "仅讨论原型与设计",
        "sources": ids,
        "points": [{"text": "已提交产品需求", "sources": [ids[0]]}],
        "decisions": [],
        "actions": [{"text": "=1+1", "owner": "小吴", "due": "周五", "sources": [ids[0]]}],
        "questions": [{"text": "还有待确认的事项", "sources": [ids[-1]]}],
    }


class Writer:
    prompts = []
    starts = []
    delay = False

    def __init__(self):
        self.events = asyncio.Queue()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def start(self, **kwargs):
        self.starts.append(kwargs)
        return {"thread": {"id": "thread"}, "model": "test"}

    async def turn(self, tid, prompt, effort=None, *, output_schema=None):
        assert output_schema and not output_schema["additionalProperties"]
        self.prompts.append(prompt)
        if self.delay:
            await asyncio.Event().wait()
        turn = str(len(self.prompts))
        payload = json.loads(prompt)
        ids = (
            [s["id"] for s in payload["segments"]]
            if "segments" in payload
            else [n for group in payload["parts"] for n in group["sources"]]
        )
        result = json.dumps(answer(ids), ensure_ascii=False)
        for text in (result[:20], result[20:]):
            self.events.put_nowait(
                (
                    "item/agentMessage/delta",
                    {"threadId": tid, "turnId": turn, "delta": text, "itemId": "o"},
                )
            )
        self.events.put_nowait(
            ("turn/completed", {"threadId": tid, "turn": {"id": turn, "status": "completed"}})
        )
        return turn


@pytest.fixture
def writers(monkeypatch):
    Writer.prompts.clear()
    Writer.starts.clear()
    monkeypatch.setattr(notes, "Codex", Writer)
    return Writer


def request(c, room, record):
    members = c.get(room).json()["members"]
    return {
        "revision": record["revision"],
        "speakers": [1],
        "writers": [m["id"] for m in members[:2]],
        "mode": "minutes",
    }


def test_notes_and_document_scope(web, speech, writers):
    c, room = web
    path, record = annotated(c, room)
    body = request(c, room, record)
    result = c.post(path + "/notes", json=body)
    assert result.status_code == 200, result.text
    target = path + "/notes/" + result.json()["id"]
    out = poll(c, target, ("done", "failed"))
    assert out["status"] == "done", out
    assert len(out["writers"]) == len(writers.prompts) == 2
    assert len({w["id"] for w in out["writers"]}) == 2
    assert all(w["chunks"] == 2 and w["result"]["sources"] == [1, 3] for w in out["writers"])
    assert [s["id"] for s in out["evidence"]] == [1, 3]
    for prompt in writers.prompts:
        assert "周五提交原型" in prompt and "等设计师确认" in prompt and "小吴" in prompt
        assert "客户乙" not in prompt and "未选绝密" not in prompt and "研发例会" not in prompt
    assert all(s["tools"] == [] and not s.get("native") for s in writers.starts)
    assert all("未选绝密" not in str(s) for s in writers.starts)
    assert c.get(path).json()["notes"][0]["status"] == "done"
    cards = c.get(room).json()["messages"]
    assert len(cards) == 1 and cards[0]["report"]["meeting"]["note"] == out["id"]
    assert "未选绝密" not in str(cards) and "周五提交原型" not in str(cards)
    for ext in ("docx", "pptx", "xlsx"):
        resp = c.get(target + "/export/" + ext)
        assert resp.status_code == 200, resp.text[:160] if not resp.is_success else ""
        with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
            assert z.testzip() is None
            xml = "\n".join(z.read(name).decode() for name in z.namelist() if name.endswith(".xml"))
            assert "未选绝密" not in xml and "小吴" in xml
            if ext == "xlsx":
                assert "<f>" not in xml and "=1+1" in xml
            if ext == "docx":
                assert "00:00:05" in xml and Document(io.BytesIO(resp.content)).paragraphs
    assert len(writers.prompts) == 2
    assert c.get(target + "/export/bat").status_code == 422
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    for url in (target, target + "/export/docx"):
        assert c.get(url).status_code == 404
    c.post("/api/auth/login", json=USER).raise_for_status()
    c.delete(path).raise_for_status()
    assert c.get(target).status_code == 404
    assert c.get(room).json()["messages"] == []


def test_requires_annotation_real_members_and_valid_source(web, speech, writers):
    c, room = web
    path = upload(c, room)
    record = poll(c, path)
    body = request(c, room, record)
    assert c.post(path + "/notes", json=body).status_code == 409
    path, record = annotated(c, room)
    body = request(c, room, record)
    for invalid in (
        {"writers": [999999]},
        {"speakers": [999]},
        {"speakers": []},
        {"mode": "question", "question": " "},
        {"writers": []},
        {"speakers": [1, 1]},
    ):
        assert c.post(path + "/notes", json=body | invalid).status_code == 422
    assert c.post(path + "/notes", json=body | {"revision": 1}).status_code == 409
    assert not writers.prompts


def test_qa_cancel_and_reopen(web, speech, writers, monkeypatch):
    c, room = web
    path, record = annotated(c, room)
    data = request(c, room, record) | {"mode": "question", "question": "哪天交付？"}
    monkeypatch.setattr(writers, "delay", True)
    url = path + "/notes"
    first = c.post(url, json=data).json()
    assert c.post(url, json=data).status_code == 409
    assert c.delete(path).status_code == 409
    target = url + "/" + first["id"]
    c.post(target + "/stop").raise_for_status()
    assert poll(c, target, ("stopped",))["status"] == "stopped"
    monkeypatch.setattr(writers, "delay", False)
    again = c.post(url, json=data).json()
    row = poll(c, url + "/" + again["id"], ("done", "failed"))
    assert row["status"] == "done"
    assert "哪天交付" in writers.prompts[-1]
    assert len(c.get(path).json()["notes"]) == 2


def test_citation_validation_rejects_foreign_ids_and_invented_references():
    for ids in ([1, 2], [3000], [-1]):
        with pytest.raises(ValueError):
            notes.validate_result(answer(ids), {1, 3})
    assert notes.validate_result(answer([3, 1]), {1, 3})["sources"] == [3, 1]


def test_long_recording_partitions_preserve_each_id_once():
    rows = [{"id": i, "text": str(i) + "话" * 240} for i in range(700)]
    parts = notes.partition(rows)
    assert len(parts) > 2
    assert [v for p in parts for v in p] == rows
    assert max(len(notes.encode(p)) for p in parts) < 32000


async def test_long_turn_reduction_is_scoped_and_uses_distinct_parts(writers):
    member = {"name": "整理员", "role": "产品", "prompt": "简明"}
    writer = {"chunks": 0, "completed": 0}
    parts = [[{"id": i, "speaker": 1, "text": f"发言{i}"}] for i in range(1, 7)]

    async def update():
        pass

    out = await notes.summarize(member, writer, {"task": "会议纪要"}, parts, update)
    assert out["sources"] == [1, 2, 3, 4, 5, 6]
    assert writer["completed"] == notes.count_turns(6) == len(writers.prompts) == 9
    assert all("segments" in json.loads(p) for p in writers.prompts[:6])
    assert all("parts" in json.loads(p) for p in writers.prompts[6:])


def test_single_writer_failure_does_not_discard_other_result(web, speech, writers, monkeypatch):
    c, room = web
    path, record = annotated(c, room)
    body = request(c, room, record)
    original = notes.summarize

    async def partial(person, *args):
        if person["id"] == body["writers"][1]:
            raise ValueError("invalid reference")
        return await original(person, *args)

    monkeypatch.setattr(notes, "summarize", partial)
    run = c.post(path + "/notes", json=body).json()
    target = path + "/notes/" + run["id"]
    row = poll(c, target, ("partial", "failed"))
    assert row["status"] == "partial"
    assert row["writers"][0]["result"]["sources"] == [1, 3]
    assert c.get(target + "/export/docx", params={"writer": body["writers"][1]}).status_code == 409
    assert c.get(target + "/export/docx", params={"writer": body["writers"][0]}).status_code == 200


async def test_delivery_shows_progress_before_the_complete_result(writers):
    state = {"chunks": 0, "completed": 0}
    updates = []

    async def update():
        updates.append((state["chunks"], state["completed"]))

    await notes.summarize(
        {"name": "成员", "role": "测试", "prompt": ""},
        state,
        {"task": "会议问答"},
        [[{"id": 1, "text": "原型"}]],
        update,
    )
    assert (1, 0) in updates
