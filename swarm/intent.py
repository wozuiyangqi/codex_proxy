"""Detect a positive file request locally, using only the current user message."""

import re
import unicodedata

FORMATS = re.compile(
    r"(?<![a-z0-9_])(?:(?P<pptx>pptx?|power\s*point|幻灯片|演示文稿)|"
    r"(?P<xlsx>xlsx?|excel|电子表格|电子工作簿))(?![a-z0-9_])",
    re.I,
)
REQUEST = re.compile(
    r"生成|制作|输出|导出|制成|创建|产出|提供|做成|写成|整理成|整理为|汇总为|汇总成|转换成|转成|转为|保存为|另存为|打包成|"
    r"制作成|(?:请|帮我|给我|为我)做|做[一份个套张]|写[一份个]|出[一份个]|来[一份个张]|交付|给我|我想要|我需要|需要|想要|我要|只要|"
    r"下载版|下载一份|(?:输出|导出)格式|"
    r"\b(?:make|export|generate|create|prepare|save|provide|give me|i need|i want)\b",
    re.I,
)
NEGATIVE = re.compile(
    r"不要|不用|不必|无需|别再|别做|不要再|不需要|禁止|取消|不想|不做|不生成|不输出|不导出|不提供|"
    r"不允许|别生成|先别|不能|无法|不得|不用再|请勿|别给我|别帮我|do not|don't|without|\bno\b",
    re.I,
)
META = re.compile(
    r"如何|怎么|怎样|为什么|能否支持|支持.{0,8}生成|如果|假如|假设|比如|举例|例句|示例提示词|"
    r"功能|脚本|代码示例|示例代码|教程|使用方法|步骤是什么|会怎样|指令是什么|这句话|(?:之前|刚才|上次|曾经)让你|"
    r"what if|how (?:do|to|can)|(?:能不能|能否|可不可以|是否可以|可以|能够|能)(?!帮我|给我|下载|直接).{0,22}(?:吗|[?？])|"
    r"(?:能不能|能否|可不可以|是否可以|可以)(?!帮我|给我|下载|直接).{0,22}$",
    re.I,
)
PARTIAL = re.compile(
    r"^\s*(?:的)?\s*(?:大纲|提纲|思路|文案|讲稿|脚本|源码|代码|方法|步骤|教程|提示词|标题|公式|函数|宏|插件|接口|技巧|用法|按钮|模板网站|下载链接怎么|"
    r"程序|工具|应用|软件|系统|模块|制作的|里面|中的|里的|内的|(?:分析|制作|开发)?(?:专家|工程师)|outline|formula|script)|"
    r"^\s*的\s*(?:建议|问题|例子|范例|文章|视频|总结|学习资料|数据|内容|介绍|改进意见)",
    re.I,
)
SOURCE = re.compile(
    r"(?:分析|看[看下]?|阅读|读[取一下]?|解读|审阅|审核|检查|总结|对比|评估|解释|研究|修改|更改|打开|已有|"
    r"现有|附件|上传|这[份个张]|那个|这篇|基于|关于|介绍|讲一下|讲讲|推荐|学习|review|analyze|read|this|attached)[^，。]{0,14}$",
    re.I,
)
LINK = re.compile(
    r"^\s*(?:(?:文件|表格|工作簿|文档|演示稿|演示文稿|汇报|报表|workbook|file)\s*)?"
    r"(?:,?\s*(?:以及|和|及|与|还有|再加|并|外加|另附|、|/|\+|&|and)|,)\s*(?:一?[个份张套]|an?\s+)?\s*\.?\s*$",
    re.I,
)
POST = re.compile(
    r"^(?:文件|表格|格式|的形式|的格式|形式|格式的文件|版|版本|文档|工作簿|\s){0,4}\s*(?:也|请|帮我|给我){0,2}"
    r"(?:输出|导出|交付|生成|下载版|供我下载|给我下载|提交给我|呈现|返回|发我|发给我|给我)"
)
CANCEL = re.compile(
    r"(?:不用|不要|不需要|无需|取消|先别|先不)(?:生成|制作|导出|输出)?(?:任何)?文件|算了[,， ]*(?:不用|不要|先不)|这次不要了|先(?:不用|别)做了"
)

# A topic can contain words such as “如何” and “介绍” without asking a how-to
# question or referring to an existing document. Only remove a title attached
# to a request verb (or a second, linked output), never the surrounding request.
TOPIC = re.compile(
    r"(?:关于|介绍|讲解|围绕|基于).{2,40}的(?:总结|介绍|说明|分析)?|"
    r"(?!.*(?:如何|怎么|学习|使用|帮我|给我|请|需要|基于|阅读|这份|已有|附件))"
    r"[\w\s]{2,36}(?:分析|介绍|总结|说明|汇报|方案|报告|数据|清单|计划|设计|对比|统计|评审|功能)"
)


def without_topic(left, linked):
    verbs = list(REQUEST.finditer(left))
    if verbs:
        start = verbs[-1].end()
    elif linked and (link := re.match(r"\s*(?:和|以及|与|及|、|并|另附|还有|再加)", left)):
        start = link.end()
    else:
        return left
    title = left[start:].strip()
    if len(title) > 60:
        return left
    title = re.sub(r"^(?:一?[个份套张])?\s*(?:[0-9一二三四五六七八九十]+\s*页的?)?\s*", "", title)
    return left[:start] if title == "汇报" or TOPIC.fullmatch(title) else left


def unquoted(question):
    text = unicodedata.normalize("NFKC", question)
    text = re.sub(r"^引用 [^\n]{1,40}「[\s\S]{0,1200}」\n\n", "", text, count=1)
    return re.sub(
        r"[\x60]{3}[\s\S]*?[\x60]{3}|[\x60][^\x60\n]*[\x60]|^>.*$|“[^”]*”|「[^」]*」|‘[^’]*’|\"[^\"\n]*\"",
        " ",
        text,
        flags=re.M,
    )


def requests(question):
    text = unquoted(question)
    result = {}
    for clause in re.split(r"[。；;！!\n]|[.](?:\s|$)|(?<=[?？])", text):
        prior = 0
        linked = False
        for match in FORMATS.finditer(clause):
            kind = match.lastgroup
            before = clause[prior : match.start()]
            after = clause[match.end() :]
            prefix, sep, left = before.rpartition(",")
            right = after.split(",")[0]
            prior = match.end()
            last_linked, linked = linked, False
            if NEGATIVE.search(left) or re.match(
                r"^\s*(?:也|都)?(?:不需要|不用|不要|不必|取消|就算了)", right
            ):
                result.pop(kind, None)
                continue
            left = without_topic(left, last_linked)
            joined = last_linked and LINK.fullmatch(prefix + sep + left)
            if META.search(left + match[0] + right) or PARTIAL.search(right):
                continue
            if not joined:
                verbs = list(REQUEST.finditer(left))
                tail = left[verbs[-1].end() :] if verbs else left
                if len(tail) > 50 or SOURCE.search(tail):
                    continue
                if not verbs and not POST.match(right):
                    continue
                if re.search(
                    r"(?:方案|报告|分析|结果|建议|回答|清单|列表|数据)$", tail
                ) and not POST.match(right):
                    continue
            linked = True
            result[kind] = {"status": "waiting"}
        if CANCEL.search(clause[prior:]):
            result.clear()
    return result
