"""Condition and attribution instructions for ordinary paper studies."""

import re

_QUANTITATIVE = re.compile(
    r"百分点|准确率|错误率|数值|百分比|相差多少|提升多少|性能差距|"
    r"\b(?:percentage points?|numerical|accuracy|error rate|how much|top[- ]?\d+)\b",
    re.I,
)

_NUMERIC_PLAN = (
    "若需核算差值，分开检索训练设置与主结果表。"
    "目标中写明题目指定的模型和指标，在 terms 中将模型全名、指标、数据集分别作为独立检索词。"
)
_NUMERIC_CHECK = (
    "核算数据前逐一核对模型版本、数据集、列名、指标方向和小数完整性。"
    "同一页可能有多张表，不能用正文提到的表号指代旁边的数据行。"
    "分清本文重训、转引和其他配置；检查换算、差值及摘要与正文是否一致。"
    "逐字核对数值和对象，不能替原句改换比较对象。数值相同不能证明同源。"
)
_NUMERIC_WRITE = (
    "用户要求差值且两边数据充分时，给出对应原值、同口径换算、带方向的算式和单位。"
    "训练设置不同不妨碍报告可比的描述性差值，但不能据此断言因果。"
    "若同页表头和行分段，合引原文，不能补齐被截断的小数。"
    "只对原文明确支持的变体概括结果。复现建议与现有实验事实分开写。"
)


def numeric_guidance(question: str, role: str) -> str:
    if not _QUANTITATIVE.search(question):
        return ""
    if role == "planner":
        return _NUMERIC_PLAN
    if role == "writer":
        return _NUMERIC_CHECK + _NUMERIC_WRITE
    if role == "verify":
        return _NUMERIC_CHECK + "即使建议合理，也要逐项核对其依据中每个变体的结果。"
    if role == "critic":
        return _NUMERIC_CHECK + (
            "若问题是能否归因，可用明确的条件差异支持无法归因。仍须检查其他要求。"
        )
    return _NUMERIC_CHECK


CONDITIONS = (
    "分清作者自己的实验、对照方法和转述。分别核对无监督、监督、联合训练、"
    "评测各阶段的数据来源，不能借用其他阶段或基线的条件。"
    "indented_rows 仅标出缩进的 line 与它上方的 above，不能据缩进推断语义。"
)
CHECK_CONDITIONS = (
    "消融表可能丢失层级。缩进行不能单独证明相对主模型的变化，"
    "须核对上一行的附加条件、表注或正文。条件不明给 insufficient。"
    "对比主张必须有双方在所问设置下的直接原文支持，"
    "不能用某基线或联合训练的数据集证明作者无监督方法的语料。"
    "结论合理但前提缺证据，仍给 partial。"
)
WRITE_CONDITIONS = (
    "优先解释所问操作。没有要求的消融数字省略。"
    "必须报数时，明确列名与完整行条件。缩进行缺上级依据则不报数，"
    "对比缩进行的数值必须附上级条件的原文短标签，不能只写子行名称。"
    "一项条件跨两段时合引原文。只在两篇相应设置均有直接依据时才断言条件不同，"
    "否则说明无法直接比较的证据缺口。"
)
