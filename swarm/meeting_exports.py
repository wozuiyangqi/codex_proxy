"""Render a saved meeting result on demand, with no additional model calls."""

import io
import re

from . import office
from .meetings import timestamp

MIME = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
SECTIONS = (
    ("points", "讨论要点"),
    ("decisions", "会议决议"),
    ("actions", "行动清单"),
    ("questions", "待确认"),
)
LABELS = {"minutes": "会议纪要", "actions": "行动清单", "question": "会议问答"}


def clean(text):
    return office.clean(text).strip()


def scope(note):
    return "、".join(clean(s["name"]) for s in note["speakers"])


def cite(note, ids):
    lookup = {s["id"]: timestamp(s["start"]) for s in note["evidence"]}
    return "  ".join(dict.fromkeys(lookup[i] for i in ids))


def items(writer):
    result = writer["result"]
    yield "摘要", {"text": result["summary"], "sources": result["sources"]}
    for field, label in SECTIONS:
        for item in result[field]:
            yield label, item


def detail(item):
    return " · ".join(filter(None, (clean(item.get("owner", "")), clean(item.get("due", "")))))


def document(note, writers):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin = section.right_margin = Cm(2.3)
    section.top_margin = section.bottom_margin = Cm(2.1)
    for style, size, color in (
        ("Normal", 11, "243245"),
        ("Title", 24, "172538"),
        ("Heading 1", 17, "AA345E"),
        ("Heading 2", 13, "35445C"),
    ):
        s = doc.styles[style]
        s.font.name = "Arial"
        s.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "PingFang SC")
        s.font.size = Pt(size)
        s.font.color.rgb = RGBColor.from_string(color)
        s.paragraph_format.space_after = Pt(7)
        s.paragraph_format.line_spacing = 1.35
    doc.core_properties.title = clean(note["title"])
    section.footer.paragraphs[0].text = "GPTBot    /    " + LABELS[note["mode"]]
    doc.add_heading(clean(note["title"]), 0)
    doc.add_paragraph(f"{LABELS[note['mode']]}　·　发言范围　{scope(note)}")
    if note["question"]:
        doc.add_paragraph(clean(note["question"]))
    for writer in writers:
        doc.add_heading(clean(writer["name"] + "　" + writer["role"]), 1)
        last = ""
        for label, item in items(writer):
            if last != label and label != "摘要":
                doc.add_heading(label, 2)
            last = label
            p = doc.add_paragraph()
            if mark := detail(item):
                p.add_run(mark + "　").bold = True
            p.add_run(clean(item["text"]))
            if refs := cite(note, item["sources"]):
                r = p.add_run("   [" + refs + "]")
                r.font.size = Pt(9)
                r.font.color.rgb = RGBColor.from_string("80566C")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def workbook(note, writers):
    rows, tasks = [], []
    for writer in writers:
        for label, item in items(writer):
            ref = cite(note, item["sources"])
            if label == "行动清单":
                tasks.append(
                    [
                        item["text"],
                        item["owner"] or "待确认",
                        item["due"] or "待确认",
                        writer["name"],
                        ref,
                    ]
                )
            else:
                rows.append([label, item["text"], writer["name"], ref])
    # Text columns only, even for formula-like strings from a transcript.
    return office.workbook(
        [
            {
                "name": "行动清单",
                "headers": ["事项", "负责人", "期限", "整理成员", "录音时间"],
                "rows": tasks,
            },
            {"name": "纪要", "headers": ["类型", "内容", "整理成员", "录音时间"], "rows": rows},
            {
                "name": "发言范围",
                "headers": ["讲话人", "角色"],
                "rows": [[s["name"], s["role"]] for s in note["speakers"]],
            },
        ]
    )


def split_text(text, limit=78):
    text = " ".join(clean(text).split())
    while len(text) > limit:
        stops = [m.end() for m in re.finditer(r"[。！？、，,.!? ]", text[:limit])]
        cut = stops[-1] if stops and stops[-1] > limit // 2 else limit
        yield text[:cut]
        text = text[cut:].lstrip()
    if text:
        yield text


def short(text, n):
    return text if len(text) <= n else text[: n - 1] + "…"


def slides(note, writers):
    slides = [
        {
            "title": short(note["title"], 40),
            "subtitle": short(LABELS[note["mode"]] + "　·　" + scope(note), 82),
        }
    ]
    for writer in writers:
        points = []
        for label, item in items(writer):
            body = "　".join(filter(None, (detail(item), item["text"])))
            ref = cite(note, item["sources"])
            if ref:
                body += "  [" + ref + "]"
            points.extend(split_text(label + "　" + body))
        for i in range(0, len(points), 3):
            slides.append(
                {
                    "title": short(writer["name"] + "　" + writer["role"], 33),
                    "subtitle": short(note["question"] or "所选发言　" + scope(note), 72),
                    "points": points[i : i + 3],
                }
            )
    if len(slides) > 40:
        raise ValueError("内容超过 40 页，请切到单个成员分别导出 PPT，或选择 Word")
    return office.presentation(slides, theme="berry")


def render(note, writers, kind):
    return {"docx": document, "xlsx": workbook, "pptx": slides}[kind](note, writers)
