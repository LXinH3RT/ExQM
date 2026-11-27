"""答案回填：纯文字清单解析、三级匹配、暂存区。

设计见 docs/数据模型与实施决策.md §5：
- L1 精确：按 (batch_id, question_no) 匹配，可直接自动落库
- L2 题干相似：仅产出候选，人工确认
- L3 人工绑定：用户从批次题目列表中选择

未匹配条目写入 answer_staging，保留原文，支持后续重匹配。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AnswerStaging, ImportBatch, Question, QuestionSource
from . import identity as id_svc

# 答案清单的常见形态
#   1.B 2.C          题号.答案，逐条
#   1-5 BACDA        题号区间 + 连续字母
#   1．B             全角点号
#   3. 解：…          题号后接解答
_ITEM_PATTERN = re.compile(
    r"(?:^|(?<=[\s；;，,。]))"
    r"(?:第\s*)?(\d{1,3})\s*(?:题)?\s*[.．、)）:：]\s*"
    r"([^\d]{0,4}?)"          # 可能的前缀（如 BC.）
    r"(.*?)(?=(?:(?:^|[\s；;，,。])(?:第\s*)?\d{1,3}\s*(?:题)?\s*[.．、)）:：])|$)",
    re.S,
)
_RANGE_PATTERN = re.compile(
    r"(?:^|[\s；;，,。])(\d{1,3})\s*[-—~至]\s*(\d{1,3})\s*[:：]?\s*([A-Za-z、，, ]{2,})"
)


@dataclass
class ParsedItem:
    question_no: str
    answer: str
    raw: str


def parse_answer_text(text: str) -> list[ParsedItem]:
    """把纯文字答案清单切成条目。失败条目原样保留在 raw 里。"""
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []

    items: list[ParsedItem] = []

    # 先处理「1-5 BACDA」这种区间写法
    consumed_spans: list[tuple[int, int]] = []
    for m in _RANGE_PATTERN.finditer(text):
        start, end, letters = int(m.group(1)), int(m.group(2)), m.group(3)
        seq = [c for c in letters if c.strip() and c not in "、，,"]
        if end < start or len(seq) != end - start + 1:
            continue
        for i, ch in enumerate(seq):
            items.append(ParsedItem(str(start + i), ch.strip(), m.group(0).strip()))
        consumed_spans.append((m.start(), m.end()))

    def _consumed(pos: int) -> bool:
        return any(s <= pos < e for s, e in consumed_spans)

    if consumed_spans:
        # 区间写法已覆盖的部分从原文中剔除后再逐条匹配
        masked = list(text)
        for s, e in consumed_spans:
            for i in range(s, e):
                masked[i] = " "
        text_for_items = "".join(masked)
    else:
        text_for_items = text

    for m in _ITEM_PATTERN.finditer(text_for_items):
        no = m.group(1)
        answer = (m.group(3) or "").strip()
        if not answer:
            continue
        if any(it.question_no == no for it in items):
            continue
        items.append(ParsedItem(no, answer, m.group(0).strip()))

    # 一条都没解析出来时，整段作为一个条目挂在题号 None 上（进暂存区）
    if not items and text:
        items.append(ParsedItem("", text, text))
    return items


# ------------------------------------------------------------ 匹配

@dataclass
class MatchCandidate:
    question_id: int
    source_id: int | None
    question_no: str | None
    batch_id: int | None
    stem: str
    level: str              # exact | order | similarity
    confidence: float
    need_review: bool


@dataclass
class MatchResult:
    index: int
    question_no: str
    answer: str
    raw: str
    candidates: list[MatchCandidate] = field(default_factory=list)

    @property
    def best(self) -> MatchCandidate | None:
        return self.candidates[0] if self.candidates else None

    @property
    def matched(self) -> bool:
        best = self.best
        return best is not None and not best.need_review


def _resolve_batch_ids(session: Session, *, batch_id: int | None,
                       book_id: int | None, book_title: str | None,
                       source_file: str | None) -> list[int]:
    if batch_id:
        return [batch_id]
    stmt = select(ImportBatch)
    if book_id:
        stmt = stmt.where(ImportBatch.book_id == book_id)
    if book_title:
        from ..models import Book

        sub = select(Book.id).where(Book.title == book_title)
        stmt = stmt.where(ImportBatch.book_id.in_(sub))
    if source_file:
        stmt = stmt.where(ImportBatch.source_file == source_file)
    return [b.id for b in session.scalars(stmt).all()]


def match_answers(session: Session, items: list[ParsedItem], *,
                  batch_id: int | None = None, book_id: int | None = None,
                  book_title: str | None = None,
                  source_file: str | None = None) -> list[MatchResult]:
    """对每条答案给出候选题目 + 置信度 + 匹配级别，不写库。"""
    batch_ids = _resolve_batch_ids(session, batch_id=batch_id, book_id=book_id,
                                   book_title=book_title, source_file=source_file)

    sources: list[QuestionSource] = []
    if batch_ids:
        sources = session.scalars(
            select(QuestionSource).where(QuestionSource.batch_id.in_(batch_ids))).all()

    by_no = {s.question_no: s for s in sources if s.question_no}
    results: list[MatchResult] = []

    for idx, item in enumerate(items):
        result = MatchResult(index=idx, question_no=item.question_no,
                             answer=item.answer, raw=item.raw)
        no = item.question_no.strip() if item.question_no else ""

        # L1 精确：题号命中，可自动落库
        hit = by_no.get(no) if no else None
        if hit is not None:
            result.candidates.append(MatchCandidate(
                question_id=hit.question_id, source_id=hit.id,
                question_no=hit.question_no, batch_id=hit.batch_id,
                stem=hit.question.stem if hit.question else "",
                level="exact", confidence=1.0, need_review=False))
        elif batch_ids:
            # L2 题干相似：用户可能贴了题目而非题号
            best = _best_similarity(session, sources, item.answer)
            if best is not None:
                result.candidates.append(best)
        results.append(result)
    return results


def _best_similarity(session: Session, sources: list[QuestionSource],
                     answer_text: str) -> MatchCandidate | None:
    """把答案文本当作题干去比对。仅用于用户误把题目贴进来的情况。"""
    if not answer_text or len(answer_text) < 8:
        return None
    best: MatchCandidate | None = None
    best_ratio = 0.0
    for s in sources:
        if s.question is None:
            continue
        ratio = id_svc.stems_similar(s.question.stem, answer_text)
        if ratio > best_ratio:
            best_ratio = ratio
            best = MatchCandidate(
                question_id=s.question_id, source_id=s.id,
                question_no=s.question_no, batch_id=s.batch_id,
                stem=s.question.stem, level="similarity",
                confidence=ratio, need_review=True)  # 相似度匹配一律要人工确认
    if best is None or best_ratio < 0.85:
        return None
    return best


def apply_matches(session: Session, results: list[MatchResult],
                  *, dry_run: bool = False) -> dict:
    """把已确认的匹配写入来源行。只处理 matched=True 的结果。"""
    from .answers import apply_answer_to_source

    applied, skipped, staged = [], [], []
    for r in results:
        best = r.best
        if best is None or best.need_review:
            staged.append(r)
            continue
        if dry_run:
            applied.append({"question_no": r.question_no, "source_id": best.source_id})
            continue
        src = session.get(QuestionSource, best.source_id) if best.source_id else None
        if src is None:
            staged.append(r)
            continue
        if apply_answer_to_source(session, src, r.answer):
            applied.append({"question_no": r.question_no, "source_id": src.id})
        else:
            skipped.append({"question_no": r.question_no, "reason": "答案未变化或规则阻止覆盖"})

    if staged and not dry_run:
        for r in staged:
            session.add(AnswerStaging(
                raw_text=r.raw,
                question_no=r.question_no or None,
                answer=r.answer,
                reason="未匹配到题目" if r.best is None else "匹配置信度不足，需人工确认",
                status="pending",
            ))
    return {
        "applied": applied,
        "skipped": skipped,
        "staged": [{"question_no": r.question_no, "answer": r.answer} for r in staged],
        "unmatched_count": len(staged),
    }


def rematch_staging(session: Session, *, batch_id: int | None = None) -> dict:
    """对暂存区里 pending 的条目重新跑一次匹配（补题后使用）。"""
    rows = session.scalars(select(AnswerStaging).where(
        AnswerStaging.status == "pending")).all()
    if not rows:
        return {"checked": 0, "matched": 0}
    items = [ParsedItem(r.question_no or "", r.answer or "", r.raw_text) for r in rows]
    results = match_answers(session, items, batch_id=batch_id)
    matched = 0
    for row, res in zip(rows, results):
        best = res.best
        if best is None or best.need_review:
            continue
        src = session.get(QuestionSource, best.source_id)
        if src is None:
            continue
        from .answers import apply_answer_to_source

        if apply_answer_to_source(session, src, res.answer):
            row.status = "matched"
            matched += 1
    return {"checked": len(rows), "matched": matched}
