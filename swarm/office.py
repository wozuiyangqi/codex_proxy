"""Render typed chat results into the app's own, fixed Office templates.

Only template XML from the signed app is loaded here. A model supplies data, never
paths, executable code, external relationships, layout XML or arbitrary formulas.
"""

import io
import math
import operator
import re
import unicodedata
import zipfile
from datetime import date
from decimal import Decimal, DecimalException
from pathlib import Path

from lxml import etree as xml
from PIL import Image

TEMPLATES = Path(__file__).parent / "templates"
NS = {
    "x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
}
MIME = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
CONTENT = "application/vnd.openxmlformats-officedocument."
TYPES = "[Content_Types].xml"


def name(tag):
    prefix, key = tag.split(":")
    return "{" + NS[prefix] + "}" + key


def tag(parent, key, **attrs):
    return xml.SubElement(
        parent, name(key), {(name(k) if ":" in k else k): str(v) for k, v in attrs.items()}
    )


def root(key):
    prefix = key.split(":")[0]
    return xml.Element(name(key), nsmap={None if prefix == "rel" else prefix: NS[prefix]})


def dump(tree):
    return xml.tostring(tree, encoding="UTF-8", xml_declaration=True, standalone=True)


def template(filename):
    with zipfile.ZipFile(TEMPLATES / filename) as f:
        return {n: f.read(n) for n in f.namelist()}


def package(parts):
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for path, raw in parts.items():
            z.writestr(path, raw)
    return result.getvalue()


def relationship(rels, kind, target, idx):
    key = "gb" + str(idx)
    tag(rels, "rel:Relationship", Type=NS["r"] + "/" + kind, Target=target, Id=key)
    return key


def override(types, path, mime):
    existing = types.find(f"ct:Override[@PartName='/{path}']", NS)
    if existing is None:
        tag(types, "ct:Override", PartName="/" + path, ContentType=mime)


def clean(text):
    return re.sub(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]",
        "",
        "" if text is None else str(text),
    )


def units(text):
    return sum(2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1 for ch in text)


def sheet_name(title, used):
    value = re.sub(r"[:\\/?*\[\]]", " ", clean(title)).strip(" '")[:31].rstrip("'") or "数据"
    title = value
    index = 1
    while title.casefold() in used or title.casefold() == "history":
        index += 1
        end = " " + str(index)
        title = value[: 31 - len(end)] + end
    used.add(title.casefold())
    return title


def formula(value, known):
    """Only backward numeric references. Deliberately no eval, DDE, links or macros."""
    expr = value[1:].upper().replace(" ", "")
    if pair := re.fullmatch(r"([A-Z][1-9]\d{0,4})([+\-*/])([A-Z][1-9]\d{0,4})", expr):
        a, op, b = pair.groups()
        if a in known and b in known and (op != "/" or known[b]):
            result = {
                "+": operator.add,
                "-": operator.sub,
                "*": operator.mul,
                "/": operator.truediv,
            }[op](known[a], known[b])
            if op == "/":
                expr = f'IF({b}=0,"n.a.",{expr})'
            return expr, result
    if aggregate := re.fullmatch(
        r"(SUM|AVERAGE|MIN|MAX|COUNT)\(([A-Z])(\d{1,5}):\2(\d{1,5})\)", expr
    ):
        op, col, a, b = aggregate.groups()
        if 2 <= int(a) <= int(b) <= 10001:
            values = [known.get(col + str(i)) for i in range(int(a), int(b) + 1)]
            if None not in values:
                functions = {
                    "SUM": sum,
                    "AVERAGE": lambda a: sum(a) / len(a),
                    "MIN": min,
                    "MAX": max,
                    "COUNT": lambda a: Decimal(len(a)),
                }
                return expr, functions[op](values)
    return None


def number(raw, kind, known):
    if kind == "date":
        day = date.fromisoformat(raw)
        if day < date(1900, 3, 1):
            return None
        return None, Decimal((day - date(1899, 12, 30)).days), "date"
    if kind not in ("number", "percent", "currency"):
        return None
    if raw.startswith("="):
        if parsed := formula(raw, known):
            expr, value = parsed
        else:
            return None
    else:
        expr = None
        cleaned = raw.removesuffix("%") if kind == "percent" else raw
        if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", cleaned):
            return None
        value = Decimal(cleaned.replace(",", ""))
        if len(value.as_tuple().digits) > 15:
            return None
        if kind == "percent" and raw.endswith("%"):
            value /= 100
    if not value.is_finite() or abs(value.adjusted()) > 300:
        return None
    style = (
        "percent"
        if kind == "percent"
        else "decimal"
        if kind == "currency" or value % 1
        else "integer"
    )
    return expr, value, style


def sheet_data(sheet, styles):
    headers = sheet["headers"]
    rows = sheet["rows"]
    if not 1 <= len(headers) <= 26 or len(rows) > 10000 or any(len(r) > len(headers) for r in rows):
        raise ValueError("请使用 1–26 列，单个工作表最多一万行，数据列不应超过表头")
    kinds = sheet.get("types", [])
    content = [[clean(value) for value in row] for row in [headers, *rows]]
    if any(len(val) > 32767 for row in content for val in row):
        raise ValueError("单元格内容超过 Excel 限制")
    last = chr(64 + len(headers))
    region = f"A1:{last}{len(content)}"
    doc = root("x:worksheet")
    tag(doc, "x:dimension", ref=region)
    view = tag(tag(doc, "x:sheetViews"), "x:sheetView", workbookViewId=0)
    tag(view, "x:pane", ySplit=1, topLeftCell="A2", activePane="bottomLeft", state="frozen")
    tag(doc, "x:sheetFormatPr", defaultRowHeight=20)
    cols = tag(doc, "x:cols")
    widths = []
    for index in range(len(headers)):
        width = min(
            60,
            max(
                15,
                units(content[0][index]) + 6,
                max((units(r[index]) + 4 for r in content if len(r) > index), default=0),
            ),
        )
        widths.append(width)
        tag(cols, "x:col", min=index + 1, max=index + 1, width=width, customWidth=1)
    table = tag(doc, "x:sheetData")
    known = {}
    for index, values in enumerate(content, 1):
        spans = [
            sum(max(1, math.ceil(units(t) / (width - 2))) for t in val.split("\n"))
            for val, width in zip(values, widths, strict=False)
        ]
        row = tag(
            table,
            "x:row",
            r=index,
            ht=min(409, max(spans or [1]) * 16 + (12 if index == 1 else 7)),
            customHeight=1,
        )
        total = index > 1 and values and values[0] in ("合计", "总计", "Total", "小计")
        for column, val in enumerate(values):
            pos = chr(65 + column) + str(index)
            kind = kinds[column] if column < len(kinds) else "text"
            cell = tag(row, "x:c", r=pos)
            numeric = None
            if index > 1 and val:
                try:
                    numeric = number(val.strip(), kind, known)
                except ValueError, DecimalException:
                    pass
            if numeric:
                expr, n, style = numeric
                known[pos] = n
                cell.set("s", styles["sum" if total and kind == "currency" else style])
                cell.set("t", "n")
                if expr:
                    tag(cell, "x:f").text = expr
                tag(cell, "x:v").text = str(n)
            else:
                cell.set("s", styles["header" if index == 1 else "total" if total else "text"])
                cell.set("t", "inlineStr")
                node = tag(tag(cell, "x:is"), "x:t")
                node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                node.text = val
    if rows:
        tag(doc, "x:autoFilter", ref=region)
    return dump(doc)


def workbook(sheets):
    if not 1 <= len(sheets) <= 12:
        raise ValueError("请提供 1–12 个工作表")
    data = template("workbook.xlsx")
    sample = xml.fromstring(data["xl/worksheets/sheet1.xml"])
    styles = dict(
        zip(
            ("header", "text", "integer", "decimal", "percent", "date", "sum", "total"),
            [c.get("s") for c in sample.findall(".//x:c", NS)],
            strict=True,
        )
    )
    book = xml.fromstring(data["xl/workbook.xml"])
    listing = book.find("x:sheets", NS)
    listing.clear()
    rels = xml.fromstring(data["xl/_rels/workbook.xml.rels"])
    for entry in list(rels):
        if entry.get("Type").endswith("/worksheet"):
            rels.remove(entry)
    types = xml.fromstring(data[TYPES])
    used = set()
    for i, sheet in enumerate(sheets, 1):
        dest = f"xl/worksheets/sheet{i}.xml"
        rid = relationship(rels, "worksheet", "/" + dest, i)
        tag(listing, "x:sheet", name=sheet_name(sheet["name"], used), sheetId=i, **{"r:id": rid})
        data[dest] = sheet_data(sheet, styles)
        override(types, dest, CONTENT + "spreadsheetml.worksheet+xml")
    tag(book, "x:calcPr", calcId=191029, calcMode="auto", fullCalcOnLoad=1)
    data["xl/workbook.xml"] = dump(book)
    data["xl/_rels/workbook.xml.rels"] = dump(rels)
    data[TYPES] = dump(types)
    return package(data)


# The fixed master provides the Office theme, blank layout and notes master.
# Sizes below are expressed in the 1280 x 720 design space. Text sizes are points.
PALETTES = {
    "ocean": ("142C49", "116F81", "E7F3F5", "F5F9FB"),
    "berry": ("421D3B", "AB255D", "F9E3ED", "FFF6FA"),
    "forest": ("133D3A", "117057", "D8F0E8", "F5FBF8"),
}
FONT = "Helvetica Neue"


def emu(n):
    return round(n * 9525)


def color(node, rgb):
    tag(tag(node, "a:solidFill"), "a:srgbClr", val=rgb)


def geometry(node, box):
    x, y, w, h = box
    tag(node, "a:off", x=emu(x), y=emu(y))
    tag(node, "a:ext", cx=emu(w), cy=emu(h))


def typeface(node):
    tag(node, "a:latin", typeface=FONT)
    tag(node, "a:ea", typeface="PingFang SC")


def paragraph(node, text, pt, rgb, bold=False, align="l", bullet=False):
    p = tag(node, "a:p")
    props = tag(p, "a:pPr", algn=align)
    if bullet:
        props.set("marL", "342900")
        props.set("indent", "-228600")
        tag(props, "a:buChar", char="•")
    else:
        tag(props, "a:buNone")
    run = tag(p, "a:r")
    attr = tag(run, "a:rPr", lang="zh-CN", sz=round(100 * pt), b=int(bold))
    color(attr, rgb)
    typeface(attr)
    tag(run, "a:t").text = clean(text)


def box(tree, title, value, bounds, pt, rgb, bold=False, *, align="l", lines=1):
    if not value:
        return
    shape = tag(tree, "p:sp")
    props = tag(shape, "p:nvSpPr")
    tag(props, "p:cNvPr", id=len(tree) + 1, name=title)
    tag(props, "p:cNvSpPr", txBox=1)
    tag(props, "p:nvPr")
    style = tag(shape, "p:spPr")
    geometry(tag(style, "a:xfrm"), bounds)
    tag(tag(style, "a:prstGeom", prst="rect"), "a:avLst")
    tag(style, "a:noFill")
    body = tag(shape, "p:txBody")
    props = tag(body, "a:bodyPr", lIns=0, tIns=0, rIns=0, bIns=0, anchor="ctr", wrap="square")
    tag(props, "a:normAutofit")
    text = " ".join(clean(value).split())
    estimate = int(bounds[2] * lines * 1.41 / max(1, units(text)))
    size = min(pt, max(12, estimate))
    if estimate < 11:
        raise ValueError("演示文字过长，请精简或增加页数")
    # Prefer a clause boundary to leaving a decimal, unit or final character on its own line.
    clauses = [text]
    if lines > 1 and units(text) * size > bounds[2] * 1.33:
        breaks = [m.end() for m in re.finditer(r"[，,。；、：]\s*", text)]
        if breaks:
            cut = min(breaks, key=lambda p: abs(units(text[:p]) - units(text[p:])))
            if (
                cut
                and cut < len(text)
                and max(units(text[:cut]), units(text[cut:])) * size <= bounds[2] * 1.39
            ):
                clauses = [text[:cut].rstrip("，,"), text[cut:]]
    for clause in clauses:
        paragraph(body, clause, size, rgb, bold, align)


def exhibit(tree, kind, title, bounds):
    frame = tag(tree, "p:graphicFrame")
    attrs = tag(frame, "p:nvGraphicFramePr")
    tag(attrs, "p:cNvPr", id=len(tree) + 1, name=title)
    tag(attrs, "p:cNvGraphicFramePr")
    tag(attrs, "p:nvPr")
    geometry(tag(frame, "p:xfrm"), bounds)
    return tag(
        tag(frame, "a:graphic"),
        "a:graphicData",
        uri=NS["c"] if kind == "chart" else NS["a"].removesuffix("main") + "table",
    )


def table(tree, rows, box_, palette):
    ink, accent, light, shade = palette
    cols = max(map(len, rows))
    if not 1 <= cols <= 8 or len(rows) > 10:
        raise ValueError("一页表格最多支持 10 行、8 列，请拆页")
    if any(len(row) != cols for row in rows):
        raise ValueError("表格的每一行须与表头列数一致")
    width, height = box_[2:]
    table = tag(exhibit(tree, "table", "数据表", box_), "a:tbl")
    tag(table, "a:tblPr", firstRow=1)
    grid = tag(table, "a:tblGrid")
    sizes = [
        max(6, min(32, max((units(clean(row[i])) for row in rows if i < len(row)), default=0)))
        for i in range(cols)
    ]
    widths = [width * (0.4 / cols + 0.6 * w / sum(sizes)) for w in sizes]
    for value in widths:
        tag(grid, "a:gridCol", w=emu(value))
    pt = min(17, max(12, int(min(height / len(rows) * 0.34, width / sum(sizes) * 1.5))))
    for n, row in enumerate(rows):
        tr = tag(table, "a:tr", h=emu(height / len(rows)))
        for j in range(cols):
            content = clean(row[j]) if j < len(row) else ""
            item = tag(tr, "a:tc")
            body = tag(item, "a:txBody")
            tag(tag(body, "a:bodyPr"), "a:normAutofit")
            numeric = re.fullmatch(r"[-+¥$€\s\d,.%]+", content)
            paragraph(
                body, content, pt, "FFFFFF" if not n else ink, not n, "r" if numeric and n else "l"
            )
            prop = tag(item, "a:tcPr", anchor="ctr", marL=emu(15), marR=emu(15))
            color(prop, ink if not n else shade if n % 2 else light)


def picture(tree, rels, data, idx, raw, bounds, types):
    with Image.open(io.BytesIO(raw)) as img:
        if img.format != "JPEG":
            raise ValueError("只能使用已安全处理的 JPEG 附件")
        x, y, w, h = bounds
        scale = min(w / img.width, h / img.height)
        w2, h2 = img.width * scale, img.height * scale
    path = f"ppt/media/attached{idx}.jpg"
    data[path] = raw
    override(types, path, "image/jpeg")
    pic = tag(tree, "p:pic")
    prop = tag(pic, "p:nvPicPr")
    tag(prop, "p:cNvPr", id=len(tree) + 1, name="附件图片")
    tag(tag(prop, "p:cNvPicPr"), "a:picLocks", noChangeAspect=1)
    tag(prop, "p:nvPr")
    fill = tag(pic, "p:blipFill")
    tag(fill, "a:blip", **{"r:embed": relationship(rels, "image", "/" + path, "picture")})
    tag(tag(fill, "a:stretch"), "a:fillRect")
    style = tag(pic, "p:spPr")
    geometry(tag(style, "a:xfrm"), (x + (w - w2) / 2, y + (h - h2) / 2, w2, h2))
    tag(tag(style, "a:prstGeom", prst="rect"), "a:avLst")


def series_data(parent, values, column, numeric):
    kind = "num" if numeric else "str"
    ref = tag(parent, "c:" + kind + "Ref")
    tag(ref, "c:f").text = "'Data'!$" + column + "$2:$" + column + "$" + str(len(values) + 1)
    cache = tag(ref, "c:" + kind + "Cache")
    if numeric:
        tag(cache, "c:formatCode").text = "General"
    tag(cache, "c:ptCount", val=len(values))
    for i, val in enumerate(values):
        tag(tag(cache, "c:pt", idx=i), "c:v").text = clean(val)


def chart_font(parent, pt, bold=False):
    props = tag(parent, "c:txPr")
    tag(props, "a:bodyPr")
    tag(props, "a:lstStyle")
    attr = tag(tag(tag(props, "a:p"), "a:pPr"), "a:defRPr", sz=pt * 100, b=int(bold))
    color(attr, "263A55")
    typeface(attr)


def chart(tree, rels, data, idx, series, bounds, types, palette):
    labels, values = series["labels"], series["values"]
    title = series["name"] or "数值"
    if not 1 <= len(values) == len(labels) <= 12 or not all(math.isfinite(x) for x in values):
        raise ValueError("图表需提供 1–12 对标签和数值")
    chart_path = f"ppt/charts/chart{idx}.xml"
    sheet_path = f"ppt/embeddings/chart{idx}.xlsx"
    data[sheet_path] = workbook(
        [
            dict(
                name="Data",
                headers=["项目", title],
                types=["text", "number"],
                rows=[[k, str(v)] for k, v in zip(labels, values, strict=True)],
            )
        ]
    )
    override(types, sheet_path, MIME["xlsx"])
    override(types, chart_path, CONTENT + "drawingml.chart+xml")
    tag(
        exhibit(tree, "chart", title, bounds),
        "c:chart",
        **{"r:id": relationship(rels, "chart", "/" + chart_path, "chart")},
    )
    space = root("c:chartSpace")
    body = tag(space, "c:chart")
    tag(body, "c:autoTitleDeleted", val=1)
    plot = tag(body, "c:plotArea")
    tag(plot, "c:layout")
    bars = tag(plot, "c:barChart")
    tag(bars, "c:barDir", val="col")
    tag(bars, "c:grouping", val="clustered")
    ser = tag(bars, "c:ser")
    tag(ser, "c:idx", val=0)
    tag(ser, "c:order", val=0)
    tag(tag(ser, "c:tx"), "c:v").text = clean(title)
    color(tag(ser, "c:spPr"), palette[1])
    series_data(tag(ser, "c:cat"), labels, "A", False)
    series_data(tag(ser, "c:val"), values, "B", True)
    labels_node = tag(bars, "c:dLbls")
    chart_font(labels_node, 14, True)
    tag(labels_node, "c:dLblPos", val="outEnd")
    tag(labels_node, "c:showVal", val=1)
    tag(bars, "c:gapWidth", val=95)
    for n in (1, 2):
        tag(bars, "c:axId", val=n)
    for n, k, loc in ((1, "catAx", "b"), (2, "valAx", "l")):
        axis = tag(plot, "c:" + k)
        tag(axis, "c:axId", val=n)
        tag(tag(axis, "c:scaling"), "c:orientation", val="minMax")
        tag(axis, "c:delete", val=0)
        tag(axis, "c:axPos", val=loc)
        tag(axis, "c:tickLblPos", val="nextTo" if n == 1 else "none")
        chart_font(axis, 13 if len(labels) <= 5 else 11)
        tag(axis, "c:crossAx", val=3 - n)
        tag(axis, "c:crosses", val="autoZero")
    tag(body, "c:plotVisOnly", val=1)
    chart_font(space, 14)
    chart_rels = root("rel:Relationships")
    key = relationship(chart_rels, "package", "/" + sheet_path, 1)
    tag(tag(space, "c:externalData", **{"r:id": key}), "c:autoUpdate", val=0)
    data[chart_path] = dump(space)
    data[f"ppt/charts/_rels/chart{idx}.xml.rels"] = dump(chart_rels)


def compose(tree, slide, idx, cover, palette, images, data, rels, types):
    ink, accent, light, _ = palette
    title = clean(slide["title"]).strip().rstrip("。.")
    subtitle = clean(slide.get("subtitle", "")).strip().rstrip("。.")
    subtitle = re.sub(r"\s*[｜|]\s*", "，", subtitle)
    if not title:
        raise ValueError("幻灯片缺少标题")
    points = [v for p in slide.get("points", []) if (v := clean(p).strip())]
    rows = slide.get("table")
    series = slide.get("chart")
    has_chart = bool(series and series.get("labels"))
    image = slide.get("image", 0)
    raw = images[image - 1] if 1 <= image <= len(images) else None
    if cover:
        width = 630 if raw else 1100
        box(tree, "Title", title, (74, 175, width, 192), 47, "FFFFFF", True, lines=2)
        box(tree, "Subtitle", subtitle, (78, 383, width, 115), 21, light, lines=2)
        if raw:
            picture(tree, rels, data, idx, raw, (750, 80, 460, 560), types)
        return
    box(tree, "Title", title, (70, 54, 1140, 76), 32, ink, True)
    box(tree, "Subtitle", subtitle, (72, 135, 1136, 72), 18, "506076", lines=2)
    top = 227 if subtitle else 160
    bottom = 624
    if rows or has_chart or raw:
        width = (662 if rows else 614) if points else 1136
        bounds = (72, top, width, bottom - top)
        if rows:
            height = min(bottom - top, 88 * len(rows))
            table(tree, rows, (72, top + (bottom - top - height) / 2, width, height), palette)
        elif has_chart:
            chart(tree, rels, data, idx, series, bounds, types, palette)
        else:
            picture(tree, rels, data, idx, raw, bounds, types)
        left = width + 128
        available = 1210 - left
    else:
        left = 72
        available = 1136
    if points:
        n = len(points)
        block = (bottom - top) / n
        for j, point in enumerate(points):
            y = top + block * j
            if left == 72 and n > 1:
                box(
                    tree,
                    f"Sequence {j + 1}",
                    f"{j + 1:02}",
                    (left, y, 64, block - 4),
                    18,
                    accent,
                    True,
                )
                box(
                    tree,
                    f"Point {j + 1}",
                    point,
                    (left + 85, y, available - 85, block - 4),
                    21,
                    ink,
                    lines=2 if n >= 4 else 3,
                )
            else:
                box(
                    tree,
                    f"Point {j + 1}",
                    point,
                    (left, y, available, block - 4),
                    19 if left > 72 else 27,
                    ink,
                    lines=max(1, int(block // 34)),
                )
    box(tree, "Page number", str(idx), (1144, 650, 65, 32), 12, "53627A", align="r")


def presentation(slides, theme="ocean", images=()):
    if not 1 <= len(slides) <= 40:
        raise ValueError("一次可生成 1–40 页 PPT")
    palette = PALETTES.get(theme, PALETTES["ocean"])
    data = template("presentation.pptx")
    for path, raw in data.items():
        if "/theme/" in path and path.endswith(".xml"):
            data[path] = raw.replace(b'typeface="Inter"', f'typeface="{FONT}"'.encode())
    sample = data["ppt/slides/slide1.xml"]
    notes = data["ppt/notesSlides/notesSlide1.xml"]
    deck = xml.fromstring(data["ppt/presentation.xml"])
    listing = deck.find("p:sldIdLst", NS)
    listing.clear()
    rels = xml.fromstring(data["ppt/_rels/presentation.xml.rels"])
    for entry in list(rels):
        if entry.get("Type").endswith("/slide"):
            rels.remove(entry)
    types = xml.fromstring(data[TYPES])
    for idx, slide in enumerate(slides, 1):
        path = f"ppt/slides/slide{idx}.xml"
        note_path = f"ppt/notesSlides/notesSlide{idx}.xml"
        key = relationship(rels, "slide", "/" + path, idx)
        tag(listing, "p:sldId", id=255 + idx, **{"r:id": key})
        links = root("rel:Relationships")
        relationship(links, "slideLayout", "/ppt/slideLayouts/slideLayout6.xml", "layout")
        relationship(links, "notesSlide", "/" + note_path, "notes")
        doc = xml.fromstring(sample)
        tree = doc.find("p:cSld/p:spTree", NS)
        for shape in tree.findall("p:sp", NS):
            tree.remove(shape)
        cover = (
            idx == 1
            and len(slides) > 1
            and not (
                slide.get("points")
                or slide.get("table")
                or (slide.get("chart") or {}).get("labels")
            )
        )
        doc.find("p:cSld/p:bg/p:bgPr/a:solidFill/a:srgbClr", NS).set(
            "val", palette[0] if cover else "FFFFFF"
        )
        compose(tree, slide, idx, cover, palette, images, data, links, types)
        data[path] = dump(doc)
        data[f"ppt/slides/_rels/slide{idx}.xml.rels"] = dump(links)
        note = xml.fromstring(notes)
        body = note.find(".//p:sp/p:txBody", NS)
        if remarks := slide.get("notes"):
            for item in body.findall("a:p", NS):
                body.remove(item)
            paragraph(body, "讲解提示", 13, palette[0], True)
            paragraph(body, remarks, 13, palette[0], bullet=True)
        data[note_path] = dump(note)
        note_links = root("rel:Relationships")
        relationship(note_links, "slide", "/" + path, 1)
        relationship(note_links, "notesMaster", "/ppt/notesMasters/notesMaster1.xml", 2)
        data[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = dump(note_links)
        override(types, path, CONTENT + "presentationml.slide+xml")
        override(types, note_path, CONTENT + "presentationml.notesSlide+xml")
    props = xml.fromstring(data["docProps/app.xml"])
    for part, value in {
        "Slides": len(slides),
        "Notes": len(slides),
        "Application": "GPTBot",
        "PresentationFormat": "16:9",
    }.items():
        props.find("{*}" + part).text = str(value)
    data["docProps/app.xml"] = dump(props)
    data["ppt/presentation.xml"] = dump(deck)
    data["ppt/_rels/presentation.xml.rels"] = dump(rels)
    data[TYPES] = dump(types)
    return package(data)
