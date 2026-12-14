"""难度量化：从题目已有字段算出可复现的难度特征，再映射成 1–5。

## 这个模块解决什么问题

此前 `difficulty` 是一个**由拆解端（人或 LLM）凭感觉打的 1–5 星**，
系统里没有任何特征、权重或校准。实测本地库 103 道题：

    1: 13 题   2: 18 题   3: 48 题（46.6%）   4: 14 题   5: 10 题

`3` 占了近一半，说明多数情况就是「不知道该给几星，写个中间值」。
而组卷只拿它做区间过滤，于是「难度」退化成几乎不改变行为的三档开关。

## 难度的本质是推导量，不是输入

它是「这道题对目标学生有多难」，而这个判断只能来自题目自身的可观察特征
加上同类题的历史分布。让拆解端直接声明，等于让它凭空给出一个没有依据的数。

本模块做两件事，都是可复现的：

1. `extract_features()` —— 从已入库字段算 8 个特征，纯函数，同输入同输出；
2. `rank_difficulty()` —— 加权求和后**按 (科目, 题型) 分桶做百分位映射**。

## 为什么用百分位而不是固定阈值

「物理卷整体比语文卷难」「解答题整体比单选题难」是常态。固定阈值会让
某个桶全挤在高档、另一个桶全挤在低档。桶内百分位自带校准：
每个桶的分布都被摊平到 1–5 档，跨桶不可比的问题自然消失。

## 为什么特征先落 `content.features` 而不是新列

`content` JSON 列已存在且基本闲置（实测 91 道题是 `null`），写进去零迁移。
先观察一段真实效果，确认特征与人工判断对得上，再决定是否升成独立列。

## 人工值不被覆盖

本模块只产出「自动分」，在 `difficulty_auto` 列与 `content.features` 里。
`difficulty` 仍由拆解端与人工维护——那才是最终呈现给人看的字段，
自动分只在组卷时可按开关启用。
"""
from __future__ import annotations

import re

FEATURE_KEYS = ("len", "math", "subq", "img", "cog", "stage", "nkp", "kp_median")

SUB_ITEM = re.compile(r"[（(]\s*\d{1,2}\s*[)）]")

CIRCLED_ITEM = re.compile(r"[①②③④⑤⑥⑦⑧⑨⑩]")

COGNITIVE_VERBS = (
    "证明", "作图", "探究", "是否存在", "最值", "分类讨论",
    "取值范围", "恒成立", "充要条件",
)

_FORMULA_PAIR = re.compile(r"\$[^$]+\$")
_KATEX = re.compile(r"class=\"katex")

PRIOR = {
    "单选题": 2.4,
    "多选题": 3.2,
    "填空题": 2.6,
    "解答题": 3.8,
}

PRIOR_DEFAULT = 3.0

BLEND_SAMPLE = 200.0


def _clamp01(value: float) -> float:
    return 0.0 if value < 0 else (1.0 if value > 1 else value)


def count_sub_questions(stem: str) -> int:
    """数小问：`(1)(2)` 与 `①②` 两种写法都算。

    取两者较大值而不是相加：同一道题可能既有 `(1)` 又有 `①` 表示同一层
    小问（不同拆解源写法不一），相加会翻倍。

    **`(1)` 不要求出现在行首**：实测很多小问就写在同一行
    （`（1）求证… （2）求…`）。原先复用 `word_common.SUB_ITEM`，那个正则
    带 `^` 行首锚点，用于「拆段」是合适的，用于「计数」会大量漏算——
    一行里只数得到第一个。

    风险：`(1)` 形式的括号也可能出现在正文里（如「由（1）可知」）。那种
    情况确实会多算一个，但小问数只是难度特征之一（权重 1/8），个别误差
    不影响排序；而漏算整行小问的影响要大得多。
    """
    text = stem or ""
    parens = len(SUB_ITEM.findall(text))
    circled = len(CIRCLED_ITEM.findall(text))
    return max(parens, circled)


def count_formulas(stem: str, stem_html: str | None = None) -> int:
    """数公式：优先按 `$...$` 对数；退而数 KaTeX 渲染结果。

    `$` 成对出现才是公式。只看单个 `$` 的个数会把「价格 $5」这类文字算进去，
    所以用成对匹配。
    """
    text = stem or ""
    pairs = len(_FORMULA_PAIR.findall(text))
    if pairs:
        return pairs
    if stem_html:
        return len(_KATEX.findall(stem_html))
    return 0


def extract_features(question, kp_stage=None, kp_median=None) -> dict:
    """从一道题算出 8 个难度特征，全部归一到 [0, 1]。

    ## 参数

    `question` 只需有 `stem` / `stem_html` / `images` / `knowledge_points`
    / `grade` / `semester` 这几项，因此测试可以直接传简单对象。

    `kp_stage` 是回调：给知识点名，返回它首次出现的学段键（`scope.stage_key`）。
    单独传而不是在函数里查库，是为了让本函数保持纯函数、可单测。

    `kp_median` 是回调：给知识点名，返回该知识点历史难度的中位数。
    冷启动阶段库里没有样本，回调返回 None 时该特征取 0.5（中性）。

    ## 八个特征

    | key | 含义 | 为什么它指示难度 |
    |---|---|---|
    | len | 题干字符数 | 长题通常条件多、步骤多 |
    | math | 公式密度 | 公式多意味着抽象程度高 |
    | subq | 小问数 | 多问 = 综合题 |
    | img | 是否含图 | 几何/图表题普遍偏难 |
    | cog | 认知动词 | 证明、探究、分类讨论属高层级 |
    | stage | 知识点首次学段与本学段的距离 | 跨学段引用 = 综合 |
    | nkp | 知识点个数 | 综合度 |
    | kp_median | 同知识点历史难度中位数 | 冷启动后收敛最快 |

    `stage` 与 `kp_median` 在拿不到信息时取中性值，不臆造。
    """
    stem = getattr(question, "stem", "") or ""
    stem_html = getattr(question, "stem_html", None)
    images = getattr(question, "images", None) or []
    kps = getattr(question, "knowledge_points", None) or []

    length = _clamp01(len(re.sub(r"\s+", "", stem)) / 80.0)
    math = _clamp01(count_formulas(stem, stem_html) / 6.0)
    subq = _clamp01(count_sub_questions(stem) / 3.0)
    img = 1.0 if images else 0.0

    hits = sum(1 for verb in COGNITIVE_VERBS if verb in stem)
    cog = _clamp01(hits / 3.0)

    nkp = _clamp01(len(kps) / 4.0)

    stage = 0.5
    if kp_stage is not None and kps:
        mine = _stage_of(question)
        deltas = []
        for kp in kps:
            other = kp_stage(kp)
            if mine is None or other is None:
                continue
            deltas.append(max(0, mine - other))
        if deltas:
            stage = _clamp01((sum(deltas) / len(deltas)) / 8.0)

    kp_median_value = 0.5
    if kp_median is not None and kps:
        medians = [m for m in (kp_median(kp) for kp in kps) if m is not None]
        if medians:
            avg = sum(medians) / len(medians)
            kp_median_value = _clamp01((avg - 1.0) / 4.0)

    return {
        "len": round(length, 4),
        "math": round(math, 4),
        "subq": round(subq, 4),
        "img": round(img, 4),
        "cog": round(cog, 4),
        "stage": round(stage, 4),
        "nkp": round(nkp, 4),
        "kp_median": round(kp_median_value, 4),
    }


def _stage_of(question) -> int | None:
    """题目自身学段的整数键。没写年级/学期时返回 None。"""
    from .scope import stage_key

    grade = getattr(question, "grade", None)
    semester = getattr(question, "semester", None)
    if grade is None or semester is None:
        return None
    return stage_key(grade, semester)


def default_weights() -> dict:
    """初始权重：等权。

    没有校准数据时，等权是唯一不带先验偏见的选法。`scripts/fit_difficulty.py`
    拟合之后会用 `Setting` 里的 `difficulty.weights` 覆盖它。
    """
    share = 1.0 / len(FEATURE_KEYS)
    return {key: share for key in FEATURE_KEYS}


def raw_score(features: dict, weights: dict | None = None) -> float:
    """加权求和。缺特征按 0.5（中性）算，不让缺项把分数拉低。"""
    if not features:
        return 0.0
    table = weights or default_weights()
    total = 0.0
    for key in FEATURE_KEYS:
        weight = float(table.get(key, 0.0))
        value = features.get(key)
        total += weight * (0.5 if value is None else float(value))
    return round(total, 6)


def percentile_rank(values: list[float], target: float) -> float:
    """`target` 在 `values` 里的百分位，取值 [0, 1]。

    用「严格小于的个数 + 相等的一半」做中点百分位：全同值时返回 0.5，
    而不是 0 或 1——一串完全相同的题不该被判成「全是最难」或「全是容易」。
    """
    if not values:
        return 0.5
    below = sum(1 for v in values if v < target)
    equal = sum(1 for v in values if v == target)
    return (below + equal / 2.0) / len(values)


def to_scale(percentile: float) -> int:
    """百分位映射到 1–5 档。

    ## 为什么不是简单的 `1 + floor(4 * pct)`

    中点百分位最高只能到 `(n - 0.5) / n`（n 是桶内题数）：桶里 30 题时
    最高是 0.983，`1 + floor(4 × 0.983) = 4`——**第 5 档永远取不到**。
    实测 103 道题映射完只剩 2/3/4 三档，1 与 5 全空。

    改为按**四个等分点**切分，并把两端各留一点位置：低于 1/8 给 1、
    高于 7/8 给 5。这样 1 与 5 在样本足够时都能出现，同时中间三档仍是
    主体——符合真实试卷「两头少、中间多」的形状。

    边界用开区间（`<`）而不是 `<=`，保证 pct=0 落入第 1 档、
    pct=1 落入第 5 档。
    """
    pct = 0.0 if percentile < 0 else (1.0 if percentile > 1 else percentile)
    if pct < 0.125:
        return 1
    if pct < 0.375:
        return 2
    if pct < 0.625:
        return 3
    if pct < 0.875:
        return 4
    return 5


def blend_with_prior(percentile: float, bucket_size: int) -> float:
    """桶内样本很少时做轻度收缩；样本够用就完全信实测。

    ## 收缩强度按桶大小分档

    实测同一份 103 题的真实库（数学：单选 45 / 填空 30 / 解答 28），
    扫描不同收缩强度 K 的结果：

        K=0   分布 {1:13, 2:25, 3:26, 4:24, 5:15}   ← 5 档齐全
        K=10  分布 {1:2, 2:33, 3:33, 4:33, 5:2}    ← 两端各只剩 2 题
        K=20  分布 {2:31, 3:41, 4:31}               ← 1 与 5 消失

    结论：**桶内 20 题以上时不该收缩**。百分位本身已经消掉了跨桶不可比，
    再往中间拉只会把真实的两端剪掉，最后所有题看起来都「中等」——那正是
    要修掉的毛病。

    只有桶极小（< 20 题）时才收缩，因为那时百分位确实是抽样噪声：
    3 道题会被硬摊成 1/3/5，那是假的分辨率。此时用
    `alpha = n / (n + K)`，n=10 时 alpha≈0.33，仍是「以不确认为主」。

    ## 为什么不再混题型先验

    先前试过 `alpha * pct + (1-alpha) * prior/5`。`prior/5` 是固定常数
    （解答题 0.76），桶内 20 余题时先验权重占 0.8 以上，结果所有题被拉向
    同一处，分布压扁成两档（实测只剩「2:1 / 3:74 / 4:28」）。

    题型之间的整体差异已由分桶消掉，不需要混第二次。
    """
    n = max(bucket_size, 0)
    if n >= MIN_BUCKET_FOR_FULL_CONFIDENCE:
        return round(percentile, 6)
    alpha = n / (n + SMALL_BUCKET_K) if n else 0.0
    return round(alpha * percentile + (1 - alpha) * 0.5, 6)


MIN_BUCKET_FOR_FULL_CONFIDENCE = 20

SMALL_BUCKET_K = 20.0


def rank_difficulty(session, question, weights: dict | None = None) -> dict:
    """算一道题的自动难度：返回含 `auto`（1–5）、`raw`、`features` 的字典。

    分桶依据 `(subject, q_type)`。桶内全部题的 raw 都要算一遍才能定位百分位
    ——这是本函数唯一的数据库开销，调用方应批量处理时复用同一个桶的列表。
    """
    from sqlalchemy import select

    from ..models import Question

    features = extract_features(
        question,
        kp_stage=_make_kp_stage(session),
        kp_median=_make_kp_median(session),
    )
    raw = raw_score(features, weights)

    bucket = list(session.scalars(select(Question).where(
        Question.subject == getattr(question, "subject", ""),
        Question.q_type == getattr(question, "q_type", ""),
    )).all())

    raws = []
    for row in bucket:
        if row.id == getattr(question, "id", None):
            raws.append(raw)
            continue
        other = extract_features(
            row,
            kp_stage=_make_kp_stage(session),
            kp_median=_make_kp_median(session),
        )
        raws.append(raw_score(other, weights))

    pct = percentile_rank(raws, raw)
    blended = blend_with_prior(pct, len(raws))
    auto = to_scale(blended)
    return {
        "auto": auto,
        "raw": raw,
        "percentile": round(pct, 4),
        "features": features,
        "bucket_size": len(raws),
    }


def recompute_all(session, weights: dict | None = None,
                  batch: int = 500) -> dict:
    """给库里的题批量算自动分，写进 `difficulty_auto` 与 `content.features`。

    ## 为什么先按桶收集再一次性算

    每道题的百分位都要拿**同桶全部题**的 raw 来定位。逐题各查一次桶等于
    O(n²) 次特征计算——实测 103 题尚可，几千题时会卡住。

    这里先把所有题算一遍 raw（O(n)），按桶分组，再逐题定位百分位。

    ## 返回

    `{"updated": n, "buckets": {名称: 题数}}`，供界面提示。
    """
    from sqlalchemy import select

    from ..models import Question

    rows = list(session.scalars(select(Question)).all())
    stage = _make_kp_stage(session)
    median = _make_kp_median(session)

    prepared = []
    buckets: dict[tuple, list[float]] = {}
    for q in rows:
        features = extract_features(q, kp_stage=stage, kp_median=median)
        raw = raw_score(features, weights)
        key = (q.subject, q.q_type)
        buckets.setdefault(key, []).append(raw)
        prepared.append((q, features, raw, key))

    updated = 0
    for q, features, raw, key in prepared:
        pct = percentile_rank(buckets[key], raw)
        blended = blend_with_prior(pct, len(buckets[key]))
        auto = float(to_scale(blended))
        q.difficulty_auto = auto

        content = dict(q.content or {}) if isinstance(q.content, dict) else {}
        content["features"] = features
        content["difficulty_raw"] = raw
        content["difficulty_percentile"] = round(pct, 4)
        q.content = content
        updated += 1

    return {
        "updated": updated,
        "buckets": {f"{k[0]}/{k[1]}": len(v) for k, v in buckets.items()},
    }


def record_label(session, question, human: int) -> None:
    """记一条人工难度校准（静默，不抛异常影响主流程）。

    为什么吞异常：这只是训练数据收集，写失败不该让「保存题目」失败。
    用户改难度的意图已经落库了，标签丢了可以以后再攒。
    """
    from ..models import DifficultyLabel

    try:
        content = question.content if isinstance(question.content, dict) else {}
        session.add(DifficultyLabel(
            question_id=question.id,
            auto=question.difficulty_auto,
            human=int(human),
            features=content.get("features"),
        ))
    except Exception:                                      # noqa: BLE001
        pass


def load_weights(session) -> dict | None:
    """读 `Setting` 里拟合好的权重；没有则返回 None（调用方用等权）。"""
    from ..models import Setting

    row = session.get(Setting, "difficulty.weights")
    if not row or not isinstance(row.value, dict):
        return None
    table = row.value.get("weights")
    if not isinstance(table, dict):
        return None
    if set(table) != set(FEATURE_KEYS):
        return None
    return {k: float(v) for k, v in table.items()}


def _make_kp_stage(session):
    """构造「知识点 → 首次学段键」的查询回调，整表一次性建索引后缓存。

    知识点本身不带学段信息，它归属的单元才带。同名知识点可能在多个学期
    出现（「数轴」七上、八下都有），取**最早**那次——那才是「这个知识点
    什么时候引入的」。
    """
    from sqlalchemy import select

    from ..models import Book, Unit
    from .scope import stage_key

    table: dict[str, int] = {}
    built = [False]

    def build() -> None:
        if built[0]:
            return
        built[0] = True
        rows = session.execute(
            select(Unit.knowledge_points, Book.grade, Book.semester)
            .join(Book, Unit.book_id == Book.id)
            .where(Book.role == "textbook")
        ).all()
        for kps, grade, semester in rows:
            key = stage_key(grade, semester)
            if key is None:
                continue
            for kp in (kps or []):
                name = str(kp).strip()
                if not name:
                    continue
                if name not in table or key < table[name]:
                    table[name] = key

    def lookup(kp: str) -> int | None:
        build()
        return table.get(str(kp).strip())

    return lookup


def _make_kp_median(session):
    """构造「知识点 → 历史难度中位数」的查询回调。

    取**人工/拆解端给的 `difficulty`** 作基准而不是自动分：自动分是要求
    出来的东西，用它当中位数会自我循环。
    """
    from sqlalchemy import select

    from ..models import Question

    table: dict[str, float] = {}
    built = [False]

    def build() -> None:
        if built[0]:
            return
        built[0] = True
        rows = session.execute(
            select(Question.knowledge_points, Question.difficulty)
        ).all()
        buckets: dict[str, list[int]] = {}
        for kps, level in rows:
            if level is None:
                continue
            for kp in (kps or []):
                name = str(kp).strip()
                if name:
                    buckets.setdefault(name, []).append(int(level))
        for name, values in buckets.items():
            values.sort()
            mid = len(values) // 2
            table[name] = (float(values[mid]) if len(values) % 2
                           else (values[mid - 1] + values[mid]) / 2.0)

    def lookup(kp: str) -> float | None:
        build()
        return table.get(str(kp).strip())

    return lookup
