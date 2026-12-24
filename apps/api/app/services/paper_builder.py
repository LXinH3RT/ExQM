"""组卷引擎：按『教材纲 + 所选单元 + 难度区间 + 题型配额』抽题，并按总分自动配分。

范围用**单元复选**而不是连续区间：真实教学中「这次考第 13、15、16 章，
跳过 14 章（那是下个月的内容）」是常态，区间表达不了。为兼容历史数据，
`unit_from`/`unit_to` 仍然保留——旧试卷里存的只有区间，读旧卷时按区间还原。
"""
from __future__ import annotations

import random
from collections import defaultdict

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import (
    Book, ImportBatch, Paper, PaperQuestion, Question, QuestionSource, Unit,
)
from . import paper_solver
from . import scope as scope_svc
from .qtypes import DEFAULT_SCORE_PER_TYPE, TYPE_ORDER
from .scope import session_units

ALLOW_AI_DRAFT_KEY = "compose.allow_ai_draft"
ALLOW_MISSING_ANSWER_KEY = "compose.allow_missing_answer"

MISSING_ANSWER_TEXT = "略"

__all__ = [
    "DEFAULT_SCORE_PER_TYPE", "TYPE_ORDER", "NotEnoughQuestions",
    "generate_paper", "replace_question", "_candidates", "_snapshot",
    "allowed_answer_statuses", "pool_stats", "MISSING_ANSWER_TEXT",
    "ALLOW_AI_DRAFT_KEY", "ALLOW_MISSING_ANSWER_KEY", "resolve_units",
    "unit_seqs",
]


class NotEnoughQuestions(Exception):
    pass


def _flag(session: Session, key: str, *, default: bool) -> bool:
    """读布尔开关。Setting 未写入时取默认值——默认值写在这里，不靠迁移预置。"""
    from ..models import Setting

    row = session.get(Setting, key)
    if row is None:
        return default
    return bool((row.value or {}).get("value", default))


def allowed_answer_statuses(session: Session) -> list[str]:
    """组卷可用的答案状态。

    默认三档全放行：`present` / `missing` / `ai_draft`。

    - `missing`：没有答案也算可用，答案区印「略」。
    - `ai_draft`：AI 生成的答案，**默认当可用答案用**。理由是不必因噎废食——
      AI 答案有错的可能，但「有答案可参考」通常比「印个略字」更有用，
      而错误可以在人工发现时再到题目页改。两个开关都保留，需要严格模式时
      把对应 Setting 写成 `{"value": false}` 即可回到旧行为。
    """
    out = []
    if _flag(session, ALLOW_MISSING_ANSWER_KEY, default=True):
        out.append("missing")
    if _flag(session, ALLOW_AI_DRAFT_KEY, default=True):
        out.append("ai_draft")
    out.append("present")
    return out


def resolve_units(all_units: list[Unit], cfg) -> list[Unit]:
    """把组卷请求的范围解析成单元列表。

    取值顺序：
    1. `unit_ids` —— 复选，允许不连续，这是现在的正常路径。
    2. `unit_from`~`unit_to` —— 连续区间，历史兼容。
    3. 都没给 —— 报错，不静默退化成「全册」：那会抽到学生还没学的章节。

    unit_ids 里若有不属于本册的 id 直接报错而不是忽略。忽略会让「我明明勾了
    第 15 章，卷子却没有一道 15 章的题」变成长时间查不出的怪现象。
    """
    if cfg.unit_ids:
        by_id = {u.id: u for u in all_units}
        unknown = [i for i in cfg.unit_ids if i not in by_id]
        if unknown:
            raise ValueError(
                f"所选单元 {unknown} 不属于该课本（该课本共 {len(all_units)} 个单元）")
        picked = {by_id[i] for i in cfg.unit_ids}
        return sorted(picked, key=lambda u: u.seq)

    unit_to = cfg.unit_to or cfg.unit_from
    picked = [u for u in all_units if cfg.unit_from <= u.seq <= unit_to]
    if not picked:
        raise ValueError(
            f"单元范围 {cfg.unit_from}~{unit_to} 不存在（该课本共 {len(all_units)} 个单元）")
    return picked


def _difficulty_range(cfg) -> tuple[int, int] | None:
    """组卷的难度区间。两端都不给表示不限难度。"""
    lo, hi = cfg.difficulty_min, cfg.difficulty_max
    if lo is None and hi is None:
        return None
    lo = lo if lo is not None else 1
    hi = hi if hi is not None else 5
    if lo > hi:
        lo, hi = hi, lo
    return lo, hi


def _snapshot(q: Question, unit_name: str | None, source_titles: list[str]) -> dict:
    return {
        "stem": q.stem,
        "stem_html": q.stem_html,
        "options": q.options,
        "answer": q.answer,
        "answer_status": q.answer_status,
        "answer_image": q.answer_image,
        "analysis": q.analysis,
        "q_type": q.q_type,
        "difficulty": q.difficulty,
        "knowledge_points": q.knowledge_points or [],
        "images": q.images or [],
        "source_book_title": "、".join(source_titles) if source_titles else "",
        "unit_name": unit_name,
    }


def _source_titles(session: Session, question_ids: list[int]) -> dict[int, list[str]]:
    """一次查出本卷所有题目的来源书名，避免逐题 N+1 查询。"""
    if not question_ids:
        return {}
    from ..models import ImportBatch, QuestionSource

    rows = session.execute(
        select(QuestionSource.question_id, Book.title)
        .join(ImportBatch, QuestionSource.batch_id == ImportBatch.id)
        .join(Book, ImportBatch.book_id == Book.id)
        .where(QuestionSource.question_id.in_(question_ids))
        .order_by(QuestionSource.doc_date.desc())
    ).all()
    out: dict[int, list[str]] = defaultdict(list)
    for qid, title in rows:
        if title and title not in out[qid]:
            out[qid].append(title)
    return out


def _difficulty_auto_column():
    """自动分列，缺失时回落到人工值。

    ## 为什么要有这个开关

    自动分（`difficulty_auto`）是特征算出来的推导量，`difficulty` 是拆解端
    与人工的判断。两者并存、可对比，但**默认仍用人工值**——自动分刚上线时
    没有校准样本，直接切过去等于拿用户当试验。

    用户在设置页把 `difficulty.use_auto` 打开后才改用它。`COALESCE` 是回落：
    还没重算过的题不能因为缺自动分就被排除在池外。
    """
    from sqlalchemy import func

    return func.coalesce(Question.difficulty_auto, Question.difficulty)


def _use_auto_difficulty(session: Session) -> bool:
    """设置页的 `difficulty.use_auto` 开关。默认关。"""
    from ..models import Setting

    row = session.get(Setting, "difficulty.use_auto")
    if not row or not isinstance(row.value, dict):
        return False
    return bool(row.value.get("enabled"))


def _candidates(session: Session, textbook: Book, unit_ids: list[int],
                include_extension: bool, difficulty: tuple[int, int] | None = None,
                ) -> dict[str, list[Question]]:
    """可选池：已确认 + 答案状态达标 + 范围/科目匹配 + 难度达标 + 非疑似超纲。

    学段维度取自 questions 自身（冗余字段），不再 join books——
    一道题可能出现在多份文档里，其学段由题目自身决定。

    ## 学期放宽（不是 bug 修复，是弥补去重规则的后遗症）

    `uq_question_content` 是 `(subject, grade, content_hash)`，**不含
    semester**，而哈希输入也不含它。于是同一道题在七上与七下出现会被并成
    一条记录——另一个学期就永久抽不到。

    直接改唯一约束会破坏既有数据，代价太大。这里改查询：题目自身学期匹配
    **或** 它在该学期留下过来源行，就认为可用。

    来源行天然记录了真实出现位置（`import_batches.doc_date` / `book.semester`），
    比冗余字段更可信。这样「同一题两次出现、教学定位不同」也不丢。

    ## 单元范围只认 `unit_id`

    早先的判据是 `q.unit_id in units or 知识点 ⊆ 所选单元的并集`。取并集
    等于把「知识点恰好都落在所勾章节里」当成入选条件，于是只勾第 13 章时，
    一道 `unit_id=16`（学生还没学）的题照样进池——**这是可证的漏口**。

    现在只认 `unit_id`，语义更诚实：题挂在第 16 章，就不该因为标签是
    13 章的知识点而进池。知识点不再参与进池判定，只用于卷面说明。

    代价是「跨章题」不再自动入选。那种题正解是人工 `scope_override`
    显式放行，而不是靠知识点标签蒙进去。实测当前库没有这类题
    （`unit_id` 与知识点一致），所以行为无变化。
    """
    units = {u.id: u for u in session.scalars(
        select(Unit).where(Unit.id.in_(unit_ids))).all()}

    same_semester_source = (
        select(QuestionSource.question_id)
        .join(ImportBatch, QuestionSource.batch_id == ImportBatch.id)
        .join(Book, ImportBatch.book_id == Book.id)
        .where(Book.semester == textbook.semester,
               Book.subject == textbook.subject,
               Book.grade == textbook.grade)
        .scalar_subquery())

    allowed = ["ok", "extension"] if include_extension else ["ok"]

    stmt = select(Question).where(
        Question.status == "confirmed",
        Question.answer_status.in_(allowed_answer_statuses(session)),
        Question.subject == textbook.subject,
        Question.grade == textbook.grade,
        or_(Question.semester == textbook.semester,
            Question.id.in_(same_semester_source)),
    )
    if difficulty:
        column = (_difficulty_auto_column() if _use_auto_difficulty(session)
                  else Question.difficulty)
        stmt = stmt.where(column >= difficulty[0],
                          column <= difficulty[1])

    pool: dict[str, list[Question]] = defaultdict(list)
    for q in session.scalars(stmt).all():
        status, admitted = scope_svc.effective_scope(
            q.scope_computed, q.scope_override, q.scope_status)
        if not admitted:
            continue
        if status == scope_svc.EXTENSION and not include_extension:
            continue
        if q.unit_id not in units:
            continue
        pool[q.q_type].append(q)
    return pool


def pool_stats(session: Session, textbook: Book, unit_ids: list[int],
               include_extension: bool = False,
               difficulty: tuple[int, int] | None = None) -> dict[str, int]:
    """各题型可用题量。与 _candidates 同源，避免「显示的可用量」与实际能抽到的对不上。"""
    pool = _candidates(session, textbook, unit_ids, include_extension, difficulty)
    return {t: len(pool.get(t, [])) for t in TYPE_ORDER}


def _pick(group: list[Question], n: int, rng: random.Random,
          used_stems: set[str] | None = None) -> list[Question]:
    """知识点覆盖优先的随机抽取；尽量不让同一张卷出现重复题干。"""
    if used_stems is None:
        used_stems = set()
    if n >= len(group):
        chosen_all = [q for q in group if q.stem not in used_stems] or list(group)
        used_stems.update(q.stem for q in chosen_all)
        return chosen_all
    chosen: list[Question] = []
    seen_kp: set[str] = set()
    fresh = [q for q in group if q.stem not in used_stems]
    rest = fresh if len(fresh) >= n else list(group)
    while rest and len(chosen) < n:
        rng.shuffle(rest)
        rest.sort(key=lambda q: -len(set(q.knowledge_points or []) - seen_kp))
        pick = rest.pop(0)
        chosen.append(pick)
        used_stems.add(pick.stem)
        seen_kp.update(pick.knowledge_points or [])
    return chosen


def _assign_scores(items: list[tuple[str, float]], total: float,
                   per_type_score: dict[str, float]) -> list[float]:
    """按题型基准分配总分，同题型内每题相等，精确到 0.5 分。

    ## 早先的实现会把差额全推给末尾题（实测）

    原写法：`factor = total / sum(scores)` 整体缩放，再用
    `floors[i % n] += step` 从前往后轮流抹平差额。真实库 paper 1 实测：

        第 1-6 题 单选题 6.0/5.5  第 7-10 题 填空题 5.5
        第 11 题  填空题 22.0 分   ← 一道填空题 22 分
        第 12 题  解答题 22.0 分

    根因是「轮流 +0.5」在差额为正时把分给到前几题、为负时从后往前吃，
    而整体缩放让基准分本身已经不是整数档。这不是取舍，是可复现的缺陷。

    ## 改用最大余数法（Hamilton）

    1. 以 0.5 分为一个配额单位，总量 `units = total / 0.5`；
    2. 每种题型的理想配额 `quota_t = 该题型基准分之和 / 基准总分 * units`；
    3. 先取整数部分，余下的单元按小数部分从大到小分配；
    4. 题型内部按题数均分，除不尽的余数再来一轮，同样从多到少。

    这样同题型的题分值一致（老师按题型给分是常态），且总和精确等于
    `total`、每项都 > 0。

    ## 两个零头取舍

    **题型间**按「离理想值还差多少」分配：每种题型内部必须能整除，否则
    同题型会出现两种分值，所以先按可整除档取整。

    **最后几个单元**按「题数少的题型优先」补，让内部差异落到尽量少的题上——
    题数为 1 的题型吃掉零头完全不产生差异，题数多的题型则会被摊薄。
    若按「离理想值最远」补，零头会落到题数最多的题型上，方向正好相反。
    """
    if not items:
        return []

    units = int(round(total / 0.5))
    if units < len(items):
        raise ValueError(
            f"总分 {total:g} 分不足以让 {len(items)} 道题每题至少 0.5 分。"
            f"请提高总分或减少题量。")

    base = [per_type_score.get(t, DEFAULT_SCORE_PER_TYPE.get(t, 2))
            for t, _ in items]

    by_type: dict[str, list[int]] = defaultdict(list)
    for idx, (qtype, _stem) in enumerate(items):
        by_type[qtype].append(idx)
    type_base = {t: sum(base[i] for i in idxs) for t, idxs in by_type.items()}

    base_total = sum(type_base.values()) or 1.0
    ideal = {t: type_base[t] / base_total * units for t in type_base}

    alloc: dict[str, int] = {}
    for t, idxs in by_type.items():
        count = len(idxs)
        target = int(ideal[t])
        alloc[t] = max(count, (target // count) * count)

    remain = units - sum(alloc.values())
    while remain > 0:
        progressed = False
        for t, idxs in sorted(by_type.items(),
                              key=lambda kv: -(ideal[kv[0]] - alloc[kv[0]])):
            need = len(idxs)
            if remain >= need and ideal[t] - alloc[t] > 0:
                alloc[t] += need
                remain -= need
                progressed = True
                if remain <= 0:
                    break
        if not progressed:
            break

    if remain > 0:
        for t, idxs in sorted(by_type.items(),
                              key=lambda kv: (len(kv[1]),
                                              -(ideal[kv[0]] - alloc[kv[0]]))):
            if remain <= 0:
                break
            alloc[t] += 1
            remain -= 1

    scores = [0.0] * len(items)
    for qtype, idxs in by_type.items():
        share = alloc[qtype]
        count = len(idxs)
        each, extra = divmod(share, count)
        for pos, i in enumerate(idxs):
            scores[i] = (each + (1 if pos < extra else 0)) * 0.5

    if not scores or min(scores) <= 0:
        raise ValueError(
            f"配分结果存在不超过 0 分的题目（总分 {total:g}）。请提高总分。")
    return scores


def generate_paper(session: Session, cfg) -> Paper:
    textbook = session.get(Book, cfg.textbook_id)
    if textbook is None or textbook.role != "textbook":
        raise ValueError("textbook_id 必须指向一册课本（role=textbook）")

    all_units = session_units(textbook)
    if not all_units:
        raise ValueError("该课本还没有单元目录，请先做目录级拆解")
    units = resolve_units(all_units, cfg)
    unit_ids = [u.id for u in units]
    seqs = sorted(u.seq for u in units)
    diff = _difficulty_range(cfg)

    pool = _candidates(session, textbook, unit_ids, cfg.include_extension, diff)

    unknown = sorted(k for k, v in (cfg.counts or {}).items()
                     if v and v > 0 and k not in TYPE_ORDER)
    if unknown:
        raise ValueError(
            "题型配额里有已废弃的题型：" + "、".join(unknown)
            + f"。题型只有四类：{'、'.join(TYPE_ORDER)}"
            + "（卷面上的旧写法在入库时已被折叠，配额也要用四类名）")

    rng = random.Random(cfg.seed)
    targets = {t: cfg.counts.get(t, 0) for t in TYPE_ORDER
               if cfg.counts.get(t, 0) > 0}

    for qtype, items_in_pool in pool.items():
        for q in items_in_pool:
            q._source_title = "" if not q.sources else (
                q.sources[0].batch.book.title
                if q.sources[0].batch and q.sources[0].batch.book else "")

    required_kps = list(getattr(cfg, "kp_targets", None) or [])
    require_coverage = bool(getattr(cfg, "require_kp_coverage", False))
    raw_dist = dict(getattr(cfg, "difficulty_distribution", None) or {})
    dist = {int(k): int(v) for k, v in raw_dist.items() if int(v) > 0}
    total_want = sum(targets.values())
    if dist and sum(dist.values()) != total_want:
        raise ValueError(
            f"difficulty_distribution 合计 {sum(dist.values())} 题，"
            f"与题型配额总数 {total_want} 题不一致。请让两边的题数相等。")
    target_level = (sum(diff) / 2.0) if diff else 3.0

    picked: list[Question] = []
    shortage: list[str] = []
    shortage_detail: dict[str, dict[str, int]] = {}
    try:
        solved = paper_solver.solve(
            pool, targets, rng=rng, target_difficulty=target_level,
            required_kps=required_kps or None,
            allow_short=bool(getattr(cfg, "allow_short", False)),
            distribution=dist or None)
    except paper_solver.NotEnoughQuestions as exc:
        shortage_detail = exc.shortage
        shortage = [
            f"{t} 需 {v['want']} 题，仅有 {v['got']} 题"
            for t, v in exc.shortage.items()]
        if not getattr(cfg, "allow_short", False):
            raise ValueError("；".join(shortage)) from exc
        solved = {t: [] for t in targets}

    for q_type in TYPE_ORDER:
        picked.extend(solved.get(q_type, []))

    if required_kps:
        gaps = paper_solver.coverage_gaps(picked, required_kps)
        if gaps:
            shortage.append("这些知识点没有可用题目，无法覆盖："
                            + "、".join(gaps))
            if require_coverage:
                raise ValueError("；".join(shortage))

    unit_names = {u.id: u.name for u in all_units}
    type_seq = {t: i for i, t in enumerate(TYPE_ORDER)}
    picked.sort(key=lambda q: (type_seq.get(q.q_type, 99), q.id))

    items = [(q.q_type, 0) for q in picked]
    scores = _assign_scores(items, cfg.total_score, cfg.per_type_score or {})
    titles = _source_titles(session, [q.id for q in picked])

    paper = Paper(
        title=cfg.title or _default_title(textbook, units),
        textbook_id=textbook.id,
        subject=textbook.subject, grade=textbook.grade, semester=textbook.semester,
        unit_from=seqs[0] if seqs else None, unit_to=seqs[-1] if seqs else None,
        unit_ids=unit_ids,
        total_score=cfg.total_score, duration_minutes=cfg.duration_minutes,
        include_extension=cfg.include_extension,
        config={"counts": cfg.counts, "seed": cfg.seed,
                "shortage": shortage, "per_type_score": cfg.per_type_score or {},
                "shortage_detail": shortage_detail,
                "kp_targets": required_kps,
                "require_kp_coverage": require_coverage,
                "difficulty_distribution": dist or None,
                "unit_seqs": seqs,
                "difficulty_min": diff[0] if diff else None,
                "difficulty_max": diff[1] if diff else None},
    )
    session.add(paper)
    session.flush()
    for i, (q, score) in enumerate(zip(picked, scores), start=1):
        session.add(PaperQuestion(
            paper_id=paper.id, question_id=q.id, seq=i, score=score,
            snapshot=_snapshot(q, unit_names.get(q.unit_id), titles.get(q.id, [])),
        ))
    session.flush()
    paper.config = {**(paper.config or {}), "shortage": shortage}
    return paper


def unit_seqs(paper: Paper) -> list[int]:
    """试卷的章号范围。新卷取 config.unit_seqs，旧卷按 from~to 还原。"""
    seqs = (paper.config or {}).get("unit_seqs")
    if seqs:
        return list(seqs)
    if paper.unit_from and paper.unit_to:
        return list(range(paper.unit_from, paper.unit_to + 1))
    return []


def _range_text(seqs: list[int], unit_word: str) -> str:
    """把章号列表压成人类可读的短串：`13、15~17`。"""
    if not seqs:
        return ""
    runs: list[tuple[int, int]] = []
    start = prev = seqs[0]
    for s in seqs[1:]:
        if s == prev + 1:
            prev = s
            continue
        runs.append((start, prev))
        start = prev = s
    runs.append((start, prev))

    parts = []
    for a, b in runs:
        if a == b:
            parts.append(f"第{a}{unit_word}")
        else:
            parts.append(f"第{a}~{b}{unit_word}")
    return "、".join(parts)


def _default_title(textbook: Book, units: list[Unit]) -> str:
    """自动卷名。

    小学按「单元」，中学按「章」——人教版初中数学的章号是跨学期连续编号的
    （八年级上册从第十三章开始），写成「第13~18单元」不符合师生习惯。
    """
    unit_word = "章" if textbook.grade >= 7 else "单元"
    span = _range_text(sorted(u.seq for u in units), unit_word) or "全册"
    return f"{textbook.grade}年级{textbook.subject}{textbook.semester} {span}阶段自测卷"


def replace_question(session: Session, paper: Paper, paper_question_id: int) -> PaperQuestion | None:
    """把卷中一题换成同题型、同范围、未用过的新题。返回替换后的新条目。"""
    item = session.get(PaperQuestion, paper_question_id)
    if item is None or item.paper_id != paper.id:
        raise ValueError("paper_question 不属于这张卷")
    old = session.get(Question, item.question_id) if item.question_id else None
    q_type = (old.q_type if old else item.snapshot.get("q_type")) or "解答题"

    cfg_diff = (paper.config or {})
    dmin, dmax = cfg_diff.get("difficulty_min"), cfg_diff.get("difficulty_max")
    diff = (dmin, dmax) if (dmin is not None and dmax is not None) else None

    pool = _candidates(session, session.get(Book, paper.textbook_id),
                       paper.unit_ids, paper.include_extension, diff)
    used = {i.question_id for i in paper.items}
    cands = [q for q in pool.get(q_type, []) if q.id not in used]
    if not cands:
        return None
    if old:
        cands.sort(key=lambda q: (abs(q.difficulty - old.difficulty), q.id))
    best_diff = cands[0].difficulty
    cands = [q for q in cands if q.difficulty == best_diff]
    unit_names = {u.id: u.name for b in [session.get(Book, paper.textbook_id)]
                  for u in session_units(b)}
    q = random.choice(cands)
    titles = _source_titles(session, [q.id])
    new_item = PaperQuestion(
        paper_id=paper.id, question_id=q.id, seq=item.seq, score=item.score,
        snapshot=_snapshot(q, unit_names.get(q.unit_id), titles.get(q.id, [])),
    )
    session.delete(item)
    session.flush()
    session.add(new_item)
    session.flush()
    return new_item
