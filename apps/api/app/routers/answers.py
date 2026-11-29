"""答案相关端点：回填、解析、暂存区重匹配、待复核队列。"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException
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
def list_review(db: Session = Depends(get_db), open_only: bool = True,
                kind: str | None = None):
    stmt = select(ReviewQueue)
    if open_only:
        stmt = stmt.where(ReviewQueue.resolved_at.is_(None))
    if kind:
        stmt = stmt.where(ReviewQueue.kind == kind)
    rows = db.scalars(stmt.order_by(ReviewQueue.id.desc())).all()
    out = []
    for r in rows:
        item = {
            "id": r.id, "question_id": r.question_id, "source_id": r.source_id,
            "kind": r.kind, "note": r.note,
            "batch_id": r.batch_id, "book_id": r.book_id,
            "incoming_stem": (r.incoming or {}).get("stem"),
            "current_stem": (r.current or {}).get("stem"),
            "created_at": r.created_at,
        }
        # 未入库的题目需要把原始候选内容整份交给前端，否则无从补全
        if r.kind == "bad_question":
            item["incoming"] = r.incoming or {}
            batch = db.get(ImportBatch, r.batch_id) if r.batch_id else None
            item["source_file"] = batch.source_file if batch else ""
            item["book_title"] = batch.book.title if batch and batch.book else ""
        out.append(item)
    return out


@router.post("/review/{review_id}/resolve")
def resolve_review(review_id: int, action: str,
                   body: dict | None = Body(default=None),
                   db: Session = Depends(get_db)):
    """人工裁决待复核项。

    accept：采用新内容
      - 普通修订：用 incoming 覆盖库中题目
      - bad_question：把候选内容（含 body.patch 修正）真正建成题目
    reject：丢弃新内容，保留旧内容（bad_question 则整条丢弃，不入库）

    body 必须显式用 Body() 声明：pydantic 模型之外的裸 dict 参数会被 FastAPI
    当成查询参数，导致前端传的 patch 静默丢失、补全后仍不满足入库条件。
    """
    patch = (body or {}).get("patch") or {}
    item = db.get(ReviewQueue, review_id)
    if item is None:
        raise HTTPException(404, "待复核项不存在")
    if action not in ("accept", "reject"):
        raise HTTPException(400, "action 必须是 accept 或 reject")

    created_id = None
    if action == "accept":
        if item.kind == "bad_question":
            created_id = _accept_bad_question(db, item, patch or {})
        elif item.incoming and item.question_id:
            from ..models import Question
            from ..services import identity as id_svc

            question = db.get(Question, item.question_id)
            if question is not None:
                incoming = dict(item.incoming)
                id_svc.apply_content(question, incoming)
                # 必须**按实际写入的字段**重算，不能指望 incoming 里带 content_hash。
                # 队列里的 incoming 是拆解产物，它本来就不含这个字段——
                # 原先的 `if incoming.get("content_hash")` 因此永远不成立，
                # 采纳修订后库里留的是旧内容的哈希。
                id_svc.refresh_identity(question)
                clash = db.scalar(select(Question).where(
                    Question.subject == question.subject,
                    Question.grade == question.grade,
                    Question.content_hash == question.content_hash,
                    Question.id != question.id))
                if clash is not None:
                    # 采纳后的内容与库里另一道题相同。这不会自愈：
                    # 唯一约束会在 commit 时抛 IntegrityError，前端只会看到 500。
                    # 干脆在这里说清楚该做什么。
                    raise HTTPException(
                        409, f"这份新内容与库中第 {clash.id} 题完全相同，按内容去重"
                             f"不能并存。请在题库里合并或删除其中一道，再回来处理本条目。")

    item.resolved_at = datetime.now(timezone.utc)
    db.commit()
    return {"ok": True, "action": action, "question_id": created_id}


def _accept_bad_question(db: Session, item: ReviewQueue, patch: dict) -> int | None:
    """把一条被隔离的题目补全后正式入库。

    patch 是人工在界面上改的字段，覆盖 incoming 中的同名字段。
    补全后仍需通过体检——否则「采纳」只是把不合格数据从队列搬进题库。
    """
    from ..models import Book
    from ..services import bundle_import, identity as id_svc

    data = dict(item.incoming or {})
    data.update({k: v for k, v in patch.items() if v is not None})

    problems = id_svc.check_question_ready(data)
    if problems:
        raise HTTPException(400, "仍不满足入库条件：" + "；".join(problems))

    batch = db.get(ImportBatch, item.batch_id) if item.batch_id else None
    book = db.get(Book, item.book_id) if item.book_id else None
    if batch is None or book is None:
        raise HTTPException(
            400, "该条目缺少批次或书册信息，无法入库。请改用重新导入整份 bundle。")

    result = bundle_import.import_question_one(db, book, batch, data)
    return result.get("question_id")
