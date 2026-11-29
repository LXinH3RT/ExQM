"""文档类型（book.role）的唯一定义源。

收敛为三档，判据只有一个问题：**这份文档是不是「纲」或「卷」？**

- `textbook` 官方教材。它是系统的『纲』：单元目录与知识点构成对纲标尺。
- `paper`    试卷。有题号、按题计分的成卷，含期中/期末/单元卷、试卷集、自编卷。
- `misc`     散题。其余一律归此：教辅、讲义、自制资料、题库导出……

为什么要收敛：早先有 textbook / workbook / paper_set / lecture / self_made 五档，
区分的是「文档的商业品类」（教辅还是试卷集？自制还是出版物？），而系统真正
关心的只有两件事——能不能当纲用、有没有题号。品类细分带来的是每次接入新资料
都要先争论该填哪个 role，以及同一份资料被不同 Agent 填成不同值后分成两条 book 记录。

判定规则（供拆解方与 LLM 遵循）：
1. 是官方教材（有教材目录页、人教版/统编版等）→ textbook
2. 有明确题号且按题计分 → paper
3. 其余 → misc（不必再区分教辅与自制讲义）
"""
from __future__ import annotations

# 规范化后的三档
TEXTBOOK = "textbook"
PAPER = "paper"
MISC = "misc"

ROLES: tuple[str, ...] = (TEXTBOOK, PAPER, MISC)

ROLE_LABEL: dict[str, str] = {
    TEXTBOOK: "教材（纲）",
    PAPER: "试卷",
    MISC: "散题",
}

ROLE_DESC: dict[str, str] = {
    TEXTBOOK: "官方教材目录，作为对纲校验与组卷的标尺",
    PAPER: "有题号的成卷，按题计分",
    MISC: "教辅、讲义、自制资料等，不区分品类",
}

# 旧值 → 新值。老 bundle 与老库里的值都要能继续工作。
_LEGACY: dict[str, str] = {
    "textbook": TEXTBOOK,
    "paper": PAPER,
    "paper_set": PAPER,      # 试卷集仍是试卷
    "self_made": PAPER,      # 自编卷仍是试卷
    "misc": MISC,
    "workbook": MISC,        # 教辅不再单列
    "lecture": MISC,         # 讲义归散题
    "answer": MISC,          # 答案册也是散题形态
}

# 批次粒度（doc_kind）同样是三档，另加 answer：
# catalog=纲  paper=试卷  misc=散题  answer=答案册
DOC_KINDS: tuple[str, ...] = ("catalog", "paper", "misc", "answer")

_LEGACY_DOC_KIND: dict[str, str] = {
    "catalog": "catalog",
    "paper": "paper",
    "misc": "misc",
    "answer": "answer",
    "workbook": "misc",
    "lecture": "misc",
}


def normalize_role(value: str | None) -> str:
    """把任意 role 写法归一为三档之一。

    未知值一律落到 misc 而不是报错——接入新资料时，role 填错不该阻断导入，
    最坏的结果是它进不了组卷池（散题不参与按单元抽题），可以事后改。
    """
    if not value:
        return MISC
    return _LEGACY.get(str(value).strip().lower(), MISC)


def doc_kind_for_role(role: str | None) -> str:
    """由 role 推批次粒度。"""
    role = normalize_role(role)
    return {TEXTBOOK: "catalog", PAPER: "paper", MISC: "misc"}[role]


def normalize_doc_kind(value: str | None) -> str:
    if not value:
        return "misc"
    return _LEGACY_DOC_KIND.get(str(value).strip().lower(), "misc")
