"""答案的派生与回填。

权威答案存在 question_sources.answer（答案属于某份文档的答案册）。
questions.answer 是派生缓存，取「期次最新且答案非空」的来源值。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Question, QuestionSource


def _source_order_key(s: QuestionSource):
    """排序：文档期次最新的在前；期次相同时后导入的在前。"""
    return (s.doc_date or "", s.batch_id, s.id)


def derive_answer(session: Session, question: Question) -> bool:
    """重算 questions.answer / answer_status 派生字段。返回是否变化。

    规则：
    1. 取该题全部来源行
    2. 过滤 answer 非空者
    3. 按 doc_date 倒序取首条
    4. 无任何非空答案时 answer='' 、answer_status='missing'
    """
    sources = [s for s in question.sources if (s.answer or "").strip()]
    sources.sort(key=_source_order_key, reverse=True)

    old_answer = question.answer or ""
    old_status = question.answer_status or "missing"

    if not sources:
        question.answer = ""
        question.answer_status = "missing"
        question.answer_image = None
    else:
        top = sources[0]
        question.answer = top.answer or ""
        question.answer_image = top.answer_image
        # 任一来来源为 present 即 present；只有 ai_draft 时保持 ai_draft
        statuses = {s.answer_status or "missing" for s in sources}
        if "present" in statuses:
            question.answer_status = "present"
        elif "ai_draft" in statuses:
            question.answer_status = "ai_draft"
        else:
            question.answer_status = "missing"

    return (old_answer != question.answer) or (old_status != question.answer_status)


def apply_answer_to_source(session: Session, source: QuestionSource,
                           answer: str, answer_image: str | None = None,
                           answer_status: str | None = None) -> bool:
    """把答案写进指定来源行，然后重算派生字段。

    新值为空而旧值非空时不覆盖——核心流程是空白卷入、一月后补答案，
    重导一次空白卷不应抹掉已补答案。
    """
    new_answer = (answer or "").strip()
    old_answer = (source.answer or "").strip()
    if not new_answer and old_answer:
        return False

    changed = False
    if new_answer and (source.answer or "") != answer:
        source.answer = answer
        changed = True
    if answer_image:
        source.answer_image = answer_image
        changed = True
    if new_answer:
        new_status = answer_status or "present"
        if source.answer_status != new_status:
            source.answer_status = new_status
            changed = True

    if changed:
        derive_answer(session, source.question)
    return changed


def recalc_all(session: Session) -> int:
    """全库重算派生答案。用于迁移或批量回填后。"""
    n = 0
    for q in session.scalars(select(Question)).all():
        if derive_answer(session, q):
            n += 1
    return n
