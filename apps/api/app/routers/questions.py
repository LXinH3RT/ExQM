import base64
import binascii
import hashlib
import re

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Book, ImportBatch, KPDef, Question, QuestionSource, Unit
from ..schemas import QuestionOut, QuestionPatch
from ..services import identity as id_svc
from ..services import qtypes as qtypes_svc
from ..services import scope as scope_svc

router = APIRouter(prefix="/api/questions", tags=["questions"])

IDENTITY_FIELDS = id_svc.IDENTITY_FIELDS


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
    out.source_titles = list(dict.fromkeys(out.source_titles))
    if q.unit:
        out.unit_name = q.unit.name
        out.unit_seq = q.unit.seq
    out.answer_images = _answer_images_of(q)
    status, admitted = scope_svc.effective_scope(
        q.scope_computed, q.scope_override, q.scope_status)
    out.scope_status = status
    out.scope_admitted = admitted
    out.scope_unmatched = [str(x) for x in (q.scope_unmatched or [])] or None
    out.scope_alias_suggestions = _scope_alias_suggestions(q, session)
    return out


def _scope_alias_suggestions(q: Question, session: Session) -> list[dict] | None:
    """把 `scope_reason` 里的「近似命中：A≈B」拆成可一键登记的候选。

    `kp_alias` 表建好之后，审核页需要让人把「A 其实是 B」确认下来永久生效。
    近似命中的对照已经写在 reason 里（`_approximate_reason` 生成），这里
    只做结构化解析并查出 B 的 `kp_id`，避免前端解析文案。
    """
    reason = q.scope_reason or ""
    marker = "近似命中："
    if marker not in reason:
        return None
    tail = reason.split(marker, 1)[1]
    for sep in ("）", "；"):
        tail = tail.split(sep, 1)[0]
    out: list[dict] = []
    for pair in tail.split("、"):
        if "≈" not in pair:
            continue
        alias, canonical = (s.strip() for s in pair.split("≈", 1))
        if not alias or not canonical:
            continue
        kp = session.scalar(select(KPDef).where(KPDef.name == canonical))
        if kp is not None:
            out.append({"alias": alias, "canonical": canonical, "kp_id": kp.id})
    return out or None


def _answer_images_of(q: Question) -> list[str]:
    """这道题的答案图。以 `answer_images` 数组为准。

    `answer_images`（数组，1.1.12 起）与 `answer_image`（单张，历史遗留）
    的关系是**迁移前 / 迁移后**，不是「两个都要算」。

    ## 早先的合并规则会导致删掉的图复活

    原先写的是「数组为准，但单图有值就插到最前」。配合 `derive_answer`
    把来源行的旧图写回 `answer_image`，后果是：用户删掉某张图 → 数组变短 →
    单图列里的那张又被插回来，还带着「最早确认」的身份。**删了等于没删。**

    现在只有数组**为空**时才用单图兜底——那是给「从没写过数组的老数据」
    用的。一旦数组有内容，就完全信它。
    """
    images = [str(x) for x in (q.answer_images or []) if str(x).strip()]
    if images:
        return images
    single = (q.answer_image or "").strip()
    return [single] if single else []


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
    formula_missing: bool | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
):
    stmt = select(Question)
    count_stmt = select(func.count()).select_from(Question)
    conds = []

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

    if formula_missing:
        from ..services.word_placeholder import FORMULA_PLACEHOLDER  # noqa: PLC0415

        marker = f"%{FORMULA_PLACEHOLDER}%"
        conds.append(
            Question.stem.like(marker)
            | Question.stem_html.like(marker)
        )

    if conds:
        stmt = stmt.where(*conds)
        count_stmt = count_stmt.where(*conds)

    if kp:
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


@router.get("/counts")
def counts(db: Session = Depends(get_db)):
    """待审核页各栏目的**真实总数**（不是某一页的长度）。

    ## 为什么需要这个端点

    待审核页此前用 `page_size=200` 拉全量，徽标数字直接取数组长度。
    后端单页上限就是 200，于是题多时：

        徽标显示 200，实际有 250 道卡在 draft 里进不了组卷池

    用户以为「都确认完了」，而那 50 道永远不会被处理——**这是会直接导致
    组卷抽不到题的缺陷**，且界面上看不出任何异常。

    一次返回四个计数比反复翻页快得多（SQLite 上毫秒级），也不会因为
    分页参数改动而再次失真。
    """
    from ..models import ReviewQueue

    draft = db.scalar(select(func.count()).select_from(Question)
                      .where(Question.status == "draft")) or 0
    formula_missing = db.scalar(
        select(func.count()).select_from(Question)
        .where(func.coalesce(Question.stem_html, "").like("%〔公式待补〕%"))) or 0
    suspect = db.scalar(select(func.count()).select_from(Question)
                        .where(Question.scope_computed == "suspect")) or 0
    pending_scope = db.scalar(select(func.count()).select_from(Question)
                              .where(Question.scope_computed == "pending")) or 0
    review = db.scalar(select(func.count()).select_from(ReviewQueue)
                       .where(ReviewQueue.resolved_at.is_(None))) or 0
    quarantined = db.scalar(
        select(func.count()).select_from(ReviewQueue)
        .where(ReviewQueue.resolved_at.is_(None),
               ReviewQueue.kind == "bad_question")) or 0

    return {
        "draft": draft,
        "formula_missing": formula_missing,
        "suspect": suspect,
        "pending_scope": pending_scope,
        "review": review,
        "quarantined": quarantined,
    }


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


@router.get("/{question_id}/answer-source-pages")
def answer_source_pages(question_id: int, db: Session = Depends(get_db)):
    """列出这道题所属卷子的**整页图**，供「从卷面选答案图」使用。

    ## 为什么需要这个端点

    原答案图只能靠本地上传，用户手上往往没有单独裁好的图片，有的是那份
    卷子的扫描页。整页图本来就随拆解一起入库（`page_assets`），这里把它
    暴露出来，前端就能直接点选、裁切，不必让用户先去截图。

    ## 返回什么

    每题可能有多份来源（同一题在不同卷子里出现），所以按来源分别列。
    每页带上 URL 与页码，前端据此渲染缩略图。

    `page_assets.path` 存的是相对资料库的路径，URL 统一走
    `/api/images/<path>`（与题内嵌图同一套协议）。
    """
    from ..models import PageAsset

    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "题目不存在")

    sources = sorted(q.sources, key=lambda s: (s.doc_date or "", s.id),
                     reverse=True)
    out = []
    for source in sources:
        if source.unbound or source.batch is None:
            continue
        book_id = source.batch.book_id
        pages = list(db.scalars(
            select(PageAsset)
            .where(PageAsset.book_id == book_id)
            .order_by(PageAsset.page_no, PageAsset.id)).all())
        out.append({
            "source_id": source.id,
            "batch_id": source.batch_id,
            "book_id": book_id,
            "book_title": source.batch.book.title if source.batch.book else "",
            "question_no": source.question_no,
            "source_page": source.source_page,
            "pages": [
                {
                    "id": p.id,
                    "page_no": p.page_no,
                    "kind": p.kind,
                    "url": "/api/images/" + p.path.lstrip("/"),
                }
                for p in pages
            ],
        })
    return {"question_id": q.id, "sources": out}


@router.patch("/{question_id}", response_model=QuestionOut)
def patch_question(question_id: int, patch: QuestionPatch, db: Session = Depends(get_db)):
    """逐字段修改一道题。

    这个端点**不是**一个通用的 setattr 通道。有两类字段必须特殊对待，
    否则会写进一个「看起来正常、但从此抽不到也导不对」的坏状态：

    1. **身份字段**（`stem` / `q_type` / `options`）。三者是 `content_hash`
       的输入。直接 setattr 会让库里的哈希停留在旧内容上，后果有两个方向：
       - 题库里多一道题：下次重导同样的内容，算出的哈希与库里不同，
         被判为 NEW，同一道题进库两遍；
       - 人工改动被覆盖：判为 REVISION 后导入端原地覆盖题面。
       因此这里必须**归一题型 + 重算哈希 + 查唯一约束 + 打人工编辑标记**。
    2. **枚举字段**（`status` / `scope_status` / `answer_status`）。组卷池的
       筛选条件是 `status=='confirmed'` 且 `scope_status in ('ok','extension')`。
       写进 `Confirmed` 这种笔误不会报错，那道题就永久抽不到——
       界面上只是一道正常的题，没有任何提示。

    另外 `stem_html` 是外部输入，落库前必须清洗（与导入路径同源），
    否则 PATCH 就是绕过服务端清洗的第二入口。
    """
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "题目不存在")
    data = patch.model_dump(exclude_unset=True)

    _validate_enums(data)

    difficulty_changed = ("difficulty" in data
                          and data["difficulty"] != q.difficulty)

    answer = data.pop("answer", None)
    answer_image = data.pop("answer_image", None)
    answer_images = data.pop("answer_images", None)
    answer_crops = data.pop("answer_crops", None)
    answer_status = data.pop("answer_status", None)

    if answer_images is not None:
        if not isinstance(answer_images, list):
            raise HTTPException(400, "answer_images 必须是字符串数组")
        cleaned = [str(x).strip() for x in answer_images if str(x).strip()]
        _check_answer_image_size(cleaned)
        cleaned = _persist_answer_images(cleaned)
        data["answer_images"] = cleaned
        data["answer_image"] = cleaned[0] if cleaned else None
        if answer_status is None:
            answer_status = "present" if cleaned else "missing"
        data["answer_status"] = answer_status

    _apply_scope_intent(q, data)

    if data.get("unit_id") is not None:
        unit = db.get(Unit, data["unit_id"])
        if unit is None:
            raise HTTPException(400, "目标单元不存在")

    _validate_content(q, data)
    touched_identity = sorted(
        k for k in IDENTITY_FIELDS if k in data and data[k] != getattr(q, k))
    stem_changed = "stem" in data and data["stem"] != q.stem

    for k, v in data.items():
        setattr(q, k, v)

    if "knowledge_points" in data:
        scope_svc.sync_question_kp(db, q)

    if "stem_html" in data:
        from ..services.sanitize import sanitize_stem_html

        q.stem_html = sanitize_stem_html(q.stem_html)
    elif stem_changed:
        q.stem_html = None

    if touched_identity:
        id_svc.mark_manual_edit(q, touched_identity)
        id_svc.refresh_identity(q)
        _ensure_unique_content(db, q)

    if answer is not None or answer_image is not None or answer_status is not None:
        from ..services.answers import apply_answer_to_source

        primary = next((s for s in sorted(q.sources, key=lambda s: (s.doc_date or "", s.id), reverse=True)
                        if not s.unbound), None)
        if primary is None:
            if answer is not None or answer_images is not None:
                raise HTTPException(
                    409,
                    "这道题还没有任何来源记录，无法直接保存答案。"
                    "答案存在「来源行」上（题号属于某次出现，而不是题目本身），"
                    "没有来源行就没有地方可存。"
                    "请先在「资料库」里导入它所属的卷子，或用「补答案」页按批次回填。")
            if answer_status:
                q.answer_status = answer_status
        else:
            primary_image = answer_image
            if primary_image is None and data.get("answer_images"):
                primary_image = data["answer_images"][0]
            apply_answer_to_source(
                db, primary,
                answer if answer is not None else primary.answer,
                primary_image,
                answer_status)

    if answer_images is not None:
        q.answer_images = data["answer_images"]
        q.answer_image = data["answer_image"]
    if answer_crops is not None:
        if not isinstance(answer_crops, list):
            raise HTTPException(400, "answer_crops 必须是对象数组")
        cleaned_crops = []
        for item in answer_crops:
            if not isinstance(item, dict):
                continue
            rect = {k: item.get(k) for k in ("x", "y", "w", "h")}
            if any(not isinstance(v, (int, float)) for v in rect.values()):
                continue
            cleaned_crops.append({
                "image": str(item.get("image") or ""),
                "url": str(item.get("url") or ""),
                **{k: int(v) for k, v in rect.items()},
            })
        q.answer_crops = cleaned_crops

    rescoped = _rescope_after_edit(db, q, data)

    if difficulty_changed:
        from ..services import difficulty as diff_svc

        diff_svc.record_label(db, q, data["difficulty"])

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            409, "改动后的内容与库中另一道题完全相同（同学科同年级内按内容去重）。"
                 "常见原因：先删后建同一道题、或把两道题改成了同一内容。")
    db.refresh(q)
    out = _serialize(q, db)
    if rescoped is not None:
        out.rescope = rescoped
    return out


def _rescope_after_edit(db: Session, q: Question, data: dict) -> dict | None:
    """改完知识点/单元后**立即重新对纲**，返回前后对照。

    ## 为什么必须自动做

    原先只有「疑似超纲」页面上那个全量 `重新对纲` 按钮会重判。于是用户在
    待审核页把一道题的知识点改对之后，`scope_status` 仍停在上一次的结论上
    （通常是 `suspect`），那道题**改对了却抽不到**——组卷池要求
    `scope_status in ('ok','extension')`。用户看不出原因，只能去另一个
    页面点一次全量重判才知道已经好了。

    ## 什么时候重判

    - 知识点变了 → 一定重判（对纲的唯一输入就是知识点）；
    - 单元变了 → 一定重判（单元归属影响 `unit_id` 的默认值）；
    - 用户**显式**改了 `scope_status` → 不重判，尊重人工结论。

    最后一条是刻意的：人工把一道题标成 `extension`（提优）或 `pending`
    之后，自动重判会把它改回 `ok`/`suspect`，等于把人的判断抹掉。
    `rescope` 端点同样跳过 `extension`。

    ## 与全量重判的分工

    这里只动**这一道题**，且只在相关字段变化时。全量按钮仍然保留——判据
    本身改进之后（比如这次加的同义匹配），库里已有的题不会自动跟着变，
    那时才需要一次全量重判。
    """
    from ..services import scope as scope_svc

    if "scope_status" in data:
        return None
    if "knowledge_points" not in data and "unit_id" not in data:
        return None

    before, _before_ok = scope_svc.effective_scope(
        q.scope_computed, q.scope_override, q.scope_status)

    index = scope_svc.build_scope_index(db, q.subject, q.grade, q.semester)
    detail = scope_svc.classify_detail(
        q.knowledge_points or [], index,
        grade=q.grade, semester=q.semester,
        aliases=scope_svc.build_alias_index(db))

    if "unit_id" not in data and detail["unit_id"] is not None:
        q.unit_id = detail["unit_id"]

    q.scope_computed = detail["status"]
    q.scope_unmatched = detail["unmatched"] or None
    if q.scope_override is None and q.scope_status != scope_svc.EXTENSION:
        q.scope_status = detail["status"]
    q.scope_reason = detail["reason"]

    after, _after_ok = scope_svc.effective_scope(
        q.scope_computed, q.scope_override, q.scope_status)
    return {"from": before, "to": after, "reason": detail["reason"]}


_ANSWER_IMAGE_MIME = {
    "jpeg": "jpg",
    "jpg": "jpg",
    "png": "png",
    "webp": "webp",
    "gif": "gif",
}


def _persist_answer_images(images: list[str]) -> list[str]:
    """把内联 data URL 落盘，返回 `images/answers/<hash>.<ext>` 路径。

    ## 为什么不能原样存进字段

    早先 `answer_images` 允许直接存整段 `data:image/jpeg;base64,...`。两处都错。

    **体积**：一张手机原图（5–20 MB）会让**单行**膨胀到几十 MB。备份是整库
    拷贝、导出是逐行序列化、列表查询要读这一列——全被拖慢，而界面上一切
    正常，用户无感。

    **一致性**：题目内嵌图早就走 `images/<hash>.<ext>` + `/api/images/...`
    提供，只有答案图还在内联。两套协议意味着两套上限、两套清理逻辑，
    导出 bundle 时内联那套根本带不走。

    ## 复用题目图那套落盘规则

    文件名用内容哈希（不是序号）：重传同一张图不产生两份，重跑拆解也不
    覆盖旧图。扩展名只允许位图——`_save_image` 的说明里记过一次真实漏洞：
    `data:image/svg+xml` 落成 `.svg` 后，浏览器直接打开那个 URL 会执行
    SVG 里的脚本，且与本站同源。

    只处理 `data:` 开头的项；已经是 `images/...` 相对路径的原样保留。
    """
    from urllib.parse import unquote

    from ..config import LIBRARY_DIR

    out: list[str] = []
    for idx, item in enumerate(images, 1):
        if not item.startswith("data:"):
            out.append(item)
            continue

        match = re.match(r"data:image/([\w.+-]+);base64,(.+)", item, re.S)
        if not match:
            raise HTTPException(400, f"第 {idx} 张答案图不是合法的 data URL")

        mime = match.group(1).lower()
        if mime not in _ANSWER_IMAGE_MIME:
            raise HTTPException(
                415, f"第 {idx} 张答案图格式 {mime} 不支持。"
                     "只接受 JPEG / PNG / WebP / GIF。")

        try:
            raw = base64.b64decode(unquote(match.group(2)), validate=True)
        except (ValueError, binascii.Error):
            raise HTTPException(400, f"第 {idx} 张答案图 base64 解码失败")

        if not raw:
            raise HTTPException(400, f"第 {idx} 张答案图是空文件")

        rel_dir = Path("images") / "answers"
        abs_dir = LIBRARY_DIR / rel_dir
        digest = hashlib.sha256(raw).hexdigest()[:16]
        target = abs_dir / f"{digest}.{_ANSWER_IMAGE_MIME[mime]}"
        if not target.exists():
            abs_dir.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)

        out.append((rel_dir / target.name).as_posix())

    return out


MAX_ANSWER_IMAGE_CHARS = 1_400_000

MAX_ANSWER_IMAGES = 12


def _check_answer_image_size(images: list[str]) -> None:
    """答案图体积上限。内联 data URL 会把单行撑到几十 MB。

    ## 为什么必须挡

    答案图可以走内联 data URL 直接存进 `answer_images` 字段。前端若不压缩，
    一张手机原图（5–20 MB）会让**单行**膨胀到几十 MB——备份、导出、列表
    查询全部受影响，而界面上一切正常，用户无感。

    上限 1.4M 字符 ≈ 1 MB 二进制（base64 膨胀约 1.33 倍）。前端的压缩目标
    是 1600px / JPEG 0.85，正常裁切图远低于此。

    只检查 `data:` 开头的项：资料库路径（`images/xxx.png`）本来就已落盘，
    长度只是路径本身。
    """
    if len(images) > MAX_ANSWER_IMAGES:
        raise HTTPException(
            413, f"答案图最多 {MAX_ANSWER_IMAGES} 张，当前 {len(images)} 张。"
                 "请合并或删掉多余的图后重试。")

    for idx, item in enumerate(images, 1):
        if item.startswith("data:") and len(item) > MAX_ANSWER_IMAGE_CHARS:
            size_mb = len(item) / 1_400_000
            raise HTTPException(
                413, f"第 {idx} 张答案图过大（约 {size_mb:.1f} MB），"
                     "超过 1 MB 上限。请重新截图或裁切后再上传。")


def _apply_scope_intent(q: Question, data: dict) -> None:
    """把 PATCH 里的 `scope_status` 翻译成人工作出的决定。

    ## 为什么不能再直接写 `scope_status`

    拆成两列后，`scope_status` 是**兼容列**，真正的判据是
    `scope_computed`（自动结论）与 `scope_override`（人工决定）。

    用户在界面上点「标为提优」「放行」「排除」，表达的都是**人工决定**，
    必须写进 `scope_override`。直接写 `scope_status` 的话，下一次自动重判
    会把它覆盖掉——这正是拆分要解决的问题。

    映射：

        扩展端给的 extension  → override=extend（进池，显示为提优）
        人工给 ok / suspect   → override=include / exclude
        显式传 null / ""      → override 清空，回到纯自动结论
    """
    if "scope_status" not in data:
        return

    declared = data.pop("scope_status")

    if declared == scope_svc_module().EXTENSION:
        q.scope_override = "extend"
        data["scope_status"] = "ok"
        return
    if declared in (None, ""):
        q.scope_override = None
        data["scope_status"] = q.scope_computed or "pending"
        return
    if declared == "ok":
        q.scope_override = "include"
    elif declared == "suspect":
        q.scope_override = "exclude"
    else:
        q.scope_override = None
    data["scope_status"] = declared


def scope_svc_module():
    from ..services import scope as _scope

    return _scope


def _validate_enums(data: dict) -> None:
    """枚举字段的取值检查。报错里列出全部合法值，省得对着 422 猜。"""
    checks = (
        ("status", qtypes_svc.STATUS, "审核状态"),
        ("scope_status", qtypes_svc.SCOPE_STATUS, "对纲结论"),
        ("answer_status", qtypes_svc.ANSWER_STATUS, "答案状态"),
    )
    for key, allowed, label in checks:
        if key in data and data[key] not in allowed:
            raise HTTPException(
                400, f"{label}只能是 {'、'.join(allowed)} 之一，收到 {data[key]!r}")


def _validate_content(q: Question, data: dict) -> None:
    """内容字段的约束检查，与导入端的体检口径对齐。

    不在这里拦住的话，一道「单选题但只有一个选项」的题会正常入库，
    然后在任何用到选项的地方（卷面排版、组卷分节）表现为残缺。
    """
    from ..services import qtypes as qt

    stem = data.get("stem", q.stem)
    options = data.get("options", q.options)
    q_type = data.get("q_type", q.q_type)

    if "stem" in data and not (stem or "").strip():
        raise HTTPException(400, "题干不能为空")

    if "q_type" in data:
        compact = "".join((q_type or "").split())
        if not qt.is_accepted_q_type(compact):
            hint = qt.explain_rejected_q_type(compact)
            raise HTTPException(
                400, hint or f"题型只能是 {'、'.join(qt.TYPE_ORDER)} 之一，收到 {q_type!r}")
        data["q_type"] = q_type = qt.normalize_q_type(compact, options)

    resolved = q_type if q_type in qt.CANONICAL_TYPES else qt.normalize_q_type(
        q_type, options, None)
    if resolved in (qt.SINGLE, qt.MULTI) and len(options or []) < 2:
        raise HTTPException(
            400, f"{resolved}至少要两个选项，当前只有 {len(options or [])} 个")


def _ensure_unique_content(db: Session, q: Question) -> None:
    """改完身份字段后查唯一约束，把冲突挡在 commit 之前。

    冲突 409 而不是 400：这不是「参数写错了」，而是「与库里已有数据冲突」，
    调用方该做的是去合并或删掉其中一道，而不是改参数重试。
    """
    clash = db.scalar(select(Question).where(
        Question.subject == q.subject,
        Question.grade == q.grade,
        Question.content_hash == q.content_hash,
        Question.id != q.id,
    ))
    if clash is not None:
        raise HTTPException(
            409, f"改动后的题干/题型/选项与已有题目（id={clash.id}）完全相同，"
                 f"按内容去重规则不能并存。请改成另一道题，或直接使用已有那道。")


@router.post("/bulk")
def bulk_update(body: dict, db: Session = Depends(get_db)):
    """按筛选条件批量改题目的审核/对纲状态。

    存在的理由：拆解产物入库后一律是 `draft`，而组卷池只收 `confirmed`。
    一份卷子 25 题、四份就 99 题，逐题点「确认入池」不现实。

    参数命名为什么要 `set_` 前缀：目标值与筛选值是同一个字段。
    若都用 `status`，`{"status": "confirmed"}` 会既当目标又当筛选，
    结果是「把已经是 confirmed 的题改成 confirmed」——改了 0 条却不报错。
    """
    allowed_status = set(qtypes_svc.STATUS)
    allowed_scope = set(qtypes_svc.SCOPE_STATUS)

    raw_ids = body.get("ids")
    if raw_ids is None:
        raw_ids = []
    if not isinstance(raw_ids, list):
        raise HTTPException(400, "ids 必须是数组")
    ids: list[int] = []
    for i in raw_ids:
        if isinstance(i, bool):
            raise HTTPException(400, f"ids 里有非法的题目 id：{i!r}")
        try:
            ids.append(int(i))
        except (TypeError, ValueError):
            raise HTTPException(400, f"ids 里有非法的题目 id：{i!r}，必须是整数")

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


@router.post("/rescope")
def rescope(body: dict | None = None, db: Session = Depends(get_db)):
    """用当前判据重判一批题的对纲结论。

    存在的原因：对纲判据改善之后，**库里已有的题不会自动跟着变**。
    改了判据却让用户在待审核页逐条点，等于没修好——本地库实测有 6 道
    题因为「引用前面学期知识点」被判 suspect，新判据下全部应为 ok。

    默认只重判 `scope_status='suspect'` 的题：那是判据改善的受益者，
    也是用户最想清掉的一堆。`all_statuses=true` 时可全库重判。

    **只动 `scope_status` 与 `scope_reason`，不动 `unit_id`**：
    单元归属是人工可能调整过的信息，重判顺带把它改掉会让用户之前
    手工整理的成果消失。

    也不会把 `extension` 改回 ok：那是拆解方显式声明的，不是自动判出来的。
    """
    from ..models import Question as QuestionModel
    from ..services import scope as scope_svc

    body = body or {}
    if not isinstance(body, dict):
        raise HTTPException(400, "请求体必须是对象")
    all_statuses = bool(body.get("all_statuses"))
    raw_ids = body.get("ids")

    stmt = select(QuestionModel)
    if raw_ids is not None:
        if not isinstance(raw_ids, list):
            raise HTTPException(400, "ids 必须是数组")
        try:
            ids = [int(i) for i in raw_ids]
        except (TypeError, ValueError):
            raise HTTPException(400, "ids 里有非整数")
        if not ids:
            return {"matched": 0, "changed": 0, "details": []}
        stmt = stmt.where(QuestionModel.id.in_(ids))
    elif not all_statuses:
        stmt = stmt.where(QuestionModel.scope_status == "suspect")

    rows = db.scalars(stmt).all()

    alias_map = scope_svc.build_alias_index(db)
    indexes: dict[tuple, dict] = {}
    changed: list[dict] = []
    for q in rows:
        key = (q.subject, q.grade, q.semester)
        if key not in indexes:
            indexes[key] = scope_svc.build_scope_index(
                db, q.subject, q.grade, q.semester)
        detail = scope_svc.classify_detail(
            q.knowledge_points or [], indexes[key],
            grade=q.grade, semester=q.semester,
            aliases=alias_map)

        before, _ok = scope_svc.effective_scope(
            q.scope_computed, q.scope_override, q.scope_status)

        q.scope_computed = detail["status"]
        q.scope_unmatched = detail["unmatched"] or None
        if q.scope_override is None and q.scope_status != scope_svc.EXTENSION:
            q.scope_status = detail["status"]
        q.scope_reason = detail["reason"]

        after, _ok2 = scope_svc.effective_scope(
            q.scope_computed, q.scope_override, q.scope_status)
        if before != after:
            changed.append({
                "question_id": q.id,
                "from": before,
                "to": after,
                "reason": detail["reason"],
            })

    db.commit()
    return {
        "matched": len(rows),
        "changed": len(changed),
        "details": changed[:200],
    }


@router.delete("/{question_id}")
def delete_question(question_id: int, db: Session = Depends(get_db)):
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "题目不存在")
    db.delete(q)
    db.commit()
    return {"ok": True}
