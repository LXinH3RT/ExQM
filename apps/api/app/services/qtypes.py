"""题型清单的唯一定义源。

新增题型只需改这里，其余三处（schema enum、meta 端点、组卷排序与分值）由它派生。
原实现把同一份枚举硬编码在四处，任一处漏改会导致 schema 通过但组卷配额失效。
"""
from __future__ import annotations

# 小学题型（保持原有顺序与分值，避免破坏既有题库）
PRIMARY_TYPES: list[str] = [
    "口算", "计算", "填空", "选择", "判断", "拼音", "字词", "笔画",
    "连线", "默写", "听写", "古诗", "字谜", "看图列式", "应用", "操作",
]

# 中学题型（ExQM 新增）
SECONDARY_TYPES: list[str] = [
    "单选题", "多选题", "填空题", "判断题", "解答题", "计算题",
    "实验题", "阅读理解", "作文题",
]

# 兜底
OTHER_TYPE = "其他"

# 组卷遍历顺序：generate_paper() 按此顺序抽题
TYPE_ORDER: list[str] = PRIMARY_TYPES + SECONDARY_TYPES + [OTHER_TYPE]

# 每题默认分值（总分不齐时按比例再调整）
DEFAULT_SCORE_PER_TYPE: dict[str, float] = {
    # 小学
    "口算": 1, "计算": 1, "判断": 1, "填空": 2, "选择": 2, "拼音": 2, "字词": 2,
    "笔画": 2, "连线": 2, "默写": 2, "听写": 2, "古诗": 2, "字谜": 2, "操作": 2,
    "看图列式": 4, "应用": 4,
    # 中学
    "单选题": 2, "多选题": 3, "填空题": 2, "判断题": 1, "解答题": 8,
    "计算题": 4, "实验题": 6, "阅读理解": 8, "作文题": 30,
    # 兜底
    "其他": 2,
}

# 难度：1-5
DIFFICULTY_LABELS: dict[int, str] = {
    1: "很容易", 2: "较容易", 3: "中等", 4: "较难", 5: "很难",
}

# 答案状态
ANSWER_STATUS = ("present", "missing", "ai_draft")
ANSWER_STATUS_LABEL: dict[str, str] = {
    "present": "有答案",
    "missing": "待补答案",
    "ai_draft": "AI 草稿",
}


def validate_registry() -> list[str]:
    """启动时自检：三个清单必须互相覆盖。返回问题列表。

    设计意图：让漏改在启动时报出来，而不是等到组卷时才发现抽不到题。
    """
    problems: list[str] = []
    type_set = set(TYPE_ORDER)
    score_set = set(DEFAULT_SCORE_PER_TYPE)
    if len(TYPE_ORDER) != len(type_set):
        problems.append(f"TYPE_ORDER 有重复项：{TYPE_ORDER}")
    missing = type_set - score_set
    if missing:
        problems.append(f"DEFAULT_SCORE_PER_TYPE 缺少题型：{sorted(missing)}")
    extra = score_set - type_set
    if extra:
        problems.append(f"DEFAULT_SCORE_PER_TYPE 有 TYPE_ORDER 之外的类型：{sorted(extra)}")
    if OTHER_TYPE not in type_set:
        problems.append("TYPE_ORDER 缺少兜底题型「其他」")
    return problems
