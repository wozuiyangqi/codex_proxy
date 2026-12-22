"""Opt-in Codex probe for real native and independent project tool calls, using synthetic files only."""

import argparse
import asyncio
import os
import secrets
import tempfile
from pathlib import Path

os.environ["SWARM_CLEAN_INSTALL"] = "1"
os.environ["SWARM_STORAGE"] = "sqlite"

from swarm import catalog, changes, db, workspace
from swarm.engine import Batch


async def probe(mode, patch=False):
    events = {}

    def send(room, frame):
        if frame["type"] != "message":
            return
        row = frame["data"]
        steps = row.get("steps", [])
        state = row["status"], [(s["title"], s["status"], s.get("receipt")) for s in steps]
        if events.get(row["id"]) != state:
            events[row["id"]] = state
            print(row["name"], state[0], state[1][-1:], row["detail"][:60], flush=True)

    with tempfile.TemporaryDirectory(prefix="gptbot-live-") as temp:
        original = db.ROOT
        db.ROOT = await asyncio.to_thread(Path(temp).resolve)
        store = db.Store()
        await store.open()
        try:
            folder = db.ROOT / "sample"
            folder.mkdir()
            marker = secrets.token_hex(4)
            original_bytes = ("code=" + marker + "\r\nstatus=old\r\n").encode()
            if patch:
                original_bytes = (
                    b"unchanged data\r\n" * 80000 + original_bytes + b"untouched tail\r\n" * 80000
                )
            note = folder / "note.txt"
            note.write_bytes(original_bytes)
            room = await store.create_room(1, "隔离写入验收")
            await store.change_workspace(room, workspace.identify(str(folder)))
            race = mode == "conflict"
            if race:
                (folder / "example.py").write_text("print('ok')\n")
            people = (await store.members(room))[: 1 if mode == "parallel" else 2]
            grants = ("auto", "develop") if race else ("auto", "read")
            for member, permission in zip(people, grants, strict=False):
                await store.execute(
                    "INSERT INTO swarm_bindings(member_id,config) VALUES(%s,%s)",
                    (member["id"], db.encode(dict(access=permission))),
                )
            people = (await store.members(room))[: len(people)]
            question = (
                f"请分工完成以下临时项目验收。只由 {people[0]['name']} 执行三项写操作。"
                "先用 swarm_read_file 读 note.txt，用 swarm_create_directory 创建 docs/archive 空目录。"
                "然后用 swarm_write_file 新建 docs/recovery.md，正文恰为读取到的 code 值。"
                "再用 swarm_write_file 把 note.txt 的 status=old 改为 status=new，保留 code 行。"
                "这是已授权自动读写项目，请实际调用工具，此任务无需额外确认。"
            )
            if len(people) > 1:
                question += f"另一名成员 {people[1]['name']} 仅用 swarm_read_file 读 note.txt，报告 code 值。"
            if race:
                question = (
                    "这是临时项目的并发冲突测试。两位成员必须各自先用 swarm_read_file 读 note.txt，"
                    "随后每人各尝试一次 swarm_write_file 修改同一份 note.txt，保留 code 行，"
                    f"第二行由{people[0]['name']}写成 status=A，由{people[1]['name']}写成 status=B。"
                    "无论读到什么状态，都按分工各提交一次。预期一位会被拒绝，冲突请直接报告，不得重试或写其他文件。"
                    f"另请{people[1]['name']}在写入尝试后执行 swarm_run_check，runner 为 compileall，报告结果。"
                )
            if patch:
                question = (
                    "这是临时项目局部修改验收。每人先用 swarm_search_file 在 note.txt 中查找 code=，"
                    "再用 swarm_read_lines 仅读取该行和下一行。"
                    f"只由{people[0]['name']}用 swarm_patch_file 将下一行 status=old 改为 status=new。"
                    "保留其他内容，禁止整文件读写。不负责修改的成员只读核对。"
                )
            question += "每人用一句话回复，包含实际读到的 code 值与操作结果。"
            job = Batch(store, send, room, "native" if race else mode, question, people, "")
            job.project = await catalog.bind(store, 1, room, people)
            await job.prepare()
            await asyncio.wait_for(job.run(asyncio.Lock()), 210)
            rows = await store.history(room)
            speakers = [r for r in rows if r["member"]]
            for r in speakers:
                print(r["name"], "chunks", r["chunks"], r["content"][:180], flush=True)
                for s in r.get("steps", []):
                    print(" ", s["title"], s["status"], s.get("receipt"), s["detail"][:100])
            records = (await changes.history(store, room, ""))["items"]
            print("changes", [(r["kind"], r["status"], r["path"]) for r in records])
            assert len(speakers) == len(people)
            assert all(
                r["status"] == "done" and r["chunks"] > 1 and marker in r["content"]
                for r in speakers
            )
            expected = {"swarm_search_file", "swarm_read_lines"} if patch else {"swarm_read_file"}
            for r in speakers:
                assert expected <= {s.get("tool") for s in r["steps"] if s["status"] == "done"}
            applied = [r for r in records if r["status"] == "applied"]
            if patch:
                assert len(records) == len(applied) == 1
                change = applied[0]
                assert change["kind"] == "patch" and change["edit_count"] == 1
                assert change["member_id"] == people[0]["id"] and change["has_backup"]
                assert note.read_bytes() == original_bytes.replace(b"status=old", b"status=new")
                assert not await store.all("SELECT * FROM swarm_actions")
                _, data = await changes.get(store, room, change["id"])
                assert "untouched tail" not in db.encode(data)
                assert not any(
                    s.get("tool") in {"swarm_read_file", "swarm_write_file"}
                    for r in speakers
                    for s in r["steps"]
                )
                print(
                    "file bytes",
                    len(original_bytes),
                    "journal bytes",
                    len(db.encode(data).encode()),
                    "cloned",
                    change["cloned"],
                )
            elif race:
                assert len(records) == 2 and {r["status"] for r in records} == {
                    "applied",
                    "conflict",
                }
                assert {r["member_id"] for r in records} == {p["id"] for p in people}
                winner = "A" if applied[0]["member_id"] == people[0]["id"] else "B"
                assert note.read_text().splitlines() == ["code=" + marker, "status=" + winner]
                checks = await store.all("SELECT member_id,status FROM swarm_actions")
                assert checks == [dict(member_id=people[1]["id"], status="approved")]
            else:
                assert (folder / "docs/archive").is_dir()
                assert (folder / "docs/recovery.md").read_text().strip() == marker
                assert note.read_text().splitlines() == ["code=" + marker, "status=new"]
                assert len(applied) == 3 and all(r["member_id"] == people[0]["id"] for r in applied)
                assert not await store.all("SELECT * FROM swarm_actions")
            assert {r["id"] for r in applied} <= {
                s.get("change")
                for r in speakers
                for s in r["steps"]
                if s.get("receipt") == "completed" and s["status"] == "done"
            }
            async with store.change_lock:
                for r in applied:
                    assert (await changes.rollback(store, room, r["id"]))["status"] == "reverted"
            assert note.read_bytes() == original_bytes
            assert set(folder.iterdir()) == ({note, folder / "example.py"} if race else {note})
            print("PASS", mode, "no prompts, exact original restored")
        finally:
            await store.close()
            db.ROOT = original


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["native", "parallel", "conflict"], default="native")
    parser.add_argument(
        "--patch", action="store_true", help="verify targeted editing of a large file"
    )
    args = parser.parse_args()
    if args.patch and args.mode == "conflict":
        parser.error("--patch requires native or parallel mode")
    asyncio.run(probe(args.mode, args.patch))
