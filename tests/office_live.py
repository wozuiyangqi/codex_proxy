"""Opt-in: generate the actual user-downloadable report with local signed-in Codex."""

import argparse
import asyncio
import os
import shutil
import tempfile
import time
from pathlib import Path

os.environ.update(SWARM_CLEAN_INSTALL="1", SWARM_STORAGE="sqlite")

from swarm import db, delivery, reports
from swarm.engine import Batch
from tests.test_office import inspect_file

REQUEST = """请根据以下实际测试记录输出一份包含封面共 4 页的商务风 PPT，同时生成可下载的 Excel。
主题为 GPTBot 浏览器权限并发验证。所有数字来自临时本机测试站，不能推断真实网站的速度或成功率。
并行模式 4 人用时 19.98 秒，原生蜂群 4 人用时 55.46 秒，均为只读 1、自动提交 1、单次批准 1、拒绝 1，实际提交 2，独立编号和流式回复各 4。
并行模式 10 人用时 13.02 秒，原生蜂群 10 人用时 97.56 秒，均为只读 3、自动提交 3、单次批准 2、拒绝 2，实际提交 5，独立编号和流式回复各 10。
四次实测的同时请求峰值均等于参与人数。原生组包含总指挥逐个派生耗时，测试程序等齐后同步访问，不代表同时启动。每组只测了一次。
PPT 第 1 页使用纯文字封面，第 2 页用可编辑表格比较 4 人和 10 人各自的四种权限人数，第 3 页用可编辑柱状图对比四次耗时，横轴依次为并行4人、原生4人、并行10人、原生10人，单位秒，第 4 页说明测试范围和结论。
Excel 只需一张表，按并行4人、原生4人、并行10人、原生10人的顺序列出 4 行数据。列顺序固定为模式、人数、耗时（秒）、只读、自动提交、单次批准、拒绝、预计提交、实际提交。预计提交必须使用公式 =E2+F2 并逐行调整。无合计行。
成员请直接回答可核对的结论，附结果和边界说明，中文 300 字左右。"""


async def main(dest):
    with tempfile.TemporaryDirectory(prefix="gptbot-export-live-") as td:
        original, db.ROOT = db.ROOT, await asyncio.to_thread(Path(td).resolve)
        store = db.Store()
        await store.open()
        try:
            start = time.monotonic()
            room = await store.create_room(1, "测试记录", False)
            await store.execute(
                "INSERT INTO members(room,name,role,avatar,prompt,effort) VALUES(%s,%s,%s,%s,%s,%s)",
                (
                    room,
                    "小林",
                    "测试工程师",
                    3,
                    "核对用户提供的验收记录，保留数值精度，不外推。",
                    "low",
                ),
            )
            current = {}

            def show(_, ev):
                msg = ev["data"]
                plan = msg.get("report", {})
                status = (
                    msg["status"],
                    plan.get("status"),
                    [v["status"] for v in plan.get("exports", {}).values()],
                )
                if current.get(msg["id"]) != status:
                    print(round(time.monotonic() - start, 2), msg["name"], status, flush=True)
                    current[msg["id"]] = status

            job = Batch(store, show, room, "parallel", REQUEST, await store.members(room), "", 1)
            job.single_limit = 200
            await job.prepare()
            assert job.report["predicted"]
            await job.run(asyncio.Lock())
            user, reply = await store.history(room)
            plan = user["report"]
            print(
                "streamed",
                reply["chunks"],
                "chars",
                len(reply["content"]),
                "report",
                plan,
                flush=True,
            )
            assert reply["status"] == "done" and reply["chunks"] > 0
            assert plan["status"] == "ready" and plan["chars"] >= 200
            assert plan["exports"]["pptx"]["count"] == 4
            assert plan["exports"]["xlsx"]["count"] == 1
            for kind in ("pptx", "xlsx", "docx"):
                path = (
                    reports.output_path(store, room, job.batch)
                    if kind == "docx"
                    else delivery.path(store, room, job.batch, kind, 1)
                )
                if kind != "docx":
                    parts = inspect_file(path.read_bytes())
                    if kind == "pptx":
                        assert parts["ppt/slides/slide2.xml"].find(".//{*}tbl") is not None
                        assert parts["ppt/slides/slide3.xml"].find(".//{*}chart") is not None
                    else:
                        cells = {
                            c.get("r"): c
                            for c in parts["xl/worksheets/sheet1.xml"].findall(".//{*}c")
                        }
                        for i, expected in enumerate([2, 2, 5, 5], 2):
                            assert cells[f"H{i}"].findtext("{*}f") == f"E{i}+F{i}"
                            assert float(cells[f"H{i}"].findtext("{*}v")) == expected
                dest.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.copyfile(path, dest / ("GPTBot-浏览器权限并发验证." + kind))
            print(
                "PASS actual Codex replies, PowerPoint with native chart + table, Excel formulas and automatic Word"
            )
        finally:
            await store.close()
            db.ROOT = original


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("dest", type=Path)
    asyncio.run(main(parser.parse_args().dest))
