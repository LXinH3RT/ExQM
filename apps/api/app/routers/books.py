from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Book, ImportBatch, QuestionSource, Unit
from ..schemas import BatchOut, BookDetailOut, BookOut, UnitOut

router = APIRouter(prefix="/api/books", tags=["books"])


@router.get("", response_model=list[BookOut])
def list_books(role: str | None = None, subject: str | None = None,
               grade: int | None = None, semester: str | None = None,
               db: Session = Depends(get_db)):
    stmt = select(Book)
    if role:
        stmt = stmt.where(Book.role == role)
    if subject:
        stmt = stmt.where(Book.subject == subject)
    if grade is not None:
        stmt = stmt.where(Book.grade == grade)
    if semester:
        stmt = stmt.where(Book.semester == semester)
    books = db.scalars(stmt.order_by(Book.subject, Book.grade, Book.id)).all()
    return books


@router.get("/textbooks", response_model=list[BookOut])
def list_textbooks(subject: str | None = None, grade: int | None = None,
                   semester: str | None = None, db: Session = Depends(get_db)):
    """纲清单：组卷与对纲校验的基准课本。"""
    stmt = select(Book).where(Book.role == "textbook")
    if subject:
        stmt = stmt.where(Book.subject == subject)
    if grade is not None:
        stmt = stmt.where(Book.grade == grade)
    if semester:
        stmt = stmt.where(Book.semester == semester)
    return db.scalars(stmt.order_by(Book.subject, Book.grade)).all()


@router.get("/batches", response_model=list[BatchOut])
def list_batches(book_id: int | None = None, doc_kind: str | None = None,
                 db: Session = Depends(get_db)):
    """导入历史。这是补答案时的抓取入口：点一条批次即可取出该文档的全部题目。"""
    stmt = select(ImportBatch)
    if book_id:
        stmt = stmt.where(ImportBatch.book_id == book_id)
    if doc_kind:
        stmt = stmt.where(ImportBatch.doc_kind == doc_kind)
    rows = db.scalars(stmt.order_by(ImportBatch.imported_at.desc())).all()
    out = []
    for b in rows:
        item = BatchOut.model_validate(b)
        item.book_title = b.book.title if b.book else ""
        out.append(item)
    return out


@router.get("/batches/{batch_id}/questions")
def batch_questions(batch_id: int, db: Session = Depends(get_db)):
    """某批次（= 某份文档）里的全部题目，按文档内顺序。"""
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "批次不存在")
    sources = db.scalars(
        select(QuestionSource)
        .where(QuestionSource.batch_id == batch_id)
        .order_by(QuestionSource.seq_in_batch, QuestionSource.id)).all()
    return {
        "batch": {
            "id": batch.id, "book_id": batch.book_id,
            "book_title": batch.book.title if batch.book else "",
            "source_file": batch.source_file, "doc_kind": batch.doc_kind,
            "doc_date": batch.doc_date, "question_count": batch.question_count,
        },
        "items": [
            {
                "source_id": s.id, "question_id": s.question_id,
                "question_no": s.question_no, "source_page": s.source_page,
                "seq_in_batch": s.seq_in_batch,
                "stem": s.question.stem if s.question else "",
                "q_type": s.question.q_type if s.question else "",
                "answer": s.answer, "answer_status": s.answer_status,
                "answer_status_of_question": s.question.answer_status if s.question else "",
                "unbound": bool(s.unbound),
            }
            for s in sources
        ],
    }


@router.delete("/{book_id}")
def delete_book(book_id: int, db: Session = Depends(get_db)):
    """删除误导入的书册（连同其批次与来源）。课本纲被组卷引用时拒绝删除。"""
    from ..models import Paper

    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(404, "book 不存在")
    if book.role == "textbook":
        used = db.scalar(select(func.count()).select_from(Paper).where(Paper.textbook_id == book_id))
        if used:
            raise HTTPException(400, "该课本纲已被组卷使用，请先删除相关试卷")
    db.delete(book)
    db.commit()
    return {"ok": True}


@router.get("/{book_id}", response_model=BookDetailOut)
def get_book(book_id: int, db: Session = Depends(get_db)):
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(404, "book 不存在")
    counts: dict = {}
    if book.units:
        counts = dict(db.execute(
            select(QuestionSource.question_id, func.count())
            .join(ImportBatch, QuestionSource.batch_id == ImportBatch.id)
            .where(ImportBatch.book_id == book_id)
            .group_by(QuestionSource.question_id)).all())
    # 按单元统计：用来源表的 question_id 反查题目单元
    from ..models import Question

    unit_counts: dict[int, int] = {}
    if book.units:
        rows = db.execute(
            select(Question.unit_id, func.count(func.distinct(Question.id)))
            .select_from(Question)
            .where(Question.unit_id.in_([u.id for u in book.units]))
            .group_by(Question.unit_id)).all()
        unit_counts = {uid: c for uid, c in rows if uid is not None}

    detail = BookDetailOut.model_validate(book)
    detail.units = [
        UnitOut(
            id=u.id, seq=u.seq, name=u.name, description=u.description,
            knowledge_points=u.knowledge_points or [],
            lessons=sorted(u.lessons, key=lambda l: l.seq),
            question_count=unit_counts.get(u.id, 0),
        )
        for u in sorted(book.units, key=lambda x: x.seq)
    ]
    return detail
