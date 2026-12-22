from uuid import uuid4

from swarm import api
from tests.test_features import OTHER, send
from tests.test_features import web as web
from tests.test_mysql import mysql as mysql  # noqa: F401
from tests.test_office import inspect_file, sample_sheet, sample_slides


def test_explicit_exports_materialize_alongside_word_once_and_are_private(web, monkeypatch):
    from swarm import delivery

    calls = []

    async def content(question, answers, formats, context, images):
        calls.append((question, answers, formats))
        return dict(slides=sample_slides(), sheets=[sample_sheet()])

    monkeypatch.setattr(delivery, "describe", content)
    c, url = web
    member = c.get(url).json()["members"][0]["id"]
    batch = str(uuid4())
    rows = send(
        c, url, dict(text="长回复，给我生成3页ppt和一个excel", members=[member], request_id=batch)
    )
    plan = rows[0]["report"]
    assert plan["status"] == "ready" and set(plan["exports"]) == {"pptx", "xlsx"}
    assert len(calls) == 1 and "长内容" in str(calls[0][1])
    for kind in ("pptx", "xlsx", "docx"):
        address = url + "/reports/" + batch + "." + kind
        response = c.get(address)
        assert response.status_code == 200, response.text[:150]
        assert kind in response.headers["content-disposition"]
        if kind != "docx":
            info = plan["exports"][kind]
            assert info["status"] == "ready", info
            assert info["size"] == len(response.content)
            inspect_file(response.content)
            file = delivery.path(api.store, int(url.split("/")[-1]), batch, kind, 1)
            file.unlink()
            assert c.get(address).status_code == 200 and file.exists()
    assert len(calls) == 1
    other = str(uuid4())
    rows = send(c, url, dict(text="只分析 PPT 里的 Excel", members=[member], request_id=other))
    assert len(calls) == 1
    assert c.get(url + "/reports/" + other + ".pptx").status_code == 404
    c.post("/api/auth/login", json=OTHER).raise_for_status()
    for kind in ("pptx", "xlsx"):
        assert c.get(url + "/reports/" + batch + "." + kind).status_code == 404


def test_export_failure_leaves_word_downloadable_and_retry_never_replays_actions(web, monkeypatch):
    from swarm import delivery

    c, url = web
    member = c.get(url).json()["members"][0]["id"]
    batch = str(uuid4())

    async def fail(*args):
        raise ValueError("never show private diagnostics")

    monkeypatch.setattr(delivery, "describe", fail)
    rows = send(
        c, url, dict(text="生成一个 Excel", members=[member], request_id=batch, output="word")
    )
    plan = rows[0]["report"]
    assert plan["exports"]["xlsx"]["status"] == "error"
    assert "private" not in str(plan)
    assert plan["status"] == "ready"
    assert c.get(url + "/reports/" + batch + ".docx").status_code == 200

    async def recover(*args):
        return {"sheets": [sample_sheet()]}

    monkeypatch.setattr(delivery, "describe", recover)
    assert c.post(url + "/reports/" + batch + ".pptx/retry").status_code == 404
    c.post(url + "/reports/" + batch + ".xlsx/retry").raise_for_status()
    assert c.get(url + "/reports/" + batch + ".xlsx").status_code == 200
    assert len(c.get(url).json()["messages"]) == len(rows)
