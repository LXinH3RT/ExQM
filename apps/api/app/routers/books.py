from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Book, ImportBatch, PageAsset, QuestionSource, Unit
from ..schemas import BatchOut, BookDetailOut, BookOut, UnitOut
from ..services import roles as roles_svc
from ..services import scope as scope_svc

router = APIRouter(prefix="/api/books", tags=["books"])


@router.get("", response_model=list[BookOut])
def list_books(role: str | None = None, subject: str | None = None,
               grade: int | None = None, semester: str | None = None,
               exam_year: str | None = None, edition_year: int | None = None,
               publisher: str | None = None, q: str | None = None,
               db: Session = Depends(get_db)):
    """按各种条件列书册。资料库页面的筛选与搜索都走这里。

    `q` 搜标题、出版社与来源文件名三处：用户记得住的往往是
    「厦门一中」这种标题里的词，而出版社与文件名也是常见线索。
    只搜标题会漏掉「同样几个字写在文件名里」的情况。

    `exam_year` 与 `edition_year` 是两个不同的东西，**不能合并**：
    前者是考学年份（2026-2027 学年期中卷），后者是教材版别（人教版 2025 版）。
    混用会让「2026」同时命中教材和试卷，筛出来的是两回事。
    """
    stmt = select(Book)
    if role:
        stmt = stmt.where(Book.role == roles_svc.normalize_role(role))
    if subject:
        stmt = stmt.where(Book.subject == subject)
    if grade is not None:
        stmt = stmt.where(Book.grade == grade)
    if semester:
        stmt = stmt.where(Book.semester == semester)
    if exam_year:
        if exam_year == "__none__":
            stmt = stmt.where((Book.exam_year.is_(None)) | (Book.exam_year == ""))
        else:
            stmt = stmt.where(Book.exam_year == exam_year)
    if edition_year is not None:
        stmt = stmt.where(Book.edition_year == edition_year)
    if publisher:
        stmt = stmt.where(Book.publisher == publisher)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            Book.title.like(like) | Book.publisher.like(like)
            | Book.source_file.like(like))
    books = db.scalars(stmt.order_by(Book.subject, Book.grade, Book.id)).all()
    return books


@router.get("/facets")
def book_facets(db: Session = Depends(get_db)):
    """资料库筛选项的可选值，均取自库里实际存在的数据。

    必须从数据算而不是写死常量：写死会出现「下拉里有『2023』但一本都没有」，
    用户选完看到空列表，还以为筛坏了。
    """
    def distinct(col, label):
        rows = db.execute(
            select(col, func.count()).where(col.is_not(None))
            .group_by(col).order_by(col)).all()
        return [{"value": v, "count": n, "label": label(v) if label else str(v)}
                for v, n in rows if v not in (None, "")]

    unlabeled = db.scalar(
        select(func.count()).select_from(Book)
        .where((Book.exam_year.is_(None)) | (Book.exam_year == "")))
    return {
        "grade": distinct(Book.grade, lambda v: f"{v}年级"),
        "semester": distinct(Book.semester, None),
        "subject": distinct(Book.subject, None),
        "publisher": distinct(Book.publisher, None),
        "exam_year": distinct(Book.exam_year, None),
        "edition_year": distinct(Book.edition_year, lambda v: f"{v}年版"),
        "exam_year_unlabeled": unlabeled or 0,
    }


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
        scope_svc.sync_unit_kp(db, unit)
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
def delete_book(book_id: int, purge: bool = Query(True),
                db: Session = Depends(get_db)):
    """删除书册，默认连同它导入的题目与题图一起清掉。

    为什么必须连题目一起删：实测（开着 `PRAGMA foreign_keys=ON`）删掉一本
    含 73 题的试卷后，`import_batches` 与 `question_sources` 都被级联清掉，
    但 `questions` 一行不少——因为 `Question.unit_id` 的级联是 `SET NULL`。
    这些题失去来源却仍在库中，若 `status='confirmed'` 会被组卷继续抽出来印进
    卷子，而界面上已经找不到它们的来处。**「删了却还在用」比没有删除更危险**，
    所以这里显式清理题目本体，而不是依赖外键级联。

    两类书的题来源不同，判据也不同：
    - **试卷**：它的题是经由它自己的 `import_batches` 进来的，按批次找；
    - **课本纲**：它通常没有导入批次（批次挂在试卷上），它的单元下可能挂着
      别的书的题。**不能按单元删**，否则会误删其他书的题。这类书只删纲。

    `purge=False` 时退化为只删书册条目、保留题目，供「只是想撤掉这本书的
    目录、但题目另有用处」的场景使用。

    ## 只删「所有来源行都在本批次内」的题

    早先的判据是「这道题在本批次的来源行里出现过」，于是同一道题若经
    `SOURCE_MERGE` 挂到了两本书上（同一题在不同卷子里出现是常态），
    删其中一本就会**连带删掉另一本仍在引用的题**——静默永久丢数据。

    同一个函数里图片清理反而做了引用检查，两处判据不一致说明是漏改。
    现在按「是否还有其他批次的来源行」判定：有则保留（题留在别处可用），
    无则彻底删除。返回值里 `detached_questions` 报告前一种的数量，
    让用户知道「这批题还在，只是不再属于这本书」。
    """
    from ..models import Paper, Question

    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(404, "book 不存在")
    if book.role == "textbook":
        used = db.scalar(select(func.count()).select_from(Paper)
                         .where(Paper.textbook_id == book_id))
        if used:
            raise HTTPException(400, "该课本纲已被组卷使用，请先删除相关试卷")

    batch_ids = [b.id for b in db.scalars(
        select(ImportBatch).where(ImportBatch.book_id == book_id)).all()]

    removed_questions = 0
    detached_questions = 0
    removed_images: list[str] = []
    if purge and batch_ids:
        candidate = {r for r in db.scalars(
            select(QuestionSource.question_id)
            .where(QuestionSource.batch_id.in_(batch_ids))
            .distinct()).all() if r is not None}

        orphan_ids: set[int] = set()
        still_attached = 0
        for qid in candidate:
            elsewhere = db.scalar(
                select(func.count()).select_from(QuestionSource)
                .where(QuestionSource.question_id == qid,
                       QuestionSource.batch_id.notin_(batch_ids)))
            if elsewhere:
                still_attached += 1
            else:
                orphan_ids.add(qid)

        if orphan_ids:
            questions = db.scalars(
                select(Question).where(Question.id.in_(orphan_ids))).all()
            for q in questions:
                for img in (q.images or []):
                    p = img.get("path") if isinstance(img, dict) else None
                    if p:
                        removed_images.append(p)
            removed_questions = len(questions)
            for q in questions:
                db.delete(q)
            db.flush()

        detached_questions = still_attached

    db.delete(book)
    db.commit()

    deleted_files = _purge_image_files(removed_images)
    return {"ok": True, "removed_questions": removed_questions,
            "detached_questions": detached_questions,
            "removed_image_files": deleted_files}


def _purge_image_files(paths: list[str]) -> int:
    """删掉不再被任何题目引用的题图文件。

    先查引用再删：一本书的题被删掉时，同一张图可能仍被别的题用着
    （重导同一份文件会产生共享图）。只按路径盲删会把别人的图也删掉。
    """
    from ..config import LIBRARY_DIR
    from ..db import SessionLocal
    from ..models import Question

    if not paths:
        return 0
    uniq = sorted(set(paths))
    n = 0
    session = SessionLocal()
    try:
        still = set()
        for row in session.scalars(select(Question.images)).all():
            for img in (row or []):
                p = img.get("path") if isinstance(img, dict) else None
                if p:
                    still.add(p)
        base = LIBRARY_DIR
        for rel in uniq:
            if rel in still:
                continue
            f = (base / rel).resolve()
            try:
                if not f.is_relative_to(base.resolve()):
                    continue
            except (OSError, ValueError):
                continue
            if f.is_file():
                try:
                    f.unlink()
                    n += 1
                except OSError:
                    pass
    finally:
        session.close()
    return n


@router.get("/{book_id}/pages")
def list_book_pages(book_id: int, db: Session = Depends(get_db)):
    """列出某本书的整页图，供审核时对照原卷。

    **每页单独一张图，不做拼接**：实测这批 PDF 里有「3 页卷面拼在一张纸上」
    的排版，若按 PDF 物理页渲染，一张图里会挤着好几页卷面，字号小到看不清。
    拆开存之后，用户在待审核页按题号手动挑对应页查看即可——
    挑错了只是看一眼别的页，不会得到错误结论。

    返回按 `page_no` 升序；`page_no` 为空的排在最后（有些扫描件顺序不明）。
    """
    book = db.get(Book, book_id)
    if book is None:
        raise HTTPException(404, "book 不存在")
    rows = db.scalars(
        select(PageAsset).where(PageAsset.book_id == book_id)).all()
    rows = sorted(rows, key=lambda a: (a.page_no is None, a.page_no or 0, a.id))
    return {
        "book_id": book_id,
        "title": book.title,
        "total": len(rows),
        "pages": [{
            "id": a.id,
            "path": a.path,
            "page_no": a.page_no,
            "kind": a.kind,
            "note": a.note,
        } for a in rows],
    }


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
