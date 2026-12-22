"""Run with the extracted bundle's interpreter and an isolated SQLite store."""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

service = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(service))
sys.path.append(str(next((service / "runtime/lib").glob("python*/site-packages"))))
os.environ.update(SWARM_CLEAN_INSTALL="1", SWARM_STORAGE="sqlite")

from swarm import catalog, changes, db, workspace  # noqa: E402
from swarm.engine import Batch  # noqa: E402


async def verify():
    with tempfile.TemporaryDirectory(prefix="GPTBot smoke ") as tmp:
        db.ROOT = await asyncio.to_thread(Path(tmp).resolve)
        store = db.Store()
        await store.open()
        try:
            project = db.ROOT / "示例目录"
            project.mkdir()
            source = project / "hello.txt"
            initial = "原文\r\n".encode()
            source.write_bytes(initial)
            room = await store.create_room(1, "验收")
            await store.change_workspace(room, workspace.identify(str(project)))
            people = (await store.members(room))[:2]
            for person in people:
                await store.execute(
                    "INSERT INTO swarm_bindings(member_id,config) VALUES(%s,%s)",
                    (person["id"], db.encode(dict(access="auto"))),
                )
            people = (await store.members(room))[:2]
            job = Batch(store, lambda *_: None, room, "parallel", "验收", people, "")
            job.project = await catalog.bind(store, 1, room, people)
            await job.prepare()
            for row in job.rows[1:]:
                job.attach(row, "t" + str(row["id"]), "test")

            async def call(index, tool, **args):
                row = job.rows[index]
                reply = asyncio.get_running_loop().create_future()
                await job.tools.consume(
                    row,
                    dict(
                        tool="swarm_" + tool,
                        arguments=args,
                        reply=reply,
                        turnId="turn",
                        callId=str(1 + len(row.get("steps", []))),
                    ),
                )
                return await reply

            for index in (1, 2):
                assert (await call(index, "read_file", path="hello.txt", offset=0))[
                    0
                ].encode() == initial
            assert (await call(1, "create_directory", path="docs/empty"))[2]
            assert (await call(1, "write_file", path="docs/recovery.md", content="新建文件"))[2]
            assert (await call(1, "write_file", path="hello.txt", content="更新"))[2]
            assert not (await call(2, "write_file", path="hello.txt", content="冲突"))[2]
            assert source.read_text() == "更新"
            assert (project / "docs/recovery.md").read_text() == "新建文件"
            await store.close()
            await store.open()
            records = (await changes.history(store, room, ""))["items"]
            assert [r["status"] for r in records] == ["conflict", "applied", "applied", "applied"]
            assert records[1]["has_backup"]
            async with store.change_lock:
                for record in records[1:]:
                    await changes.rollback(store, room, record["id"])
            assert list(project.iterdir()) == [source] and source.read_bytes() == initial
            # A historical draft is not a file. Verify the installed tools can
            # distinguish expired proposals from out-of-range reads.
            draft = workspace.proposal(job.project, "swarm/recovery.py", "PRIVATE_DRAFT")
            await store.execute(
                "INSERT INTO swarm_actions(action_id,room,msg,member_id,status,data) "
                "VALUES(%s,%s,%s,%s,'expired',%s)",
                ("d" * 32, room, job.rows[1]["id"], people[0]["id"], db.encode(draft)),
            )
            message, _, ok = await call(2, "read_file", path="swarm/recovery.py")
            assert not ok and "已过期" in message and "未写入" in message
            assert "PRIVATE_DRAFT" not in message and not (project / "swarm").exists()
            page = project / "recovery-design.md"
            page.write_text("测" * 1045 + "\n")
            message, _, ok = await call(2, "read_file", path=page.name)
            assert ok and message == page.read_text() and len(message) == 1046
            message, _, ok = await call(2, "read_lines", path=page.name, start_line=2, end_line=4)
            assert not ok and "共 1 行" in message
            message, _, ok = await call(2, "read_file", path=page.name, offset=False)
            assert not ok and "offset" in message
            print("Bundled draft state, default offset, UTF-8 text and EOF diagnostics OK")
            # Use the embedded runtime for both the large file tools and a restart.
            large = project / "large.txt"
            raw = b"stable\r\n" * 160000 + b"flag=0\r\n" + b"outside\r\n" * 80000
            large.write_bytes(raw)
            matches, _, ok = await call(
                1, "search_file", path=large.name, query="flag=", start_line=1
            )
            assert ok and "160001" in matches and "outside" not in matches
            text, _, ok = await call(
                1, "read_lines", path=large.name, start_line=160001, end_line=160001
            )
            assert ok and text == "160001 | flag=0"
            assert (
                await call(
                    1,
                    "patch_file",
                    path=large.name,
                    edits=[dict(line=160001, old_text="flag=0", new_text="flag=1")],
                )
            )[2]
            assert large.read_bytes() == raw.replace(b"flag=0", b"flag=1")
            await store.close()
            await store.open()
            change = (await changes.history(store, room, ""))["items"][0]
            assert change["kind"] == "patch" and change["has_backup"] and change["edit_count"] == 1
            async with store.change_lock:
                await changes.rollback(store, room, change["id"])
            assert large.read_bytes() == raw
            print(
                "Large-file search, line read, patch, restart and undo OK. Clone:", change["cloned"]
            )
        finally:
            await store.close()
    print("Bundled auto-writes, conflict, backup, restart and reverse-order rollback OK")


asyncio.run(verify())
