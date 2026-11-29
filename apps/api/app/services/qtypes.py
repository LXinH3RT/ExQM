"""题型清单的唯一定义源。

**只有四类**：单选题 / 多选题 / 填空题 / 解答题。

早先版本按学段各列一套（小学 16 种、中学 9 种，合计 25 种）。那套分类在
「拆解」阶段有用——它记录了卷面上印的是什么；但在「组卷」阶段是负担：
一所学校的卷子只有四五个大题，配额表却要填 25 个格子，其中二十个必然留空。
更糟的是同一概念有两个名字（`填空` 与 `填空题`、`计算` 与 `计算题`），
拆解端用哪个全凭运气，组卷时按题型限额就永远抽不满。

现在的分工：
- **入库分类只有四类**。导入时旧写法由 `normalize_q_type()` 折叠为四类之一，
  库里不再存在第五种值。
- 卷面细分信息不丢：原始写法留在 `content.raw_q_type`（若拆解端提供），
  卷面排版按四类分节。

**兼容范围只保留一个旧名**：`计算题` → 填空题。其余旧名（口算、判断、拼音、
连线、默写、作文题、阅读理解、其他 …）已在 2026-11-29 按用户决定**删除**，
不再是可接受的输入。这个口子不为「历史兼容」存在，而是因为这个判断本身
仍有争议、且拆解端产出里确实高频出现——留着它比逼着每个人去查表更省事。

删除旧名的代价必须正视：schema 的 q_type 枚举同步收窄后，含旧名的 bundle
会在校验阶段**整包被拒**。为避免用户对着「not one of [...]」猜，校验入口
（`bundle_import.validate_bundle`）会先跑一遍题型预检，直接说出是第几题、
印的是什么、该改成什么。

新增题型只改本文件。schema enum、meta 端点、组卷排序与分值都由它派生。
"""
from __future__ import annotations

# 四类题型，顺序即组卷分节顺序
SINGLE = "单选题"
MULTI = "多选题"
BLANK = "填空题"
ESSAY = "解答题"

TYPE_ORDER: list[str] = [SINGLE, MULTI, BLANK, ESSAY]

CANONICAL_TYPES: tuple[str, ...] = (SINGLE, MULTI, BLANK, ESSAY)

# 每题默认分值（总分不齐时按比例再调整）
DEFAULT_SCORE_PER_TYPE: dict[str, float] = {
    SINGLE: 2,
    MULTI: 3,
    BLANK: 2,
    ESSAY: 8,
}

# 唯一的旧名兼容项。
#
# `计算题` 归**填空**而非解答，是 2026-11-29 用户明确决定的口径：
# 这类题（`计算下列各题`、`先化简再求值`）在卷面上虽然常留大片作答空间，
# 但系统当前的用途是「按四类分节排版」，填一个结果就能对答案。
# 这一点与教学直觉（写过程）不一致，属于有意的产品取舍，不是归类错误，
# 所以在这里写明来由，避免日后被人当成 bug 顺手改回归解答题。
_Q_TYPE_ALIASES: dict[str, str] = {
    "计算题": BLANK,
}

# 已删除的旧名 → 现在应当写什么。**本表只用于报错提示，不参与归一**。
# 拆解端与人工录入仍会写出这些名字，报错里直接给出正确答案，
# 比让人去翻代码或文档快得多。值为空串表示「没有对应关系，请人工判断」。
_REMOVED_TYPE_HINTS: dict[str, str] = {
    "口算": "填空题", "判断": "填空题", "判断题": "填空题",
    "默写": "填空题", "听写": "填空题", "字词": "填空题", "拼音": "填空题",
    "笔画": "填空题", "古诗": "填空题", "字谜": "填空题", "连线": "填空题",
    "填空": "填空题",
    "选择": "单选题", "选择题": "单选题", "单选": "单选题",
    "单项选择题": "单选题",
    "多选": "多选题", "多项选择题": "多选题", "不定项选择题": "多选题",
    "解答": "解答题", "计算": "", "应用": "解答题", "应用题": "解答题",
    "看图列式": "解答题", "操作": "解答题", "实验题": "解答题",
    "阅读理解": "解答题", "作文题": "解答题", "作图题": "解答题",
    "证明题": "解答题", "其他": "", "其它": "",
}

# 拆解端没给题型时的推断：有选项就是单选，没有就当解答题。
# 不推断成填空题——填空题需要卷面留空位，错误标注会让卷面排版出现空括号。
_Q_TYPE_FALLBACK_NO_OPTIONS = ESSAY
_Q_TYPE_FALLBACK_WITH_OPTIONS = SINGLE


def normalize_q_type(raw: str | None, options: list | None = None,
                     answer: str | None = None) -> str:
    """把题型写法折叠为四类之一。

    `计算题` 折为填空题（见 `_Q_TYPE_ALIASES` 的说明）；已删除的旧名不再归一，
    而是按「有没有选项」兜底——它们到达这里时通常来自库里的存量数据或
    人工在界面上的手填，此时报错让整次操作失败没有意义。

    参数 options / answer 只用于「题型缺失或无法识别」时的推断，不改变
    已声明且可识别的类型。

    一个例外：声明为单选但答案是多个字母（`ABD`）时升为多选。
    这条不是猜，是纠错：单选只有唯一正确项，答案出现两个字母只可能是
    拆解端把多选题标成了单选，而卷面上那题确实是多选。
    """
    t = (raw or "").strip()

    # 全角/半角、空白差异：`单选 题`、`填空题　` 都归一到无空白形式
    compact = "".join(t.split())

    if compact in CANONICAL_TYPES:
        resolved = compact
    elif compact in _Q_TYPE_ALIASES:
        resolved = _Q_TYPE_ALIASES[compact]
    else:
        # 未识别的写法按「有没有选项」兜底，不原样保留：
        # 留一个第五种值在库里，组卷配额就永远对不上。
        resolved = (_Q_TYPE_FALLBACK_WITH_OPTIONS if options
                    else _Q_TYPE_FALLBACK_NO_OPTIONS)

    if resolved == SINGLE and _looks_multi_answer(answer):
        return MULTI
    return resolved


def is_accepted_q_type(raw: str | None) -> bool:
    """这个写法能不能直接入库（四类 + 兼容的旧名）。"""
    compact = "".join((raw or "").split())
    return compact in CANONICAL_TYPES or compact in _Q_TYPE_ALIASES


def explain_rejected_q_type(raw: str | None) -> str:
    """给已被删除的旧名一句可执行的说明。

    返回空串表示「不是已知旧名」，调用方按通用报错处理。
    这里不抛异常：它要能嵌进一条更长的报错里，由调用方决定措辞。
    """
    compact = "".join((raw or "").split())
    if not compact or compact in CANONICAL_TYPES:
        return ""
    target = _REMOVED_TYPE_HINTS.get(compact)
    if target is None:
        return (f"「{compact}」不是四类题型之一，也不是受支持的旧写法；"
                f"请改为 {'、'.join(TYPE_ORDER)} 之一")
    if not target:
        return (f"「{compact}」已不再接受，且没有固定的对应关系；"
                f"请按「学生怎么作答」自行判断后写四类之一"
                f"（{'、'.join(TYPE_ORDER)}）")
    return f"「{compact}」已不再接受，请改写为「{target}」"


def _looks_multi_answer(answer: str | None) -> bool:
    """答案是否为「多个选项字母」，如 `ABD`、`A,C`、`B D`。

    只在答案整体就是字母串时成立。`AD 边上的高` 这类带文字的答案不算——
    那是以字母命名的线段，不是多选。
    """
    if not answer:
        return False
    s = "".join(ch for ch in answer.upper() if ch.isalpha() or ch.isdigit())
    letters = [ch for ch in s if "A" <= ch <= "H"]
    return len(letters) >= 2 and len(letters) == len(s)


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

# 一审状态与对纲结论。
#
# 这两个取值集合原先只写在 `routers/questions.py:bulk_update()` 的局部变量里，
# PATCH 完全没有校验——写进 `Confirmed`（首字母大写）或任何笔误都会静默入库，
# 而组卷池只认 `status == "confirmed"`、`scope_status == "ok"`，
# 于是那道题从此抽不到，界面上却看不出任何异常。
# 现在统一放这里，PATCH / 批量更新 / 前端下拉都从这里派生。
STATUS = ("draft", "confirmed", "rejected")
SCOPE_STATUS = ("ok", "extension", "suspect", "pending")


def validate_registry() -> list[str]:
    """启动时自检：题型清单与分值表必须互相覆盖。返回问题列表。

    设计意图：让漏改在启动时报出来，而不是等到组卷时才发现抽不到题。
    """
    problems: list[str] = []
    type_set = set(TYPE_ORDER)
    score_set = set(DEFAULT_SCORE_PER_TYPE)
    if len(TYPE_ORDER) != len(type_set):
        problems.append(f"TYPE_ORDER 有重复项：{TYPE_ORDER}")
    if type_set != set(CANONICAL_TYPES):
        problems.append(f"TYPE_ORDER 必须与 CANONICAL_TYPES 一致：{TYPE_ORDER}")
    missing = type_set - score_set
    if missing:
        problems.append(f"DEFAULT_SCORE_PER_TYPE 缺少题型：{sorted(missing)}")
    extra = score_set - type_set
    if extra:
        problems.append(f"DEFAULT_SCORE_PER_TYPE 有 TYPE_ORDER 之外的类型：{sorted(extra)}")
    # 别名表不得把旧名映射到清单之外的值，否则入库会写出第五种题型
    bad = {k: v for k, v in _Q_TYPE_ALIASES.items() if v not in type_set}
    if bad:
        problems.append(f"别名表映射到未知题型：{bad}")
    # 提示表的目标也必须落在四类里；写错会让报错把用户引向一个同样非法的值
    bad_hint = {k: v for k, v in _REMOVED_TYPE_HINTS.items()
                if v and v not in type_set}
    if bad_hint:
        problems.append(f"旧名提示表指向未知题型：{bad_hint}")
    # 同一个名字不能既被接受又被提示改写，那样报错与行为会互相矛盾
    overlap = set(_Q_TYPE_ALIASES) & set(_REMOVED_TYPE_HINTS)
    if overlap:
        problems.append(f"这些名字同时出现在别名表与旧名提示表：{sorted(overlap)}")
    return problems
