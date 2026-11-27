"""组卷引擎：按『教材纲 + 单元范围 + 题型配额』从已确认题库抽题，并按总分自动配分。"""
from __future__ import annotations

import random
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Book, Paper, PaperQuestion, Question, Unit
from .qtypes import DEFAULT_SCORE_PER_TYPE, TYPE_ORDER
from .scope import session_units

# 组卷池的答案状态口径：由 Setting 表控制，默认排除 missing 与 ai_draft
ALLOW_AI_DRAFT_KEY = "compose.allow_ai_draft"

__all__ = [
    "DEFAULT_SCORE_PER_TYPE", "TYPE_ORDER", "NotEnoughQuestions",
    "generate_paper", "replace_question", "_candidates", "_snapshot",
    "allowed_answer_statuses", "pool_stats",
]


class NotEnoughQuestions(Exception):
    pass


def allowed_answer_statuses(session: Session) -> list[str]:
    """组卷可用的答案状态。默认只有 present；开关打开后放行 ai_draft。"""
    from ..models import Setting

    row = session.get(Setting, ALLOW_AI_DRAFT_KEY)
    allow_draft = bool(row and (row.value or {}).get("value"))
    return ["present", "ai_draft"] if allow_draft else ["present"]


def _snapshot(q: Question, unit_name: str | None, source_titles: list[str]) -> dict:
    return {
        "stem": q.stem,
        "stem_html": q.stem_html,          # PDF 渲染公式用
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


def _candidates(session: Session, textbook: Book, unit_ids: list[int],
                include_extension: bool) -> dict[str, list[Question]]:
    """可选池：已确认 + 有答案 + 范围/科目匹配 + 非疑似超纲。

    学段维度取自 questions 自身（冗余字段），不再 join books——
    一道题可能出现在多份文档里，其学段由题目自身决定。
    """
    units = {u.id: u for u in session.scalars(
        select(Unit).where(Unit.id.in_(unit_ids))).all()}
    kp_scope: set[str] = set()
    for u in units.values():
        kp_scope.update(u.knowledge_points or [])

    stmt = select(Question).where(
        Question.status == "confirmed",
        Question.answer_status.in_(allowed_answer_statuses(session)),
        Question.scope_status.in_(["ok", "extension"] if include_extension else ["ok"]),
        Question.subject == textbook.subject,
        Question.grade == textbook.grade,
        Question.semester == textbook.semester,
    )

    pool: dict[str, list[Question]] = defaultdict(list)
    for q in session.scalars(stmt).all():
        kps = set(q.knowledge_points or [])
        in_units = q.unit_id in units
        in_scope = kps and kps.issubset(kp_scope)
        if not (in_units or in_scope):
            continue
        if q.scope_status == "extension" and q.unit_id not in units:
            continue  # 提优题只在明确属于所选单元时可用
        pool[q.q_type].append(q)
    return pool


def pool_stats(session: Session, textbook: Book, unit_ids: list[int],
               include_extension: bool = False) -> dict[str, int]:
    """各题型可用题量。与 _candidates 同源，避免「显示的可用量」与实际能抽到的对不上。"""
    pool = _candidates(session, textbook, unit_ids, include_extension)
    return {t: len(v) for t, v in pool.items()}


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
    """按题型默认分值配分，再把总和精确调整到 total（0.5 分步进）。"""
    scores = [per_type_score.get(t, DEFAULT_SCORE_PER_TYPE.get(t, 2)) for t, _ in items]
    if not scores:
        return []
    factor = total / sum(scores)
    floors = [round(s * factor * 2) / 2 for s in scores]  # 按 0.5 分取整，符合小学卷习惯
    diff = round((total - sum(floors)) * 2)
    step = 0.5 if diff >= 0 else -0.5
    i = 0
    n = len(floors)
    while diff != 0 and n:
        floors[i % n] += step
        diff -= 1 if diff > 0 else -1
        i += 1
    return floors


def generate_paper(session: Session, cfg) -> Paper:
    textbook = session.get(Book, cfg.textbook_id)
    if textbook is None or textbook.role != "textbook":
        raise ValueError("textbook_id 必须指向一册课本（role=textbook）")

    all_units = session_units(textbook)
    if not all_units:
        raise ValueError("该课本还没有单元目录，请先做目录级拆解")
    unit_to = cfg.unit_to or cfg.unit_from
    unit_ids = [u.id for u in all_units if cfg.unit_from <= u.seq <= unit_to]
    if not unit_ids:
        raise ValueError(f"单元范围 {cfg.unit_from}~{unit_to} 不存在（该课本共 {len(all_units)} 个单元）")

    pool = _candidates(session, textbook, unit_ids, cfg.include_extension)
    rng = random.Random(cfg.seed)
    picked: list[Question] = []
    shortage: list[str] = []
    used_stems: set[str] = set()
    for q_type in TYPE_ORDER:
        want = cfg.counts.get(q_type, 0)
        if want <= 0:
            continue
        got = _pick(pool.get(q_type, []), want, rng, used_stems)
        if len(got) < want:
            shortage.append(f"{q_type} 需 {want} 题，仅有 {len(got)} 题")
        picked.extend(got)
    if cfg.counts and not picked:
        raise NotEnoughQuestions("按当前配额没有抽到任何题：" + "；".join(shortage))

    unit_names = {u.id: u.name for u in all_units}
    type_seq = {t: i for i, t in enumerate(TYPE_ORDER)}
    picked.sort(key=lambda q: (type_seq.get(q.q_type, 99), q.id))

    items = [(q.q_type, 0) for q in picked]
    scores = _assign_scores(items, cfg.total_score, cfg.per_type_score or {})
    titles = _source_titles(session, [q.id for q in picked])

    paper = Paper(
        title=cfg.title or _default_title(textbook, cfg),
        textbook_id=textbook.id,
        subject=textbook.subject, grade=textbook.grade, semester=textbook.semester,
        unit_from=cfg.unit_from, unit_to=unit_to, unit_ids=unit_ids,
        total_score=cfg.total_score, duration_minutes=cfg.duration_minutes,
        include_extension=cfg.include_extension,
        config={"counts": cfg.counts, "seed": cfg.seed,
                "shortage": shortage, "per_type_score": cfg.per_type_score or {}},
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


def _default_title(textbook: Book, cfg) -> str:
    """自动卷名。

    小学按「单元」，中学按「章」——人教版初中数学的章号是跨学期连续编号的
    （八年级上册从第十三章开始），写成「第13~18单元」不符合师生习惯。
    """
    unit_word = "章" if textbook.grade >= 7 else "单元"
    if cfg.unit_to and cfg.unit_to != cfg.unit_from:
        span = f"第{cfg.unit_from}~{cfg.unit_to}{unit_word}"
    else:
        span = f"第{cfg.unit_from}{unit_word}"
    return f"{textbook.grade}年级{textbook.subject}{textbook.semester} {span}阶段自测卷"


def replace_question(session: Session, paper: Paper, paper_question_id: int) -> PaperQuestion | None:
    """把卷中一题换成同题型、同范围、未用过的新题。返回替换后的新条目。"""
    item = session.get(PaperQuestion, paper_question_id)
    if item is None or item.paper_id != paper.id:
        raise ValueError("paper_question 不属于这张卷")
    old = session.get(Question, item.question_id) if item.question_id else None
    q_type = (old.q_type if old else item.snapshot.get("q_type")) or "其他"

    pool = _candidates(session, session.get(Book, paper.textbook_id),
                       paper.unit_ids, paper.include_extension)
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
