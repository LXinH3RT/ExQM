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


def _usable_sources(question: Question) -> list[QuestionSource]:
    """可用于派生答案的来源行：必须是非废弃（unbound=0）且有非空答案。

    `unbound=1` 的行是「让出槽位的废弃行」：题号被改、或该题被判为换题后
    留下的历史行。它们的内容和答案都不再代表这道题，只保留作追溯。
    早先这里不过滤，能「碰巧正确」全靠 rowid 顺序上后写的行恰好是活的，
    那不是保证——一旦废弃行比活行更晚写入，读到的就是被作废的答案。

    ## 为什么「只有答案图」也算有答案

    早先只认非空的 `answer` 文字，于是**只传了答案图、没填文字**的题被
    判成 `missing`——用户明明传了图，界面上却说这题缺答案，那道题也就
    进不了组卷池（要求 `answer_status` 达标）。实测踩到。

    答案图本身就是一种答案：很多题的做法只有扫描图，没有文字。
    """
    return [s for s in question.sources
            if not s.unbound and ((s.answer or "").strip()
                                  or (s.answer_image or "").strip())]


def derive_answer(session: Session, question: Question) -> bool:
    """重算 questions.answer / answer_status 派生字段。返回是否变化。

    规则：
    1. 取该题**有效**（unbound=0）且 answer 非空的来源行
    2. 按 doc_date 倒序取首条，用它的答案与状态
    3. 无任何非空答案时 answer='' 、answer_status='missing'

    第 2 步用**同一条**来源行的答案和状态。早先的写法是「答案取 top、
    状态取全部来源的并集」，于是会出现「展示的是 2026 年那条 AI 草稿的
    答案，而状态显示 present（因为另一条旧行是 present）」——
    用户看到一段未核对的 AI 草稿，却被告诉它已确认。答案与它的
    可信度必须来自同一处，否则这个状态字段就没有意义。

    ## 不碰答案图

    `answer_image` / `answer_images` 属于**题级资产**，不跟着来源行走。
    早先这里会把 `top.answer_image` 写回题级，配合
    `_answer_images_of` 的合并规则，导致「删掉的图又出现」。

    答案图可以由多处产生（本地上传、从卷面裁切、拆解端自带），没有哪一条
    来源行能代表它的全部。让它随来源行派生，等于让「最近一次补答案」覆盖
    「人工精挑的图」。
    """
    sources = _usable_sources(question)
    sources.sort(key=_source_order_key, reverse=True)

    old_answer = question.answer or ""
    old_status = question.answer_status or "missing"

    if not sources:
        question.answer = ""
        question.answer_status = "missing"
    else:
        top = sources[0]
        question.answer = top.answer or ""
        question.answer_status = top.answer_status or "present"

    return (old_answer != question.answer) or (old_status != question.answer_status)


def apply_answer_to_source(session: Session, source: QuestionSource,
                           answer: str, answer_image: str | None = None,
                           answer_status: str | None = None) -> bool:
    """把答案写进指定来源行，然后重算派生字段。

    新答案为空而旧答案非空时不覆盖——核心流程是空白卷入、一月后补答案，
    重导一次空白卷不应抹掉已补答案。

    但**答案状态是独立字段，不受这条保护约束**：用户完全可能只改状态
    （把一段 AI 草稿标成已确认，或把误标的 present 改回 missing）。
    早先状态只在「新答案非空」时才写，于是「只传 answer_status」的请求
    静默无效——接口返回成功，库里什么都没变，用户会以为保存生效了。
    """
    new_answer = (answer or "").strip()
    old_answer = (source.answer or "").strip()
    if not new_answer and old_answer:
        changed = False
        if answer_status and source.answer_status != answer_status:
            source.answer_status = answer_status
            changed = True
        if changed:
            derive_answer(session, source.question)
        return changed

    changed = False
    if new_answer and (source.answer or "") != answer:
        source.answer = answer
        changed = True
    if answer_image:
        source.answer_image = answer_image
        changed = True
    if answer_status:
        if source.answer_status != answer_status:
            source.answer_status = answer_status
            changed = True
    elif new_answer:
        if source.answer_status != "present":
            source.answer_status = "present"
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
