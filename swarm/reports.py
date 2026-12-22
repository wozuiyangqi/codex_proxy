"""Local preflight, adaptive delivery and editable Word transcripts. No extra model call."""

import asyncio
import io
import json
import os
import re
import tempfile
from datetime import datetime
from uuid import UUID

from .db import encode
from .intent import requests

ONE_LIMIT = 900
ROUND_LIMIT = 2400
FOLDER = "reports"


def plan(question, mode, count, files, output, single=ONE_LIMIT, total=ROUND_LIMIT):
    replies = count * (2 if mode in ("review", "debate") else 1)
    level = 290 + min(len(question), 300) + min(len(files), 4) * 100
    if re.search(
        r"详细|完整|长文|报告|研究|方案|分析|文档|评审|复盘|计划|清单|分步骤|详细设计|代码|设计|review|report",
        question,
        re.I,
    ):
        level += 650
    if re.search(r"简短|简要|一句|简答|只回|不要展开|简洁|简明|short|brief", question, re.I):
        level = 90
    length = re.search(r"(\d{1,6})\s*([千kK万]?)\s*个?(?:中文|汉)?[字词]", question)
    if length:
        level = int(length[1]) * {"": 1, "k": 1000, "千": 1000, "万": 10000}[length[2].lower()]
    estimated = level * replies
    if mode in ("review", "debate", "native"):
        estimated += min(level, 250)
    predicted = output == "word" or (output == "auto" and (level >= single or estimated >= total))
    exports = requests(question)
    return dict(
        **({"exports": exports} if exports else {}),
        output=output,
        predicted=predicted,
        status="planning",
        single=single,
        total=total,
        estimated=estimated,
    )


def guidance(plan):
    if plan["output"] == "inline":
        return ""
    if plan["predicted"]:
        return (
            "预计本轮内容较长。首段用 1 至 2 句直接给出结论，后续按需使用清晰小标题、列表和表格。"
            "需要用户补充关键信息时，仅在最后另起一行写‘想问你：’和一个具体问题。"
            "不要为了篇幅重复内容。如果用户指定严格输出格式，优先遵循。"
        )
    return "以结论开头，简单问题简明答复。若回答很长，末尾确有待确认事项时，可另起一行写‘想问你：’和一个具体问题。请优先遵循用户要求的输出格式。"


def followups(rows):
    result = []
    seen = set()
    for row in sorted(rows, key=lambda m: m.get("name") != "总指挥"):
        if row["status"] != "done" or row["step"] in (0, 7, 8):
            continue
        final = row["content"].strip().split("\n")[-1].strip(" >#*-")
        match = re.fullmatch(
            r"(?:想问你|请你确认|想确认|想请你确认)[：:]\s*[*]*\s*(.{3,200}[?？])", final
        )
        if match and match[1] not in seen:
            seen.add(match[1])
            result.append({"member": row["member"], "name": row["name"], "text": match[1]})
    return result


def delivered(row):
    if row["step"] in (5, 6):
        return row["status"] == "done"
    return row["step"] not in (0, 7, 8)


def decision(plan, rows):
    sizes = [len(m["content"].strip()) for m in rows if delivered(m) and m["content"].strip()]
    # A rejected attempt is audit history, not a failed delivery after a successful retry.
    if any(r["step"] in (4, 8) for r in rows):
        executors = set(plan.get("chain", {}).get("workers", [])) or {
            r["member"] for r in rows if r["step"] in (5, 6)
        }
        completed = {r["member"] for r in rows if r["step"] in (5, 6) and delivered(r)}
        partial = (
            not completed
            or completed != executors
            or any(r["step"] in (3, 4, 8) and r["status"] != "done" for r in rows)
        )
    else:
        partial = any(r["status"] != "done" for r in rows)
    need = bool(sizes) and (
        plan["output"] == "word"
        or (
            plan["output"] == "auto"
            and (
                max(sizes) >= plan.get("single", ONE_LIMIT)
                or sum(sizes) >= plan.get("total", ROUND_LIMIT)
            )
        )
    )
    return plan | dict(
        status="preparing" if need else "inline",
        chars=sum(sizes),
        replies=len(sizes),
        questions=followups(rows) if need else [],
        partial=partial,
    )


def safe_text(raw):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", raw)


def output_path(store, room, batch):
    return store.private / FOLDER / f"{int(room)}-{UUID(batch).hex}.docx"


def save_doc(path, rows):
    payload = render(rows)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(payload)
    os.replace(temp.name, path)
    return len(payload)


def latest(rows, info):
    if info.get("revision", 1) == 1:
        return rows
    members = {r["member"]: r for r in rows if r["step"] == 1}
    return [rows[0], *members.values()]


def version_path(store, room, batch, info):
    path = output_path(store, room, batch)
    revision = info.get("revision", 1)
    return path if revision == 1 else path.with_stem(f"{path.stem}-v{revision}")


async def finish(job):
    user = job.rows[0]
    store = job.store
    rows = job.rows
    if job.report.get("revision", 1) > 1:
        saved = await store.all(
            "SELECT * FROM messages WHERE room=%s AND batch=%s ORDER BY id", (job.room, job.batch)
        )
        rows = latest(saved, job.report)
        rows[0] = user
    info = decision(job.report, rows)

    async def publish():
        user["report"] = info.copy()
        await store.execute(
            "UPDATE swarm_reports SET info=%s WHERE room=%s AND batch=%s",
            (encode(info), job.room, job.batch),
        )
        job.send(job.room, {"type": "message", "data": user.copy()})

    if info["status"] == "preparing":
        await publish()
        try:
            info["size"] = await asyncio.to_thread(
                save_doc, version_path(store, job.room, job.batch, info), rows
            )
            info["status"] = "ready"
        except Exception:
            info["status"] = "error"
            await publish()
            raise
    await publish()


async def materialize(store, room, batch):
    result = await store.all(
        "SELECT info FROM swarm_reports WHERE room=%s AND batch=%s", (room, batch)
    )
    rows = await store.all(
        "SELECT * FROM messages WHERE room=%s AND batch=%s ORDER BY id", (room, batch)
    )
    if not rows or rows[0]["step"] or any(r["status"] in ("running", "queued") for r in rows):
        raise ValueError("本轮不存在或仍在回复")
    plan = json.loads(result[0]["info"]) if result else {}
    rows = latest(rows, plan)
    path = version_path(store, room, batch, plan)
    if not result or json.loads(result[0]["info"])["status"] != "ready" or not path.is_file():
        files = await store.all(
            "SELECT info FROM swarm_uploads WHERE room=%s AND msg=%s ORDER BY created",
            (room, rows[0]["id"]),
        )
        rows[0]["attachments"] = [json.loads(r["info"]) for r in files]
        monitored = {r["id"]: r for r in rows if r["step"] in (5, 6, 7)}
        if monitored:
            marks = ",".join(["%s"] * len(monitored))
            for trace in await store.all(
                f"SELECT msg,steps FROM swarm_traces WHERE msg IN ({marks})", tuple(monitored)
            ):
                monitored[trace["msg"]]["steps"] = json.loads(trace["steps"])
        size = await asyncio.to_thread(save_doc, path, rows)
        if result:
            previous = json.loads(result[0]["info"])
            info = decision(previous, rows) | dict(
                status="ready", size=size, questions=followups(rows)
            )
            await store.execute(
                "UPDATE swarm_reports SET info=%s WHERE room=%s AND batch=%s AND info=%s",
                (encode(info), room, batch, result[0]["info"]),
            )
    return path


async def recover(store):
    """Finish interrupted local conversions from the saved text, without resending a turn."""
    pending = await store.all(
        "SELECT room,batch,info FROM swarm_reports WHERE info LIKE %s OR info LIKE %s",
        ('%"status":"planning"%', '%"status":"preparing"%'),
    )
    for item in pending:
        room, batch = item["room"], item["batch"]
        plan = json.loads(item["info"])
        if plan.get("status") not in ("planning", "preparing"):
            continue
        rows = await store.all(
            "SELECT * FROM messages WHERE room=%s AND batch=%s ORDER BY id", (room, batch)
        )
        info = decision(plan, latest(rows, plan))
        if info["status"] == "preparing":
            try:
                await materialize(store, room, batch)
                continue
            except Exception:
                info["status"] = "error"
        await store.execute(
            "UPDATE swarm_reports SET info=%s WHERE room=%s AND batch=%s",
            (encode(info), room, batch),
        )


def render(rows):
    from docx import Document
    from docx.enum.style import WD_STYLE_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor
    from markdown_it import MarkdownIt

    doc = Document()
    doc.core_properties.author = "GPTBot"
    doc.core_properties.comments = ""
    doc.core_properties.title = "群聊讨论记录"
    section = doc.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = (
        Inches(1)
    )
    for name, size in {
        "Normal": 12,
        "Title": 18,
        "Heading 1": 15,
        "Heading 2": 14,
        "Heading 3": 13,
        "List Bullet": 12,
        "List Number": 12,
        "Footer": 10,
        "Quote": 12,
        "片段": 10,
    }.items():
        style = (
            doc.styles[name]
            if name in doc.styles
            else doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        )
        if name == "片段":
            style.base_style = doc.styles["Normal"]
        style.font.name = "Times New Roman"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
        fonts = style.element.get_or_add_rPr().rFonts
        for a in list(fonts.attrib):
            if "theme" in a.lower():
                del fonts.attrib[a]
        fonts.set(qn("w:eastAsia"), "Songti SC")
        fmt = style.paragraph_format
        fmt.space_before = Pt(12 if name.startswith("Heading") else 0)
        fmt.space_after = Pt(6)
        fmt.line_spacing = 1.1
        if name == "Title" or name.startswith("Heading"):
            fmt.keep_with_next = True
            style.font.bold = True
        for border in style.element.xpath("./w:pPr/w:pBdr"):
            border.getparent().remove(border)
    footer = section.footer.paragraphs[0]
    footer.alignment = 1
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])

    def inline(p, token):
        bold = italic = strike = False
        link = ""
        for span in token.children or ():
            t = span.type
            if t in ("strong_open", "strong_close"):
                bold = t == "strong_open"
            elif t in ("em_open", "em_close"):
                italic = t == "em_open"
            elif t in ("s_open", "s_close"):
                strike = t == "s_open"
            elif t == "link_open":
                link = span.attrGet("href") or ""
            elif t == "link_close":
                if link and link not in p.text:
                    p.add_run(" (" + link + ")")
            elif t in ("softbreak", "hardbreak"):
                p.add_run("\n")
            elif t == "image":
                p.add_run((span.content or "图片") + " (" + (span.attrGet("src") or "") + ")")
            elif span.content:
                run = p.add_run(span.content)
                if bold:
                    run.bold = True
                if italic:
                    run.italic = True
                if strike:
                    run.font.strike = True
                if t == "code_inline":
                    run.font.size = Pt(11)

    def table(block):
        lines = []
        for token in block:
            if token.type == "tr_open":
                lines.append([])
            if token.type == "inline" and lines:
                lines[-1].append(token)
        if not lines:
            return
        n = max(len(row) for row in lines)
        if not n:
            return
        if n > 7 or n * len(lines) > 1500:
            # Wide tables are transposed to labelled paragraphs on a portrait page.
            for cells in lines[1:] or lines:
                for i, item in enumerate(cells):
                    p = doc.add_paragraph()
                    p.add_run(lines[0][i].content + "  ").bold = True
                    inline(p, item)
            return
        grid = doc.add_table(rows=0, cols=n)
        grid.autofit = False
        weights = [
            min(35, max(8, max((len(x[i].content) for x in lines if i < len(x)), default=0)))
            for i in range(n)
        ]
        for i, col in enumerate(grid.columns):
            col.width = Inches(6.5 * weights[i] / sum(weights))
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "bottom", "left", "right", "insideH", "insideV"):
            border = OxmlElement("w:" + edge)
            for k, v in (("val", "single"), ("sz", "5"), ("color", "D9D9D9")):
                border.set(qn("w:" + k), v)
            borders.append(border)
        grid._tbl.tblPr.append(borders)
        for i, line in enumerate(lines):
            row = grid.add_row()
            if i == 0:
                row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            for j, cell in enumerate(row.cells):
                cell.width = grid.columns[j].width
                p = cell.paragraphs[0]
                p.paragraph_format.space_before = Pt(4)
                p.paragraph_format.space_after = Pt(4)
                if j < len(line):
                    inline(p, line[j])
                    if i and re.fullmatch(r"[\d.,% +\-￥$]+", line[j].content):
                        p.alignment = 2
                for run in p.runs:
                    run.font.size = Pt(11)
                    if not i:
                        run.bold = True
                if not i:
                    p.paragraph_format.keep_with_next = True
                    fill = OxmlElement("w:shd")
                    fill.set(qn("w:fill"), "E9EFF3")
                    cell._tc.get_or_add_tcPr().append(fill)

    def body(raw):
        tokens = md.parse(safe_text(raw))
        current = None
        lists = []
        quote = False
        block = None
        for token in tokens:
            t = token.type
            if t == "table_open":
                block = []
            elif t == "table_close":
                table(block)
                block = None
            elif block is not None:
                block.append(token)
            elif t == "blockquote_open":
                quote = True
            elif t == "blockquote_close":
                quote = False
            elif t == "heading_open":
                current = doc.add_heading("", min(int(token.tag[1]) + 1, 3))
            elif t == "bullet_list_open":
                lists.append("List Bullet")
            elif t == "ordered_list_open":
                lists.append("List Number")
            elif t in ("bullet_list_close", "ordered_list_close") and lists:
                lists.pop()
            elif t == "paragraph_open":
                current = doc.add_paragraph(
                    style=lists[-1] if lists else "Quote" if quote else "Normal"
                )
                if len(lists) > 1:
                    current.paragraph_format.left_indent = Inches(0.25 * len(lists))
            elif t == "inline":
                if current is None:
                    current = doc.add_paragraph()
                inline(current, token)
                current = None
            elif t in ("fence", "code_block"):
                doc.add_paragraph(token.content.rstrip("\n"), "片段")
            elif t == "hr":
                continue
            elif token.content:
                doc.add_paragraph(token.content)

    user = rows[0]
    date = datetime.fromtimestamp(user["created"] / 1000).strftime("%Y 年 %m 月 %d 日 %H:%M")
    doc.add_heading("群聊讨论记录", 0)
    doc.add_paragraph(safe_text(f"{date}，{user['role']}，{user['detail']}"))
    doc.add_heading("本轮问题", 1)
    doc.add_paragraph(safe_text(user["content"]))
    if user.get("attachments"):
        doc.add_paragraph(
            "随附文件  " + safe_text("、".join(f["path"] for f in user["attachments"]))
        )
    answers = [m for m in rows[1:] if m["step"]]
    if any(m["step"] == 4 for m in answers):
        # Keep the direction and actionable feedback, followed by the checked result.
        answers.sort(key=lambda m: int(m["step"] in (5, 6) and delivered(m)))
    else:
        answers.sort(key=lambda x: 0 if x["name"] == "总指挥" else x["step"])
    for m in answers:
        if m["step"] == 7:
            check = next(iter(m.get("steps", [])), {})
            if check.get("decision") != "pass":
                label = "纠偏" if check.get("decision") == "correct" else "暂停"
                if check.get("policy") == "notify":
                    label = "提醒"
                elif check.get("policy") == "confirm":
                    label = "待裁决"
                recipient = " → " + check["executor"] if check.get("executor") else ""
                doc.add_paragraph(
                    safe_text(f"{m['name']}{recipient} · {label}　" + (m["content"] or m["detail"]))
                )
            continue
        if m["step"] in (5, 6) and not delivered(m):
            doc.add_paragraph(safe_text(m["name"] + " · 执行中止　" + m["detail"]))
            for action in m.get("steps", []):
                if action.get("change") and action["status"] == "done":
                    doc.add_paragraph(safe_text("中止前已执行　" + action["detail"]))
            continue
        label = m["name"] + "，" + m["role"]
        if m["step"] == 2:
            label += "（复议）"
        elif m["step"] == 4:
            label += "（目标与验收标准）"
        elif m["step"] in (5, 6):
            label += "（执行结果）"
        doc.add_heading(safe_text(label), 1)
        if m["status"] != "done":
            doc.add_paragraph("未完成。" + safe_text(m["detail"]))
        if m["content"]:
            body(m["content"])
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
