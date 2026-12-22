"""File requests must come from the user's current instructions, never from a transcript."""

import pytest

from swarm import reports


@pytest.mark.parametrize(
    "question,expected",
    [
        ("给我生成一份10页的PPT供下载", {"pptx"}),
        ("做个 PowerPoint 演示文稿。", {"pptx"}),
        ("把上一轮讨论整理成 8 页幻灯片", {"pptx"}),
        ("请把结论用 PPT 的形式输出", {"pptx"}),
        ("需要一个excel", {"xlsx"}),
        ("导出为 Excel 文件", {"xlsx"}),
        ("把数据整理成 .xlsx", {"xlsx"}),
        ("给我一份可下载的电子表格", {"xlsx"}),
        ("请生成 PPT 和 Excel", {"pptx", "xlsx"}),
        ("我要一份 Excel、一个 PPT。", {"pptx", "xlsx"}),
        ("请给我导出ppt，另外也需要 Excel", {"pptx", "xlsx"}),
        ("不要生成PPT，只需要Excel", {"xlsx"}),
        ("生成 Excel，不要 PPT", {"xlsx"}),
        ("分析上传的Excel做成PPT", {"pptx"}),
        ("把附件 PPT 中的数据导出为 Excel", {"xlsx"}),
        ("请生成 PPT 大纲，再输出一份 Excel", {"xlsx"}),
        ("Create a 5-slide PowerPoint and an Excel workbook.", {"pptx", "xlsx"}),
        ("Please export these data as an XLSX.", {"xlsx"}),
        ("分析一下这份 PPT", set()),
        ("请深入分析报告并写成 Word", set()),
        ("请做一份 PPT 大纲", set()),
        ("制作PPT的步骤是什么？", set()),
        ("能不能生成ppt下载？", set()),
        ("为什么我说生成PPT没有生成？", set()),
        ("写一个可以生成 Excel 的 Python 脚本", set()),
        ("如何用 Python 生成 pptx 和 xlsx？", set()),
        ("如果我要你生成Excel会怎样？", set()),
        ("不必输出 PPT 或 Excel", set()),
        ("生成 PPT，算了，不用做 PPT 了。", set()),
        ("只分析，不要生成Excel。帮我看看PPT", set()),
        ("解释“帮我生成PPT”这句话", set()),
        ("引用 某人「请生成 PPT 和 Excel」\n\n你同意吗？", set()),
        ("引用 某人「请生成 PPT」\n\n这次请导出Excel", {"xlsx"}),
        ("请读取数据.xlsx，告诉我结论", set()),
        ("给我看看这份 PPT", set()),
        ("需要一个 Excel 公式求和", set()),
        ("帮我做个生成 PPT 的功能", set()),
        ("帮我做PPT", {"pptx"}),
        ("请把成果写成PPT", {"pptx"}),
        ("请生成 PPT 文件和 Excel 文件", {"pptx", "xlsx"}),
        ("请生成一份 Excel 表格和 PPT 汇报", {"xlsx", "pptx"}),
        ("给我一份可以下载的 .xlsx 和 .pptx", {"xlsx", "pptx"}),
        ("请用 PPT 格式给我", {"pptx"}),
        ("用 PPT 呈现结果", {"pptx"}),
        ("请以Excel格式返回结果", {"xlsx"}),
        ("想要把PPT里面的东西用Excel呈现", {"xlsx"}),
        ("把PPT中的表格导出Excel", {"xlsx"}),
        ("请生成项目分析，并用excel表格发我", {"xlsx"}),
        ("帮我出一个带公式的 Excel 工作簿", {"xlsx"}),
        ("不要生成 PPT 文件和 Excel 文件", set()),
        ("不能生成 PPT", set()),
        ("现在你能够生成PPT吗？", set()),
        ("请给我分析 Excel 的反例", set()),
        ("我需要更改 Excel 表格的数据", set()),
        ("帮我生成关于PPT制作的文章。", set()),
        ("给我一个基于PPT的总结", set()),
        ("之前让你生成PPT效果不好", set()),
        ("能生成Excel吗？", set()),
        ("不能输出PPT还是无法生成Excel？", set()),
        ("请生成 PPT，但这次不需要文件，只要提纲。", set()),
        ("请生成 PPT，不过算了，不用做了。", set()),
        ("如果要生成 PPT，你需要我提供哪些材料", set()),
        ("生成 PPT 的工具有哪些？", set()),
        ("你可以给我介绍下 PPT 吗", set()),
        ("我需要 Excel 中的数据", set()),
        ("生成一个能导出 Excel 的程序", set()),
        ("如何生成一份PPT？请另外导出 Excel 文件", {"xlsx"}),
        ("请输出结论。例句：请生成 PPT。", set()),
        ("用户说‘生成PPT’，是什么意思？", set()),
        ("请生成“营销分析”主题的 PPT", {"pptx"}),
        ("请输出 PPT 格式的详细分析", {"pptx"}),
        ("给我讲一下 Excel 的用法", set()),
        ("给我推荐一个 PPT 模板网站", set()),
        ("我需要学习如何编写PPT", set()),
        ("给我 3 个使用 Excel 的技巧", set()),
        ("帮我生成支持下载 Excel 的按钮", set()),
        ("我想做一个导出 Excel 的接口", set()),
        ("请生成 Excel 和 PPT 的 Python 示例代码", set()),
        ("上传的资料里提到“生成 PPT”，我要的是 Excel 公式。", set()),
        ("我需要 PPT 里的表格导出成 Excel", {"xlsx"}),
        ("能帮我把测试记录整理为一个 Excel 吗？", {"xlsx"}),
        ("请汇总为一份 Excel", {"xlsx"}),
        ("请将调研结论做成可下载的演示文稿和电子表格", {"pptx", "xlsx"}),
        ("请把讨论内容整理成能下载的PPT，我只想先看大纲，先别生成文件。", set()),
        ("先不用PPT，也不用Excel，只写一段话", set()),
        ("输出结论就好，PPT 和 Excel 都不用生成", set()),
        ("请制作6页 PPT 和 Excel。Excel 取消。", {"pptx"}),
        ("生成PPT后不要导出Excel", {"pptx"}),
        ("请把计划整理成 Excel，PPT 也帮我生成一份", {"pptx", "xlsx"}),
        ("请生成一个 Excel 统计表，不要做成 PPT", {"xlsx"}),
        ("生成一份关于数据库设计的 PPT", {"pptx"}),
        ("请生成一个关于如何设计数据库的 PPT 文件", {"pptx"}),
        ("生成一份介绍 GPTBot 的 PPT", {"pptx"}),
        ("请给我做一份 8 页的产品功能介绍 PPT，附讲稿", {"pptx"}),
        ("我想要一个这次群聊的总结ppt", {"pptx"}),
        ("把以上内容整理成产品功能说明PPT", {"pptx"}),
        ("请生成订单分析PPT", {"pptx"}),
        ("请输出一份订单数据 Excel，带公式。", {"xlsx"}),
        ("给我导出一份订单数据Excel", {"xlsx"}),
        ("整理成一份订单清单 Excel 和一份关于发布计划的 PPT", {"xlsx", "pptx"}),
        ("我需要一份关于项目管理的 PPT 和 Excel", {"pptx", "xlsx"}),
        ("帮我生成一个介绍PPT功能的文档", set()),
        ("给我写一份介绍 Excel 的文章", set()),
        ("我想要一个Excel分析专家的建议", set()),
        ("请帮我写一个导出 Excel 的系统", set()),
        ("请给我一份关于如何使用 PPT 的建议", set()),
        ("帮我生成一份基于附件 Excel 的总结", set()),
        ("帮我生成一个关于数据库设计的 PPT 大纲", set()),
        ("能不能生成一份关于数据库的 PPT？", set()),
        ("如果生成一份关于数据库设计的 PPT 需要多久？", set()),
        ("请不要生成关于数据库设计的 PPT", set()),
        ("我想学如何生成订单分析 PPT", set()),
        ("请分析 Excel 的内容", set()),
        ("请把文档总结成三句话，再给我介绍 PPT", set()),
        ("请勿生成 PPT 和 Excel", set()),
        ("别帮我生成 PPT", set()),
        ("先生成一份 PPT，先不用做了。", set()),
        ("我需要关于产品设计的PPT的建议", set()),
        ("请给我一个如何分析 PPT 的例子", set()),
        ("我需要一份基于附件的总结 PPT", {"pptx"}),
        ("我需要一份产品功能 PPT", {"pptx"}),
        ("请生成一份项目数据统计 Excel，和一份汇报 PPT", {"xlsx", "pptx"}),
        ("请给我一份如何分析PPT的教程", set()),
        ("请生成一个教大家如何分析 PPT 的视频", set()),
        ("请只解释如何做一份产品功能 PPT", set()),
        ("请写一份 PPT 和 Excel 的使用方法", set()),
        ("请做一份PPT，介绍GPTBot的功能。不要 Excel。", {"pptx"}),
    ],
)
def test_only_an_explicit_positive_request_creates_files(question, expected):
    info = reports.plan(question, "parallel", 4, [], "inline")
    assert set(info.get("exports", {})) == expected


@pytest.mark.parametrize(
    "prompt,count",
    [
        ("分析附件第3页，生成PPT", None),
        ("根据 20 页的PDF生成一份 4 页PPT", 4),
        ("请生成一份PPT，共 6 页", 6),
        ("制作一份十二页的演示文稿", 12),
        ("Create a 5-slide PowerPoint", 5),
        ("引用 上游「请做3页PPT」\n\n本轮需要一份PPT", None),
        ("生成 PPT，7到10页即可", None),
        ("请生成 8 页的产品介绍 PPT", 8),
    ],
)
def test_only_requested_slide_count_applies(prompt, count):
    from swarm.delivery import page_count

    assert page_count(prompt) == count


def test_word_size_delivery_stays_independent_of_requested_files():
    plan = reports.plan("现在输出 PPT 和 Excel", "parallel", 1, [], "auto", 200, 400)
    assert set(plan["exports"]) == {"pptx", "xlsx"}
    row = dict(content="数据" * 350, status="done", member=3, name="测试", step=1)
    assert reports.decision(plan, [row])["status"] == "preparing"
    assert reports.decision(plan, [dict(row, content="简短")])["status"] == "inline"
    no = reports.plan("详细分析", "parallel", 8, [dict(path="生成PPT.xlsx")], "word")
    assert not no.get("exports")
    assert reports.decision(no, [row])["status"] == "preparing"


def sample_sheet():
    return dict(
        name="订单清单",
        headers=["单号", "数量", "单价", "金额", "日期", "备注"],
        types=["text", "number", "number", "number", "date", "text"],
        rows=[
            ["0001", "2", "15", "=B2*C2", "2026-12-22", '=HYPERLINK("untrusted")'],
            ["0002", "3", "8", "=B3*C3", "2026-12-23", "+99"],
            ["合计", "=SUM(B2:B3)", "", "=SUM(D2:D3)", "", ""],
        ],
    )


def sample_slides():
    return [
        dict(title="订单核对", subtitle="两笔订单的数量和金额", points=[]),
        dict(
            title="五件商品合计 54 元",
            subtitle="单价按元计算",
            points=["第一笔订单 30 元", "第二笔订单 24 元"],
            table=[["编号", "数量", "单价"], ["0001", "2", "15"], ["0002", "3", "8"]],
        ),
        dict(
            title="订单金额对比",
            subtitle="单位为元",
            points=["首笔订单比第二笔多 6 元。"],
            chart=dict(name="订单金额（元）", labels=["第一笔", "第二笔"], values=[30, 24]),
        ),
    ]


def test_mac_theme_and_wrapping_of_metric_labels():
    from swarm import office

    slides = sample_slides()
    slides[2]["points"] = ["10人组仅测一次，并行13.02秒，原生97.56秒。"]
    parts = inspect_file(office.presentation(slides))
    for path, tree in parts.items():
        if "/theme/" in path:
            assert not tree.findall(".//*[@typeface='Inter']")
    assert parts["ppt/charts/chart3.xml"].find(".//{*}dLbls/{*}txPr") is not None
    assert any("97.56秒" in t.text for t in parts["ppt/slides/slide3.xml"].findall(".//{*}t"))


def test_reject_truncated_content_instead_of_exporting_unreadable_rows():
    from swarm import office

    with pytest.raises(ValueError):
        office.presentation([dict(title="汇总", points=["超长" * 500])])
    with pytest.raises(ValueError):
        office.presentation([dict(title="汇总", table=[["空缺", "数据"], ["只有一个字段"]])])


def inspect_file(data):
    import io
    import zipfile
    from posixpath import dirname, join, normpath

    from defusedxml import ElementTree as et

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        assert len(z.namelist()) == len(set(z.namelist()))
        parts = {
            path: et.fromstring(z.read(path))
            for path in z.namelist()
            if path.endswith((".xml", ".rels"))
        }
        for path, node in parts.items():
            if path.endswith(".rels"):
                for rel in node:
                    assert rel.get("TargetMode") != "External"
                    actual = normpath(join(dirname(dirname(path)), rel.get("Target"))).lstrip("/")
                    assert actual in z.namelist(), (path, actual)
    return parts


def test_sheet_numeric_types_formulas_cached_values_and_no_injection():
    from swarm.office import workbook

    data = workbook([sample_sheet(), dict(sample_sheet(), name="单据")])
    parts = inspect_file(data)
    sheet = parts["xl/worksheets/sheet1.xml"]
    assert "xl/worksheets/sheet2.xml" in parts
    assert sheet.find(".//{*}autoFilter") is not None
    cells = {c.get("r"): c for c in sheet.findall(".//{*}c")}
    assert "0001" in "".join(cells["A2"].itertext())
    assert cells["B2"].findtext("{*}v") == "2"
    assert cells["D2"].findtext("{*}f") == "B2*C2"
    assert float(cells["D4"].findtext("{*}v")) == 54
    assert float(cells["E2"].findtext("{*}v")) > 45000
    assert cells["F2"].find("{*}f") is None
    assert cells["F3"].find("{*}f") is None
    assert len(sheet.findall(".//{*}f")) == 4


def test_editable_ppt_with_native_table_chart_and_image():
    import io
    import zipfile

    from PIL import Image

    from swarm.office import presentation

    image = io.BytesIO()
    Image.new("RGB", (240, 150), "pink").save(image, format="JPEG")
    slides = sample_slides() + [dict(title="样品图", points=["颜色以实物为准。"], image=1)]
    data = presentation(slides, "berry", [image.getvalue()])
    parts = inspect_file(data)
    assert len(parts["ppt/presentation.xml"].find("{*}sldIdLst")) == 4
    for i, s in enumerate(slides, 1):
        slide = parts[f"ppt/slides/slide{i}.xml"]
        assert s["title"] in "".join(slide.itertext())
    assert parts["ppt/slides/slide2.xml"].find(".//{*}tbl") is not None
    assert parts["ppt/slides/slide3.xml"].find(".//{*}chart") is not None
    assert parts["ppt/slides/slide4.xml"].find(".//{*}pic") is not None
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        embedded = next(n for n in z.namelist() if n.endswith(".xlsx"))
        assert "xl/workbook.xml" in inspect_file(z.read(embedded))


def test_bad_model_content_cannot_supply_external_formula_or_unsafe_filename():
    from swarm.office import workbook

    sheet = sample_sheet()
    sheet["name"] = "x:/?*"
    sheet["rows"][0][3] = '=WEBSERVICE("https://example.org/")'
    parts = inspect_file(workbook([sheet]))
    node = parts["xl/worksheets/sheet1.xml"].find(".//{*}c[@r='D2']")
    assert node.find("{*}f") is None
    assert "/" not in parts["xl/workbook.xml"].find(".//{*}sheet").get("name")
