"""桌面端桥接：把库里的某个批次导出为 bundle，供 ZhiTi 等客户端回导。

为什么需要「导出」这一侧：
现有链路只解决「桌面端 → 服务端」（POST /api/ingest/import）。但桌面端在本地
编辑题目后（改题干、补答案、换题图）也需要把改动带回来，而它手里没有原始
bundle 了——原始 bundle 可能来自几个月前的一次投递。让桌面端自己拼 bundle
意味着两份 schema 实现，迟早漂移。因此导出这件事必须由服务端做：它持有数据
与 schema，能把「当前状态」重建成合法的 bundle。

设计约束：
1. 导出的 bundle 必须能被 import_bundle 原样吃回去（往返幂等）。测试里验证。
2. 只导出有来源行的题。没有来源行的题无法归属任何文档，出现在 bundle 里会
   在回导时被判为新题。
3. 图片导出为相对路径而非 data_url。bundle 文件通常落在 data/inbox/ 旁边，
   图在 data/library/ 下；给出相对路径让客户端自行取，避免把几十 MB 图片塞进
   JSON（base64 会再胀 33%）。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Book, ImportBatch, Question, QuestionSource
from . import roles as roles_svc


def _book_meta(book: Book) -> dict:
    meta = {
        "role": roles_svc.normalize_role(book.role),
        "subject": book.subject,
        "grade": book.grade,
        "semester": book.semester,
        "publisher": book.publisher,
        "edition_year": book.edition_year,
        "title": book.title,
        "source_file": book.source_file or "",
    }
    if book.doc_date:
        meta["doc_date"] = book.doc_date
    if book.description:
        meta["description"] = book.description
    return meta


def _question_payload(q: Question, source: QuestionSource) -> dict:
    """把库中的题还原成 bundle 里的 question 对象。

    刻意不导出 answer_status：它可由 answer 是否为空推断，导出了反而在
    「答案为空但状态是 ai_draft」这种不一致状态上产生歧义。
    """
    out: dict = {
        "stem": q.stem,
        "q_type": q.q_type,
        "difficulty": q.difficulty,
        "knowledge_points": list(q.knowledge_points or []),
        "content_format": q.content_format or "text",
        "status": q.status,
    }
    if q.stem_html:
        out["stem_html"] = q.stem_html
    if q.options:
        out["options"] = list(q.options)
    if q.content:
        out["content"] = q.content
    if q.analysis:
        out["analysis"] = q.analysis
    if source.question_no:
        out["question_no"] = source.question_no
    if source.source_page:
        out["source_page"] = source.source_page
    if source.seq_in_batch is not None:
        out["seq_in_batch"] = source.seq_in_batch
    if (source.answer or "").strip():
        out["answer"] = source.answer
    if source.answer_status:
        out["answer_status"] = source.answer_status
    if q.images:
        # 相对本 bundle 文件的路径；客户端按 source_file 定位 data/library
        out["images"] = [{"path": img.get("path"), **( {"caption": img["caption"]} if img.get("caption") else {})}
                         for img in q.images if isinstance(img, dict) and img.get("path")]
    if q.tags:
        out["tags"] = list(q.tags)
    if q.source_project:
        out["source_project"] = q.source_project
    if q.source_question_id:
        out["source_question_id"] = q.source_question_id
    return out


def export_batch(session: Session, batch_id: int) -> dict:
    """把一个批次导出为 question-bundle。"""
    batch = session.get(ImportBatch, batch_id)
    if batch is None:
        raise ValueError(f"批次 {batch_id} 不存在")
    book = session.get(Book, batch.book_id)
    if book is None:
        raise ValueError(f"批次 {batch_id} 关联的书册已不存在")

    rows = session.execute(
        select(QuestionSource, Question)
        .join(Question, QuestionSource.question_id == Question.id)
        .where(QuestionSource.batch_id == batch_id,
               QuestionSource.unbound == 0)
        .order_by(QuestionSource.seq_in_batch, QuestionSource.id)
    ).all()
    if not rows:
        raise ValueError(f"批次 {batch_id} 没有可导出的题目")

    questions = [_question_payload(q, src) for src, q in rows]

    data = {
        "schema_version": 1,
        "book": _book_meta(book),
        "questions": questions,
    }
    # 挂靠教材纲：回导时按同一本纲对纲，避免跨版本漂移
    from . import scope as scope_svc

    textbook = scope_svc.find_textbook(session, book.subject, book.grade, book.semester)
    if textbook is not None:
        data["source_textbook_title"] = textbook.title
    return data


def export_book(session: Session, book_id: int) -> dict:
    """把整本书的全部题目导出为一个 bundle（跨批次合并）。

    同一道题在多份文档出现时只导出一次，取期次最新的来源行——
    否则回导会因题号重复在多个槽位间打架。
    """
    book = session.get(Book, book_id)
    if book is None:
        raise ValueError(f"书册 {book_id} 不存在")

    batches = session.scalars(
        select(ImportBatch).where(ImportBatch.book_id == book_id)
        .order_by(ImportBatch.doc_date.desc(), ImportBatch.id.desc())).all()
    if not batches:
        raise ValueError(f"书册 {book_id} 还没有导入批次")

    seen: dict[int, dict] = {}
    for batch in batches:
        rows = session.execute(
            select(QuestionSource, Question)
            .join(Question, QuestionSource.question_id == Question.id)
            .where(QuestionSource.batch_id == batch.id, QuestionSource.unbound == 0)
            .order_by(QuestionSource.seq_in_batch, QuestionSource.id)).all()
        for src, q in rows:
            if q.id in seen:
                continue        # 已有更新的来源，跳过
            seen[q.id] = _question_payload(q, src)

    if not seen:
        raise ValueError(f"书册 {book_id} 没有可导出的题目")
    return {
        "schema_version": 1,
        "book": _book_meta(book),
        "questions": list(seen.values()),
    }
