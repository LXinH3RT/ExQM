from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Book, ImportBatch, QuestionSource, Unit
from ..schemas import BatchOut, BookDetailOut, BookOut, UnitOut
from ..services import roles as roles_svc

router = APIRouter(prefix="/api/books", tags=["books"])


@router.get("", response_model=list[BookOut])
def list_books(role: str | None = None, subject: str | None = None,
               grade: int | None = None, semester: str | None = None,
               db: Session = Depends(get_db)):
    stmt = select(Book)
    if role:
        stmt = stmt.where(Book.role == roles_svc.normalize_role(role))
    if subject:
        stmt = stmt.where(Book.subject == subject)
    if grade is not None:
        stmt = stmt.where(Book.grade == grade)
    if semester:
        stmt = stmt.where(Book.semester == semester)
    books = db.scalars(stmt.order_by(Book.subject, Book.grade, Book.id)).all()
    return books


@router.patch("/units/{unit_id}")
def update_unit(unit_id: int, body: dict, db: Session = Depends(get_db)):
    """手工微调一个单元的纲（知识点 / 名称 / 课时）。

    存在的理由：教材纲是从课本目录拆出来的，但目录页给不了「某考点该归哪一章」
    这种判断。网络上的教辅编排、实际考卷的考法都可能与之不同，需要人工干预。
    典型场景：八上第 13 章原本没有「三角形的重心」，而实际考卷考了它，
    导致该题被判 suspect 而进不了组卷池——这里就是那个手动出口。

    只作用于这一个单元，不会重排章号，也不会影响其他单元的对纲结论。
    """
    unit = db.get(Unit, unit_id)
    if unit is None:
        raise HTTPException(404, "单元不存在")

    if "knowledge_points" in body:
        kps = body["knowledge_points"]
        if not isinstance(kps, list):
            raise HTTPException(400, "knowledge_points 必须是字符串数组")
        cleaned: list[str] = []
        for k in kps:
            s = str(k).strip()
            if s and s not in cleaned:
                cleaned.append(s)
        unit.knowledge_points = cleaned
    if body.get("name"):
        unit.name = str(body["name"]).strip()
    if "description" in body:
        unit.description = body["description"]

    db.commit()
    db.refresh(unit)

    stale = _stale_questions(db, unit)
    return {
        "ok": True,
        "unit_id": unit.id,
        "knowledge_points": unit.knowledge_points,
        "stale_questions": stale,
    }


def _stale_questions(db: Session, unit: Unit) -> list[dict]:
    """列出可能因纲变动而对纲结论过期的题目，供人工复核。"""
    from ..models import Question

    scope = set(unit.knowledge_points or [])
    rows = db.scalars(select(Question).where(Question.unit_id == unit.id)).all()
    out = []
    for q in rows:
        kps = set(q.knowledge_points or [])
        if not kps:
            continue
        if q.scope_status == "suspect" and kps <= scope:
            out.append({"question_id": q.id, "question_no": None,
                        "stem": (q.stem or "")[:60],
                        "reason": "该题知识点现已全部在纲内，可重新对纲"})
    return out


@router.get("/scope-basis")
def scope_basis(subject: str, grade: int, semester: str,
                db: Session = Depends(get_db)):
    """这个学段的对纲标尺由哪些课本构成。

    标尺有两层，用户需要看得见：

    1. `books` —— 本学段的课本（可能不止一本：一个学期同时有人教版和
       北师大版是常见情况）；
    2. `earlier_books` —— 前序学段的课本。引用这些知识点算复习/综合题，
       判 ok 而不是超纲。

    不说明这件事，用户会以为「判定变松了」。返回里 `books` 的顺序
    就是知识点冲突时的优先级顺序。
    """
    from ..services import scope as scope_svc

    return scope_svc.describe_scope(db, subject, grade, semester)


@router.get("/textbooks", response_model=list[BookOut])
def list_textbooks(subject: str | None = None, grade: int | None = None,
                   semester: str | None = None, db: Session = Depends(get_db)):
    """纲清单：组卷与对纲校验的基准课本。

    附带每册的已确认题量，供组卷页把「真的有题」的册默认选中。
    没有它，打开组卷页看到的往往是一册空纲，配额表全 0——
    看起来像组卷功能坏了，实际只是选错了册。
    """
    from ..models import Question

    stmt = select(Book).where(Book.role == "textbook")
    if subject:
        stmt = stmt.where(Book.subject == subject)
    if grade is not None:
        stmt = stmt.where(Book.grade == grade)
    if semester:
        stmt = stmt.where(Book.semester == semester)
    books = db.scalars(stmt.order_by(Book.subject, Book.grade)).all()

    rows = db.execute(
        select(Question.subject, Question.grade, Question.semester, func.count())
        .where(Question.status == "confirmed")
        .group_by(Question.subject, Question.grade, Question.semester)).all()
    counts = {(s, g, sem): n for s, g, sem, n in rows}

    out = []
    for b in books:
        item = BookOut.model_validate(b)
        item.question_count = counts.get((b.subject, b.grade, b.semester), 0)
        out.append(item)
    out.sort(key=lambda x: (-x.question_count, x.subject, x.grade))
    return out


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
    """某批次（= 某份文档）里的全部题目，按文档内顺序。

    这是「待审核 → 待补答案」页的数据源：补答案要按整份卷子来看，
    第 3 题的答案要对着第 2、4 题的题干确认，散在题库页按单题处理做不到。

    返回同时带上 question_id 与来源 id：单题补答案走题目接口（答案会写进
    主来源行并重算派生值），整卷粘贴走答案接口（按题号匹配来源行），
    两条路要的是不同的 id。
    """
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "批次不存在")
    sources = db.scalars(
        select(QuestionSource)
        .where(QuestionSource.batch_id == batch_id)
        .order_by(QuestionSource.seq_in_batch, QuestionSource.id)).all()
    items = []
    for s in sources:
        q = s.question
        items.append({
            "source_id": s.id, "question_id": s.question_id,
            "question_no": s.question_no, "source_page": s.source_page,
            "seq_in_batch": s.seq_in_batch,
            "stem": q.stem if q else "",
            "options": (q.options or None) if q else None,
            "q_type": q.q_type if q else "",
            "knowledge_points": (q.knowledge_points or []) if q else [],
            "difficulty": q.difficulty if q else None,
            "images": (q.images or []) if q else [],
            "answer": s.answer, "answer_status": s.answer_status,
            "answer_image": s.answer_image,
            "answer_status_of_question": q.answer_status if q else "",
            "unbound": bool(s.unbound),
        })
    return {
        "batch": {
            "id": batch.id, "book_id": batch.book_id,
            "book_title": batch.book.title if batch.book else "",
            "source_file": batch.source_file, "doc_kind": batch.doc_kind,
            "doc_date": batch.doc_date, "question_count": batch.question_count,
        },
        "items": items,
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
