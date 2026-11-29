"""题库导出：把库里的一个批次或整本书导出为 bundle，供**另一台电脑**导入。

为什么需要「导出」这一侧：
本系统的使用方式是「每台电脑各跑一份、题库各存本地」。跨机共享题库没有、
也不该有网络通道，只能靠文件：一台导出 bundle，拷到另一台再导入。

设计约束：
1. 导出的 bundle 必须能被 import_bundle 原样吃回去（往返幂等）。测试里验证。
2. 只导出有来源行的题。没有来源行的题无法归属任何文档，出现在 bundle 里会
   在回导时被判为新题。
3. **题图必须内嵌成 data_url**。这一条是跨机能用的前提：

   早先这里导出的是 `{"path": "images/书名/哈希.png"}`，并按
   「相对 data/library」来理解它。但导入端 `_resolve_source_image` 把
   `path` 解析成**相对 bundle 文件所在目录**。在同一个库上往返时，
   `source_dir` 下恰好没有这个相对路径，于是导出再导入直接报
   「在导入目录内不存在」——跨机时更不可能对，因为目标机连
   `data/library` 里都还没有这些文件。

   内嵌成 data_url 之后，bundle 是自包含的：单个 JSON 拷过去就能完整导入，
   不需要额外打包图片目录，也不需要两台机器的目录结构一致。
   代价是 base64 让图片涨 33%；实测整个图库 94 张共 4.4 MB，
   最坏一份整本导出也就几 MB，远低于 50 MB 的导入上限。
"""
from __future__ import annotations

import base64
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import LIBRARY_DIR, MAX_IMAGE_BYTES
from ..models import Book, ImportBatch, Question, QuestionSource
from . import roles as roles_svc

log = logging.getLogger("exqm.bridge")

# 导出时内嵌图片用的 MIME。只放位图，与导入端 `_MIME_TO_EXT` 的白名单一致：
# 这两种表必须能对上，否则「导出得出来、导不回去」。
_EXT_TO_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


def _image_data_url(rel_path: str, warnings: list[str]) -> str | None:
    """把图库里的相对路径读成 data URL。读不出来返回 None 并记一条警告。

    不抛异常：一张图缺失不该让整本书导不出去。但也绝不静默丢弃——
    题图丢失是静默失败，事后极难发现，所以一定要在返回值里说清楚。
    """
    p = Path(rel_path)
    suffix = p.suffix.lstrip(".").lower()
    mime = _EXT_TO_MIME.get(suffix)
    if mime is None:
        warnings.append(f"题图 {rel_path} 的格式 {suffix or '(无扩展名)'} 不受支持，已跳过")
        return None

    full = LIBRARY_DIR / p
    try:
        if not full.is_file():
            warnings.append(f"题图 {rel_path} 在图库中不存在，已跳过")
            return None
        size = full.stat().st_size
        if size > MAX_IMAGE_BYTES:
            warnings.append(
                f"题图 {rel_path} 有 {size / 1024 / 1024:.1f} MB，"
                f"超过导入端单图上限 {MAX_IMAGE_BYTES // 1024 // 1024} MB，已跳过")
            return None
        raw = full.read_bytes()
    except OSError as e:
        warnings.append(f"题图 {rel_path} 读取失败（{e}），已跳过")
        return None
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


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


def _question_payload(q: Question, source: QuestionSource,
                      warnings: list[str]) -> dict:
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

    # 题图内嵌成 data_url：bundle 必须自包含，否则拷到另一台电脑就导不进去。
    # 理由见模块 docstring 第 3 条。
    if q.images:
        embedded = []
        for img in q.images:
            if not isinstance(img, dict) or not img.get("path"):
                continue
            url = _image_data_url(img["path"], warnings)
            if url is None:
                continue
            item = {"data_url": url}
            if img.get("caption"):
                item["caption"] = img["caption"]
            embedded.append(item)
        if embedded:
            out["images"] = embedded

    if q.tags:
        out["tags"] = list(q.tags)
    if q.source_project:
        out["source_project"] = q.source_project
    if q.source_question_id:
        out["source_question_id"] = q.source_question_id
    return out


def export_batch(session: Session, batch_id: int,
                 warnings: list[str] | None = None) -> dict:
    """把一个批次导出为 question-bundle。"""
    warn = warnings if warnings is not None else []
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

    questions = [_question_payload(q, src, warn) for src, q in rows]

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


def export_book(session: Session, book_id: int,
                warnings: list[str] | None = None) -> dict:
    """把整本书的全部题目导出为一个 bundle（跨批次合并）。

    同一道题在多份文档出现时只导出一次，取期次最新的来源行——
    否则回导会因题号重复在多个槽位间打架。
    """
    warn = warnings if warnings is not None else []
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
            seen[q.id] = _question_payload(q, src, warn)

    if not seen:
        raise ValueError(f"书册 {book_id} 没有可导出的题目")
    return {
        "schema_version": 1,
        "book": _book_meta(book),
        "questions": list(seen.values()),
    }
