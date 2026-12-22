"""Opt-in integration probe. Costs ChatGPT allowance. Uses only disposable local test data."""

import argparse
import asyncio
import io
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw

os.environ["SWARM_CLEAN_INSTALL"] = "1"
os.environ["SWARM_STORAGE"] = "sqlite"

from swarm import catalog, db, files, reports, workspace
from swarm.engine import Batch


def example():
    stream = io.BytesIO()
    img = Image.new("RGB", (300, 240), "white")
    ImageDraw.Draw(img).polygon(((150, 10), (20, 220), (280, 220)), fill="red")
    img.save(stream, format="PNG")
    return stream.getvalue()


async def check(mode, out):
    start = time.monotonic()
    calls = {}

    def on_send(room, frame):
        if frame["type"] != "message":
            return
        row = frame["data"]
        tag = tuple((x["title"], x["status"], x.get("receipt")) for x in row.get("steps", ()))
        if calls.get(row["id"]) != tag:
            calls[row["id"]] = tag
            print(
                round(time.monotonic() - start, 1),
                row["name"],
                row["status"],
                tag[-1:] if tag else row["detail"][:55],
                flush=True,
            )

    with tempfile.TemporaryDirectory(prefix="swarm-proof-") as tmp:
        original = db.ROOT
        root = await asyncio.to_thread(Path(tmp).resolve)
        db.ROOT = root
        store = db.Store()
        await store.open()
        try:
            room = await store.create_room(1, "隔离联调")
            people = (await store.members(room))[: 2 if mode == "native" else 1]
            project = root / "sample"
            project.mkdir()
            project_code = secrets.token_hex(3)
            upload_code = secrets.token_hex(3)
            (project / "orders.sql").write_text(
                f"-- 项目回执 {project_code}。MySQL 8，旧写入方暂时不提供新字段。\nALTER TABLE ledger ADD event_key VARCHAR(64) NOT NULL;"
            )
            await store.change_workspace(room, workspace.identify(str(project)))
            for p, role, skill in zip(
                people,
                ("backend_reviewer", "sql_reviewer"),
                ("kafka-development", "rabbitmq-development"),
                strict=False,
            ):
                p.update(agent=role, skills=[skill, "database-migration"], access="read")
            q = (
                "逐一调用绑定技能。使用 swarm_read_file 阅读项目 orders.sql，用 swarm_attachment 依次查看附件 1 和 2。"
                "首句写出项目回执、附件回执及图片中图形的颜色和形状。请基于两个技能，中文简要评估订单重复消费与在线迁移风险。"
                "最后单独一行用“想问你：”提一个有关上线的问题。"
            )
            job = Batch(store, on_send, room, mode, q, people, "")
            job.project = await catalog.bind(store, 1, room, people)
            job.files = [
                await files.stage(store, room, "设计图.png", example()),
                await files.stage(
                    store,
                    room,
                    "材料/说明.txt",
                    f"附件回执 {upload_code}。多个消息队列均可能在提交后重投订单。".encode(),
                ),
            ]
            job.output = "word"
            await job.prepare()
            await job.run(asyncio.Lock())
            rows = await store.history(room)
            trace = dict(
                mode=mode,
                seconds=round(time.monotonic() - start, 1),
                members=[],
                report=rows[0].get("report"),
            )
            for m in rows[1:]:
                if not m.get("member"):
                    print("汇总", m["status"], m["detail"])
                    continue
                step = m.get("steps", [])
                text = m["content"]
                seen = [s.get("skill") for s in step if s.get("skill") and s["status"] == "done"]
                expected = next(p for p in people if p["id"] == m["member"])
                good = (
                    m["status"] == "done"
                    and m["chunks"] > 1
                    and set(seen) == set(expected["skills"])
                    and all(mark in text for mark in (project_code, upload_code, "红", "三角"))
                    and any(s["kind"] == "agent" and s["detail"] == expected["agent"] for s in step)
                )
                trace["members"].append(
                    dict(
                        agent=expected["agent"],
                        status=m["status"],
                        detail=m["detail"],
                        thread=m["thread_id"],
                        turn=m["turn_id"],
                        chunks=m["chunks"],
                        steps=step,
                        content=text,
                        passed=good,
                    )
                )
                print(expected["agent"], good, m["chunks"], m["detail"], text[:150])
            trace["passed"] = (
                len(people) == len(trace["members"])
                and all(r["passed"] for r in trace["members"])
                and trace["report"]["status"] == "ready"
            )
            out.parent.mkdir(parents=True, exist_ok=True)
            out.with_suffix(".json").write_text(json.dumps(trace, ensure_ascii=False, indent=2))
            report = reports.output_path(store, room, job.batch)
            if report.is_file():
                out.with_suffix(".docx").write_bytes(report.read_bytes())
            assert trace["passed"], "未通过全部回执核验"
        finally:
            await store.close()
            db.ROOT = original


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("native", "parallel"), default="native")
    args = parser.parse_args()
    asyncio.run(check(args.mode, Path(".runtime") / ("proof-" + args.mode)))
