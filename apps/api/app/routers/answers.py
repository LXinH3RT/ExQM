"""答案相关端点：回填、解析、暂存区重匹配、待复核队列。"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import AnswerStaging, Book, ImportBatch, QuestionSource, ReviewQueue
from ..schemas import AnswerBackfill, AnswerParseRequest
from ..services import answer_matcher
from ..services.answers import apply_answer_to_source

router = APIRouter(prefix="/api/answers", tags=["answers"])


@router.post("/parse")
def parse_answers(payload: AnswerParseRequest, db: Session = Depends(get_db)):
    """解析纯文字答案清单并给出匹配建议。不写库。"""
    items = answer_matcher.parse_answer_text(payload.text)
    if not items:
        raise HTTPException(400, "未能从文本中解析出任何答案条目")
    results = answer_matcher.match_answers(
        db, items,
        batch_id=payload.batch_id, book_id=payload.book_id,
        book_title=payload.book_title, source_file=payload.source_file)
    return {
        "parsed": len(items),
        "items": [
            {
                "question_no": r.question_no,
                "answer": r.answer,
                "raw": r.raw,
                "matched": r.matched,
                "candidates": [
                    {
                        "question_id": c.question_id,
                        "source_id": c.source_id,
                        "question_no": c.question_no,
                        "stem": c.stem[:80],
                        "level": c.level,
                        "confidence": round(c.confidence, 3),
                        "need_review": c.need_review,
                    }
                    for c in r.candidates
                ],
            }
            for r in results
        ],
    }


@router.post("/parse-apply")
def parse_and_apply(payload: AnswerParseRequest, db: Session = Depends(get_db)):
    """解析 + 应用。只落 L1 精确匹配，其余进暂存区。"""
    items = answer_matcher.parse_answer_text(payload.text)
    if not items:
        raise HTTPException(400, "未能从文本中解析出任何答案条目")
    results = answer_matcher.match_answers(
        db, items,
        batch_id=payload.batch_id, book_id=payload.book_id,
        book_title=payload.book_title, source_file=payload.source_file)
    out = answer_matcher.apply_matches(db, results)
    db.commit()
    return out


@router.post("/backfill")
def backfill(payload: AnswerBackfill, db: Session = Depends(get_db)):
    """按题号批量回填。整批在单事务内，异常回滚，避免半填充。"""
    matched, unmatched = [], []
    try:
        for it in payload.items:
            source = None
            if it.source_id:
                source = db.get(QuestionSource, it.source_id)
            if source is None:
                stmt = select(QuestionSource).where(
                    QuestionSource.question_no == it.question_no)
                if it.batch_id:
                    stmt = stmt.where(QuestionSource.batch_id == it.batch_id)
                elif it.book_id:
                    stmt = stmt.join(ImportBatch, QuestionSource.batch_id == ImportBatch.id) \
                               .where(ImportBatch.book_id == it.book_id)
                elif it.book_title:
                    bid = db.scalar(select(Book.id).where(Book.title == it.book_title))
                    if bid is None:
                        unmatched.append({"question_no": it.question_no, "reason": "book 未解析"})
                        continue
                    stmt = stmt.join(ImportBatch, QuestionSource.batch_id == ImportBatch.id) \
                               .where(ImportBatch.book_id == bid)
                elif it.source_file:
                    stmt = stmt.join(ImportBatch, QuestionSource.batch_id == ImportBatch.id) \
                               .where(ImportBatch.source_file == it.source_file)
                source = db.scalar(stmt.order_by(QuestionSource.id.desc()))
            if source is None:
                unmatched.append({"question_no": it.question_no, "reason": "题号未匹配"})
                continue
            if payload.dry_run:
                matched.append({"question_no": it.question_no, "source_id": source.id, "dry_run": True})
                continue
            changed = apply_answer_to_source(
                db, source, it.answer, it.answer_image, it.answer_status)
            matched.append({"question_no": it.question_no, "source_id": source.id, "changed": changed})
        if not payload.dry_run:
            db.commit()
    except Exception as e:
        db.rollback()
        raise HTTPException(500, f"回填失败：{e}")
    return {"matched": matched, "unmatched": unmatched}


@router.get("/staging")
def list_staging(db: Session = Depends(get_db), status: str = "pending"):
    rows = db.scalars(select(AnswerStaging).where(
        AnswerStaging.status == status).order_by(AnswerStaging.id.desc())).all()
    return [
        {
            "id": r.id, "question_no": r.question_no, "answer": r.answer,
            "raw_text": r.raw_text, "reason": r.reason, "status": r.status,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.post("/staging/rematch")
def rematch(batch_id: int | None = None, db: Session = Depends(get_db)):
    out = answer_matcher.rematch_staging(db, batch_id=batch_id)
    db.commit()
    return out


@router.delete("/staging/{staging_id}")
def discard_staging(staging_id: int, db: Session = Depends(get_db)):
    row = db.get(AnswerStaging, staging_id)
    if row is None:
        raise HTTPException(404, "条目不存在")
    row.status = "discarded"
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------ 待复核队列

@router.get("/review")
def list_review(db: Session = Depends(get_db), open_only: bool = True):
    stmt = select(ReviewQueue)
    if open_only:
        stmt = stmt.where(ReviewQueue.resolved_at.is_(None))
    rows = db.scalars(stmt.order_by(ReviewQueue.id.desc())).all()
    return [
        {
            "id": r.id, "question_id": r.question_id, "source_id": r.source_id,
            "kind": r.kind, "note": r.note,
            "incoming_stem": (r.incoming or {}).get("stem"),
            "current_stem": (r.current or {}).get("stem"),
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.post("/review/{review_id}/resolve")
def resolve_review(review_id: int, action: str, db: Session = Depends(get_db)):
    """人工裁决待复核项。

    accept：用新内容覆盖（含公式/图片也照此执行，因为已人工确认）
    reject：丢弃新内容，保留旧内容
    """
    item = db.get(ReviewQueue, review_id)
    if item is None:
        raise HTTPException(404, "待复核项不存在")
    if action not in ("accept", "reject"):
        raise HTTPException(400, "action 必须是 accept 或 reject")

    if action == "accept" and item.incoming and item.question_id:
        from ..models import Question
        from ..services import identity as id_svc

        question = db.get(Question, item.question_id)
        if question is not None:
            incoming = dict(item.incoming)
            id_svc.apply_content(question, incoming)
            if incoming.get("content_hash"):
                question.content_hash = incoming["content_hash"]

    item.resolved_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True, "action": action}
