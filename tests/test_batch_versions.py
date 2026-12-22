import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from swarm import api, db
from swarm.engine import Batch


@pytest.mark.asyncio
async def test_history_excludes_later_attempts(monkeypatch):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    for sql in db.EXTENSIONS:
        if any(name in sql for name in ("swarm_rounds ", "swarm_reports ", "swarm_attempts ", "swarm_retry_requests ")):
            con.execute(sql)
    con.execute("CREATE TABLE messages(id INTEGER, room INTEGER, batch TEXT, member INTEGER, "
                "name TEXT, status TEXT, content TEXT, detail TEXT)")

    async def query(sql, args):
        return [dict(row) for row in con.execute(sql.replace("%s", "?"), args)]

    monkeypatch.setattr(api, "store", SimpleNamespace(all=query))
    batch = uuid4()
    key = (1, str(batch))
    con.execute("INSERT INTO swarm_rounds VALUES (?,?,2,'{}')", key)
    con.execute("INSERT INTO swarm_reports(room,batch,info) VALUES (?,?,?)",
                (*key, json.dumps({"revision": 2})))
    con.execute("INSERT INTO swarm_retry_requests VALUES (?,?,?,2,'[4,5]',?)",
                (*key, str(uuid4()), json.dumps({"revision": 1})))
    for i, member in enumerate([1, 2, 3, 4, 5, 4, 5], 1):
        con.execute("INSERT INTO swarm_attempts VALUES (?,?,?,?,?)",
                    (*key, 1 if i <= 5 else 2, member, i))
        con.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?)",
                    (i, *key, member, str(member), "failed" if i in (4, 5) else "done", str(i), ""))
    for rev, ids in [(1, [1, 2, 3, 4, 5]), (2, [1, 2, 3, 6, 7])]:
        data = await api.batch_report(None, 1, batch, rev)
        assert data["report"]["revision"] == rev
        assert [r["id"] for r in data["answers"]] == ids
    with pytest.raises(HTTPException) as err:
        await api.batch_report(None, 2, batch, 1)
    assert err.value.status_code == 404
    con.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", [1, 2])
async def test_provider_retry_requests_interrupt(revision):
    msg = dict(id=7, member=5, turn_id="turn", status="running")
    event = ("error", dict(threadId="thread", turnId="turn", willRetry=True))
    job = SimpleNamespace(supervision=None, by_thread={"thread": msg}, ignored=set(),
                          client=SimpleNamespace(events=SimpleNamespace(get=AsyncMock(return_value=event))),
                          mode="parallel", report={"revision": revision},
                          interrupt=AsyncMock(), end=AsyncMock())
    await Batch.event(job)
    job.interrupt.assert_awaited_once_with(msg)
    assert job.end.await_args.args[:2] == (msg, "failed")
