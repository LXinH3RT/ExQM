from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Book, ImportBatch, Question, QuestionSource, Unit
from ..schemas import QuestionOut, QuestionPatch
from ..services import qtypes as qtypes_svc

router = APIRouter(prefix="/api/questions", tags=["questions"])


def _serialize(q: Question, session: Session) -> QuestionOut:
    """题目输出。来源信息由 question_sources 汇总而来。"""
    out = QuestionOut.model_validate(q)
    sources = sorted(q.sources, key=lambda s: (s.doc_date or "", s.id), reverse=True)
    primary = next((s for s in sources if not s.unbound), sources[0] if sources else None)
    if primary is not None:
        out.question_no = primary.question_no
        out.source_page = primary.source_page
        out.batch_id = primary.batch_id
        book = primary.batch.book if primary.batch else None
        out.book_title = book.title if book else ""
        out.book_id = book.id if book else None
        out.doc_date = primary.doc_date
    out.source_titles = [
        s.batch.book.title for s in sources
        if s.batch and s.batch.book and not s.unbound
    ]
    # 同一份书可能多条来源，去重后保留期次序
    out.source_titles = list(dict.fromkeys(out.source_titles))
    if q.unit:
        out.unit_name = q.unit.name
        out.unit_seq = q.unit.seq
    return out


@router.get("")
def list_questions(
    db: Session = Depends(get_db),
    book_id: int | None = None,
    batch_id: int | None = None,
    unit_id: int | None = None,
    textbook_id: int | None = None,
    subject: str | None = None,
    grade: int | None = None,
    semester: str | None = None,
    q_type: str | None = None,
    difficulty: int | None = None,
    kp: str | None = None,
    scope_status: str | None = None,
    status: str | None = None,
    answer_status: str | None = None,
    q: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
):
    stmt = select(Question)
    count_stmt = select(func.count()).select_from(Question)
    conds = []

    # 来源维度的筛选需要子查询：一道题可能出现在多份文档里
    if book_id or batch_id:
        sub = select(QuestionSource.question_id)
        if batch_id:
            sub = sub.where(QuestionSource.batch_id == batch_id)
        if book_id:
            sub = sub.join(ImportBatch, QuestionSource.batch_id == ImportBatch.id) \
                     .where(ImportBatch.book_id == book_id)
        ids_sub = sub.distinct()
        conds.append(Question.id.in_(ids_sub))

    if unit_id:
        conds.append(Question.unit_id == unit_id)
    if subject:
        conds.append(Question.subject == subject)
    if grade is not None:
        conds.append(Question.grade == grade)
    if semester:
        conds.append(Question.semester == semester)
    if q_type:
        conds.append(Question.q_type == q_type)
    if difficulty:
        conds.append(Question.difficulty == difficulty)
    if scope_status:
        conds.append(Question.scope_status == scope_status)
    if status:
        conds.append(Question.status == status)
    if answer_status:
        conds.append(Question.answer_status == answer_status)
    if q:
        like = f"%{q}%"
        conds.append(Question.stem.like(like) | Question.answer.like(like))

    if conds:
        stmt = stmt.where(*conds)
        count_stmt = count_stmt.where(*conds)

    if kp:  # JSON 数组包含：先粗筛再精确过滤
        ids = {r[0] for r in db.execute(text(
            "SELECT q.id FROM questions q, json_each(q.knowledge_points) je WHERE je.value = :kp"),
            {"kp": kp}).all()}
        if not ids:
            return {"items": [], "total": 0}
        stmt = stmt.where(Question.id.in_(ids))
        count_stmt = count_stmt.where(Question.id.in_(ids))

    total = db.scalar(count_stmt)
    rows = db.scalars(
        stmt.order_by(Question.id.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {"items": [_serialize(r, db) for r in rows], "total": total}


@router.get("/knowledge-points")
def knowledge_points(textbook_id: int, db: Session = Depends(get_db)):
    """某本教材纲的全部知识点（附单元信息），供筛选与组卷用。"""
    textbook = db.get(Book, textbook_id)
    if textbook is None:
        raise HTTPException(404, "textbook 不存在")
    out = []
    for u in sorted(textbook.units, key=lambda x: x.seq):
        for kp in u.knowledge_points or []:
            out.append({"name": kp, "unit_id": u.id, "unit_seq": u.seq, "unit_name": u.name})
    return out


@router.get("/type-stats")
def type_stats(textbook_id: int, db: Session = Depends(get_db),
               include_extension: bool = False,
               unit_ids: str | None = Query(None, description="逗号分隔的单元 id；缺省=全册"),
               difficulty_min: int | None = Query(None, ge=1, le=5),
               difficulty_max: int | None = Query(None, ge=1, le=5)):
    """各题型可用题量。

    必须与组卷池同源，否则「显示的可用量」与「实际能抽到的」对不上。
    接受与组卷相同的范围参数（复选单元 + 难度区间），使界面上的可用量
    随勾选实时变化，而不是永远显示全册的数。

    unit_ids 用逗号分隔的字符串而不是 list[int]：这个端点会被前端在每次
    勾选变化时调用，Query(list) 需要重复参数名，URL 拼起来更啰嗦。
    """
    from ..services import paper_builder
    from ..services.scope import session_units

    textbook = db.get(Book, textbook_id)
    if textbook is None:
        raise HTTPException(404, "textbook 不存在")
    units = session_units(textbook)
    if not units:
        return {"stats": {}, "detail": {"reason": "该课本还没有单元目录"}}

    wanted = [u for u in units if u.id in _parse_ids(unit_ids)] if unit_ids else units
    if not wanted:
        return {"stats": {t: 0 for t in paper_builder.TYPE_ORDER},
                "detail": {"reason": "所选单元内没有题目"}}

    diff = None
    if difficulty_min is not None or difficulty_max is not None:
        lo = difficulty_min if difficulty_min is not None else 1
        hi = difficulty_max if difficulty_max is not None else 5
        diff = (min(lo, hi), max(lo, hi))

    stats = paper_builder.pool_stats(
        db, textbook, [u.id for u in wanted], include_extension, diff)
    return {"stats": stats, "unit_seqs": [u.seq for u in wanted]}


def _parse_ids(raw: str | None) -> set[int]:
    if not raw:
        return set()
    out = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError:
            continue
    return out


@router.get("/{question_id}", response_model=QuestionOut)
def get_question(question_id: int, db: Session = Depends(get_db)):
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "题目不存在")
    return _serialize(q, db)


@router.get("/{question_id}/sources")
def get_sources(question_id: int, db: Session = Depends(get_db)):
    """题目出现的全部来源（按期次倒序）。"""
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "题目不存在")
    rows = sorted(q.sources, key=lambda s: (s.doc_date or "", s.id), reverse=True)
    return [
        {
            "id": s.id,
            "batch_id": s.batch_id,
            "book_id": s.batch.book_id if s.batch else None,
            "book_title": s.batch.book.title if s.batch and s.batch.book else "",
            "doc_date": s.doc_date,
            "question_no": s.question_no,
            "source_page": s.source_page,
            "seq_in_batch": s.seq_in_batch,
            "answer": s.answer,
            "answer_status": s.answer_status,
            "unbound": bool(s.unbound),
        }
        for s in rows
    ]


@router.patch("/{question_id}", response_model=QuestionOut)
def patch_question(question_id: int, patch: QuestionPatch, db: Session = Depends(get_db)):
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "题目不存在")
    data = patch.model_dump(exclude_unset=True)

    # 答案字段走来源行：写进主来源，再重算派生值
    answer = data.pop("answer", None)
    answer_image = data.pop("answer_image", None)
    answer_status = data.pop("answer_status", None)

    if data.get("unit_id") is not None:
        unit = db.get(Unit, data["unit_id"])
        if unit is None:
            raise HTTPException(400, "目标单元不存在")
    for k, v in data.items():
        setattr(q, k, v)

    if answer is not None or answer_image is not None or answer_status is not None:
        from ..services.answers import apply_answer_to_source

        primary = next((s for s in sorted(q.sources, key=lambda s: (s.doc_date or "", s.id), reverse=True)
                        if not s.unbound), None)
        if primary is None:
            # 没有来源行（不应该发生）：兜底直接改派生字段
            if answer is not None:
                q.answer = answer
            if answer_status:
                q.answer_status = answer_status
        else:
            apply_answer_to_source(
                db, primary,
                answer if answer is not None else primary.answer,
                answer_image,
                answer_status)

    db.commit()
    db.refresh(q)
    return _serialize(q, db)


@router.post("/bulk")
def bulk_update(body: dict, db: Session = Depends(get_db)):
    """按筛选条件批量改题目的审核/对纲状态。

    存在的理由：拆解产物入库后一律是 `draft`，而组卷池只收 `confirmed`。
    一份卷子 25 题、四份就 99 题，逐题点「确认入池」不现实。

    参数命名为什么要 `set_` 前缀：目标值与筛选值是同一个字段。
    若都用 `status`，`{"status": "confirmed"}` 会既当目标又当筛选，
    结果是「把已经是 confirmed 的题改成 confirmed」——改了 0 条却不报错。
    """
    allowed_status = {"draft", "confirmed", "rejected"}
    allowed_scope = {"ok", "extension", "suspect", "pending"}

    ids = [int(i) for i in (body.get("ids") or [])]
    set_status = body.get("set_status")
    set_scope = body.get("set_scope_status")

    if set_status is not None and set_status not in allowed_status:
        raise HTTPException(400, f"set_status 只能取 {sorted(allowed_status)}")
    if set_scope is not None and set_scope not in allowed_scope:
        raise HTTPException(400, f"set_scope_status 只能取 {sorted(allowed_scope)}")
    if set_status is None and set_scope is None:
        raise HTTPException(400, "至少要指定 set_status 或 set_scope_status")

    stmt = select(Question)
    if ids:
        stmt = stmt.where(Question.id.in_(ids))
    else:
        # 复用列表页的筛选语义。不给筛选条件时**允许**，但调用方必须显式
        # 用 all_scope=true 表示「我知道这会作用于全库」——前端在那情况下
        # 会弹二次确认。默认必须带筛选条件，防止一次误点把整库刷掉。
        filters = {k: body.get(k) for k in
                   ("book_id", "batch_id", "unit_id", "subject", "grade",
                    "semester", "q_type", "difficulty", "scope_status",
                    "status", "answer_status")}
        filters = {k: v for k, v in filters.items() if v not in (None, "")}
        if not filters and not body.get("all_scope"):
            raise HTTPException(
                400, "必须给出 ids、筛选条件，或显式 all_scope=true（作用于全库）")
        if filters.get("batch_id"):
            sub = select(QuestionSource.question_id).where(
                QuestionSource.batch_id == filters["batch_id"])
            stmt = stmt.where(Question.id.in_(sub.distinct()))
        if filters.get("book_id"):
            sub = (select(QuestionSource.question_id)
                   .join(ImportBatch, QuestionSource.batch_id == ImportBatch.id)
                   .where(ImportBatch.book_id == filters["book_id"]))
            stmt = stmt.where(Question.id.in_(sub.distinct()))
        if filters.get("unit_id"):
            stmt = stmt.where(Question.unit_id == filters["unit_id"])
        for key in ("subject", "semester", "q_type", "scope_status", "status",
                    "answer_status"):
            if filters.get(key):
                stmt = stmt.where(getattr(Question, key) == filters[key])
        if filters.get("grade") is not None:
            stmt = stmt.where(Question.grade == int(filters["grade"]))
        if filters.get("difficulty") is not None:
            stmt = stmt.where(Question.difficulty == int(filters["difficulty"]))

    rows = db.scalars(stmt).all()
    changed = 0
    for q in rows:
        touched = False
        if set_status is not None and q.status != set_status:
            q.status = set_status
            touched = True
        if set_scope is not None and q.scope_status != set_scope:
            q.scope_status = set_scope
            touched = True
        if touched:
            changed += 1
    db.commit()
    return {"matched": len(rows), "changed": changed}


@router.delete("/{question_id}")
def delete_question(question_id: int, db: Session = Depends(get_db)):
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "题目不存在")
    db.delete(q)
    db.commit()
    return {"ok": True}
