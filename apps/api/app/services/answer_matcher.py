"""答案回填：纯文字清单解析、三级匹配、暂存区。

设计见 docs/数据模型与实施决策.md §5：
- L1 精确：按 (batch_id, question_no) 匹配，可直接自动落库
- L2 题干相似：仅产出候选，人工确认
- L3 人工绑定：用户从批次题目列表中选择

未匹配条目写入 answer_staging，保留原文，支持后续重匹配。
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AnswerStaging, ImportBatch, Question, QuestionSource
from . import identity as id_svc

_ITEM_PATTERN = re.compile(
    r"(?:^|(?<=[\s；;，,。]))"
    r"(?:第\s*)?(\d{1,3})\s*(?:题)?\s*[.．、)）:：]\s*"
    r"(.*?)(?=(?:(?:^|[\s；;，,。])(?:第\s*)?\d{1,3}\s*(?:题)?\s*[.．、:：])|$)",
    re.S,
)
_RANGE_PATTERN = re.compile(
    r"(?:^|(?<=[\s；;，,。]))(\d{1,3})\s*[-—~至]\s*(\d{1,3})\s*[:：]?\s*([A-Za-z、，, ]{2,})"
)
_SECTION_HEADER_LINE = re.compile(
    r"^[ \t]*(?:[一二三四五六七八九十]+|[（(][一二三四五六七八九十\d]{1,3}[)）])"
    r"[ \t]*[、.．]?[ \t]*[^\s\n]{0,20}?题"
    r"(?:[ \t]*[（(][^）)\n]{0,12}[）)])?[ \t]*$",
    re.M,
)
_SECTION_HEADER_INLINE = re.compile(
    r"(?:[一二三四五六七八九十]+|[（(][一二三四五六七八九十\d]{1,3}[)）])"
    r"[ \t]*[、.．][ \t]*[^\s，,；;。]{0,8}?题(?=[ \t])"
)
_SECTION_HEADER_TAIL = re.compile(
    r"(?:\n[ \t]*)?(?:[一二三四五六七八九十]+|[（(][一二三四五六七八九十\d]{1,3}[)）])"
    r"[ \t]*[、.．][ \t]*[^\s，,；;。]{0,8}?题[ \t]*[（(]?[^）)\n]{0,12}[）)]?[ \t]*$"
)
_PROSE_PUNCT = "。；：（）()「」『』"
_NORMALIZE = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ－～　",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz-~ ",
)
_MARKER_PATTERN = re.compile(r"^\s*[【\[（(]?\s*(?:参考)?答案\s*[】\]）)]?\s*[:：]?\s*")


@dataclass
class ParsedItem:
    question_no: str
    answer: str
    raw: str


def _normalize(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    return text.translate(_NORMALIZE)


def _clean_answer(value: str) -> str:
    """去掉「【答案】」之类的前缀与首尾空白，保留解答正文。"""
    value = _MARKER_PATTERN.sub("", (value or "").strip()).strip()
    return value.replace("\u2212", "-")


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    buf = list(text)
    for s, e in spans:
        for i in range(max(s, 0), min(e, len(buf))):
            buf[i] = " "
    return "".join(buf)


def _looks_like_answer_sheet(nos: list[str]) -> bool:
    """题号序列的基本合理性：连续递增，且从 1 附近起头或足够长。

    中途截取的行（如只贴了 11-14 这一段）只有在题号够多时才认，避免把
    解答正文里的数字当题号。
    """
    try:
        seq = [int(n) for n in nos]
    except (TypeError, ValueError):
        return False
    if not seq:
        return False
    if len(seq) == 1:
        return seq[0] <= 3
    consecutive = all(b - a == 1 for a, b in zip(seq, seq[1:]))
    if not consecutive:
        return False
    return seq[0] <= 3 or len(seq) >= 4


def _dedupe(items: list[ParsedItem]) -> list[ParsedItem]:
    seen: set[str] = set()
    out: list[ParsedItem] = []
    for it in items:
        key = it.question_no or it.raw
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def _parse_ranges(text: str) -> tuple[list[ParsedItem], list[tuple[int, int]]]:
    """「1-5 BACDA」这种区间写法，返回条目与被占据的原文区间。"""
    items: list[ParsedItem] = []
    spans: list[tuple[int, int]] = []
    for m in _RANGE_PATTERN.finditer(text):
        start, end, letters = int(m.group(1)), int(m.group(2)), m.group(3)
        seq = [c for c in letters if c.strip() and c not in "、，,"]
        if end < start or len(seq) != end - start + 1:
            continue
        for i, ch in enumerate(seq):
            items.append(ParsedItem(str(start + i), ch.strip(), m.group(0).strip()))
        spans.append((m.start(), m.end()))
    return items, spans


def _parse_line_pairs(text: str) -> list[ParsedItem]:
    """逐行解析「题号 答案」成对流，只认单行内部的对应关系。

    与整段扫描的区别：两行式表格的题号行与答案行会被分开处理，
    因此不会出现「把下一行的小节标题当成答案」或「跨行错位」的问题。
    """
    items: list[ParsedItem] = []
    lines = [ln for ln in text.split("\n") if ln.strip()]
    prev_nums: list[str] = []
    for line in lines:
        if any(p in line for p in _PROSE_PUNCT):
            prev_nums = []
            continue
        toks = re.findall(r"\d{1,3}|[^\s,，;；、|\t]+", line)
        if len(toks) < 2:
            continue

        def is_no(t: str) -> bool:
            return t.isdigit() and 1 <= int(t) <= 999

        def is_increasing_row(ts: list[str]) -> bool:
            return all(is_no(t) for t in ts) and \
                all(int(b) == int(a) + 1 for a, b in zip(ts, ts[1:]))

        if is_increasing_row(toks):
            prev_nums = toks
            continue
        if prev_nums and len(toks) == len(prev_nums) and not is_increasing_row(toks):
            for no, val in zip(prev_nums, toks):
                items.append(ParsedItem(no, _clean_answer(val), f"{no} {val}"))
            prev_nums = []
            continue
        prev_nums = []
        i = 0
        while i + 1 < len(toks):
            if is_no(toks[i]) and not is_no(toks[i + 1]) \
                    and len(toks[i + 1]) <= 40:
                items.append(ParsedItem(toks[i], _clean_answer(toks[i + 1]),
                                        f"{toks[i]} {toks[i + 1]}"))
                i += 2
                continue
            i += 1
    if not items:
        return []
    if not _looks_like_answer_sheet([it.question_no for it in items]):
        return []
    return _dedupe(items)


def _drop_section_header_tail(answer: str) -> str:
    """答案尾部可能粘着小节标题（跨行的「二、填空题」），切掉它。"""
    m = _SECTION_HEADER_TAIL.search(answer)
    if m:
        answer = answer[:m.start()]
    return answer.strip()


def _section_header_spans(text: str) -> list[tuple[int, int]]:
    """找出小节标题的位置。先认整行标题，再认行内的短标题。"""
    spans: list[tuple[int, int]] = []
    for line in _SECTION_HEADER_LINE.finditer(text):
        spans.append((line.start(), line.end()))
    for inline in _SECTION_HEADER_INLINE.finditer(text):
        if any(s <= inline.start() < e for s, e in spans):
            continue
        spans.append((inline.start(), inline.end()))
    return spans


def parse_answer_text(text: str) -> list[ParsedItem]:
    """把纯文字答案清单切成条目。失败条目原样保留在 raw 里。

    解析顺序（从确定到模糊，前序结果优先）：
    1. 屏蔽小节标题；
    2. 区间写法「1-5 BDACC」；
    3. 显式题号标记「1.B」「1．解：…」；
    4. 残余部分若是成对流（两行式/表格/分隔符分列）再补一次；
    5. 全没解析出来就把整段挂到空题号上，进暂存区而不丢原文。
    """
    text = _normalize(text).strip()
    if not text:
        return []

    items: list[ParsedItem] = []

    spans: list[tuple[int, int]] = _section_header_spans(text)
    working = _mask(text, spans)

    range_items, range_spans = _parse_ranges(working)
    items.extend(range_items)
    spans.extend(range_spans)
    working = _mask(working, range_spans)

    for m in _ITEM_PATTERN.finditer(working):
        no = m.group(1)
        answer = _clean_answer(m.group(2))
        answer = _drop_section_header_tail(answer)
        if not answer:
            continue
        items.append(ParsedItem(no, answer, m.group(0).strip()))
        spans.append((m.start(), m.end()))

    items = _dedupe(items)

    residual = _mask(text, spans)
    if residual.strip() and len(items) < 200:
        known = {it.question_no for it in items}
        for it in _parse_line_pairs(residual):
            if it.question_no not in known:
                items.append(it)
                known.add(it.question_no)

    if not items and text:
        items.append(ParsedItem("", text, text))
    items.sort(key=lambda it: (it.question_no == "", int(it.question_no or 0)))
    return items


@dataclass
class MatchCandidate:
    question_id: int
    source_id: int | None
    question_no: str | None
    batch_id: int | None
    stem: str
    level: str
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
    """对每条答案给出候选题目 + 置信度 + 匹配级别，不写库。

    ## 同题号跨批次必须暂存，不能自动落库

    早先 `by_no` 是 `{题号: 单个来源}`，多批次出现同一题号时**后者胜出**，
    然后被标成 `level="exact"`、`confidence=1.0`、`need_review=False`——
    于是自动写进库。而"第 3 题"在每份卷子里都存在，一旦用户按
    `book_title` 模糊指定批次，答案就会**静默写进错误的卷子**。

    现在按题号收集**全部**候选：唯一命中才自动落库；多于一个则全部列出、
    标 `ambiguous` / `need_review=True`，交由人工选择。宁可多一次点击，
    也不能让答案悄悄进错地方。
    """
    batch_ids = _resolve_batch_ids(session, batch_id=batch_id, book_id=book_id,
                                   book_title=book_title, source_file=source_file)

    sources: list[QuestionSource] = []
    if batch_ids:
        sources = session.scalars(
            select(QuestionSource).where(
                QuestionSource.batch_id.in_(batch_ids),
                QuestionSource.unbound == 0,
            )).all()

    by_no: dict[str, list[QuestionSource]] = defaultdict(list)
    for s in sources:
        if s.question_no:
            by_no[s.question_no.strip()].append(s)

    results: list[MatchResult] = []

    for idx, item in enumerate(items):
        result = MatchResult(index=idx, question_no=item.question_no,
                             answer=item.answer, raw=item.raw)
        no = item.question_no.strip() if item.question_no else ""

        hits = by_no.get(no) if no else None
        if hits and len(hits) == 1:
            hit = hits[0]
            result.candidates.append(MatchCandidate(
                question_id=hit.question_id, source_id=hit.id,
                question_no=hit.question_no, batch_id=hit.batch_id,
                stem=hit.question.stem if hit.question else "",
                level="exact", confidence=1.0, need_review=False))
        elif hits:
            for hit in hits:
                result.candidates.append(MatchCandidate(
                    question_id=hit.question_id, source_id=hit.id,
                    question_no=hit.question_no, batch_id=hit.batch_id,
                    stem=hit.question.stem if hit.question else "",
                    level="ambiguous", confidence=0.5, need_review=True))
        elif batch_ids:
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
                confidence=ratio, need_review=True)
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
