"""拆解产物（bundle）校验与入库。

bundle 分两种，由内容自动识别：
- 目录级 catalog-bundle：book + units（课本/教辅的目录索引，课本即『纲』）
- 题目级 question-bundle：book + questions（试卷/教辅的题目）

入库按三表模型（见 docs/数据模型与实施决策.md）：
books / import_batches / questions / question_sources
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from jsonschema import Draft202012Validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import LIBRARY_DIR, SCHEMA_DIR
from ..models import Book, ImportBatch, Lesson, PageAsset, Question, QuestionSource, Unit
from . import identity as id_svc
from . import scope as scope_svc

_VALIDATORS: dict[str, Draft202012Validator] = {}

# 从标题抽取期次的顺序：XX年 → 20XX-20XX学年 → 20XX-20XX学年度
_YEAR_PATTERN = re.compile(r"(20\d{2})\s*[-—－~至]\s*(20\d{2})\s*学?年?度?")
_SINGLE_YEAR = re.compile(r"(20\d{2})\s*年")


def _inline_catalog_refs(node, catalog_defs: dict) -> None:
    """把 question-bundle 里对 catalog-bundle 的 $ref 替换为内联定义。"""
    if isinstance(node, dict):
        if node.get("$ref") == "catalog-bundle.schema.json#/$defs/book":
            node.clear()
            node.update(catalog_defs["book"])
            return
        for v in node.values():
            _inline_catalog_refs(v, catalog_defs)
    elif isinstance(node, list):
        for v in node:
            _inline_catalog_refs(v, catalog_defs)


def _validator(name: str) -> Draft202012Validator:
    if name not in _VALIDATORS:
        catalog = json.loads((SCHEMA_DIR / "catalog-bundle.schema.json").read_text(encoding="utf-8"))
        schema = json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))
        _inline_catalog_refs(schema, catalog["$defs"])
        Draft202012Validator.check_schema(schema)
        _VALIDATORS[name] = Draft202012Validator(schema)
    return _VALIDATORS[name]


def detect_kind(data: dict) -> str:
    if "questions" in data:
        return "question"
    if "units" in data:
        return "catalog"
    raise ValueError("无法识别 bundle 类型：缺少 questions 或 units 字段")


def validate_bundle(data: dict) -> str:
    kind = detect_kind(data)
    validator = _validator(f"{kind}-bundle.schema.json")
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        msgs = ["%s: %s" % ("/".join(map(str, e.path)) or "<root>", e.message) for e in errors[:10]]
        raise ValueError("bundle 校验失败：\n" + "\n".join(msgs))
    return kind


def extract_doc_date(title: str | None) -> str | None:
    """从标题抽取期次日期。抽不到返回 None，由调用方决定手动输入或回退导入时间。"""
    if not title:
        return None
    m = _YEAR_PATTERN.search(title)
    if m:
        return f"{m.group(1)}-01-01"
    m = _SINGLE_YEAR.search(title)
    if m:
        return f"{m.group(1)}-01-01"
    return None


def _book_key(meta: dict) -> tuple:
    return (meta["title"], meta["publisher"], meta["subject"],
            meta["grade"], meta["semester"], meta["edition_year"],
            meta.get("source_file") or "")


def _get_or_create_book(session: Session, meta: dict) -> Book:
    source_file = meta.get("source_file") or ""
    stmt = select(Book).where(
        Book.title == meta["title"], Book.publisher == meta["publisher"],
        Book.subject == meta["subject"], Book.grade == meta["grade"],
        Book.semester == meta["semester"], Book.edition_year == meta["edition_year"],
        Book.source_file == source_file)
    book = session.scalar(stmt)
    if book is None:
        book = Book(
            role=meta["role"], subject=meta["subject"], grade=meta["grade"],
            semester=meta["semester"], publisher=meta["publisher"],
            edition_year=meta["edition_year"], title=meta["title"],
            source_file=source_file,
            doc_date=meta.get("doc_date") or extract_doc_date(meta.get("title")),
            description=meta.get("description"),
        )
        session.add(book)
        session.flush()
    else:
        # 只补不覆盖：已有期次不被空值冲掉
        if meta.get("doc_date") and not book.doc_date:
            book.doc_date = meta["doc_date"]
        elif not book.doc_date:
            book.doc_date = extract_doc_date(meta.get("title"))
        if meta.get("description"):
            book.description = meta["description"]
        if meta.get("role") and book.role != meta["role"]:
            book.role = meta["role"]
    return book


def _get_or_create_batch(session: Session, book: Book, meta: dict) -> ImportBatch:
    source_file = meta.get("source_file") or ""
    stmt = select(ImportBatch).where(
        ImportBatch.book_id == book.id, ImportBatch.source_file == source_file)
    batch = session.scalar(stmt)
    doc_kind = meta.get("doc_kind") or {
        "textbook": "catalog", "workbook": "workbook",
        "lecture": "lecture", "self_made": "paper", "paper_set": "paper",
    }.get(meta.get("role") or "", "paper")
    if batch is None:
        batch = ImportBatch(
            book_id=book.id, doc_kind=doc_kind, source_file=source_file,
            doc_date=book.doc_date, imported_at=datetime.now(timezone.utc),
        )
        session.add(batch)
        session.flush()
    else:
        batch.imported_at = datetime.now(timezone.utc)
        if book.doc_date:
            batch.doc_date = book.doc_date
    return batch


def _save_image(book_key: str, idx: int, item: dict, source_dir: Path | None,
                content_key: str = "") -> dict:
    """把 bundle 里的图片落库到 data/library，返回 {path, caption?}。

    文件名用内容哈希而非序号：重跑拆解时按序命名会覆盖旧图，
    使已出试卷里固化的题图变成另一道题。
    """
    caption = item.get("caption")
    out: dict = {}
    if caption:
        out["caption"] = caption

    def _store(raw: bytes, ext: str) -> str:
        digest = hashlib.sha256(raw).hexdigest()[:16]
        rel_dir = Path("images") / re.sub(r'[\\/:*?"<>| ]', "_", book_key)
        abs_dir = LIBRARY_DIR / rel_dir
        abs_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{digest}.{ext}"
        target = abs_dir / fname
        if not target.exists():
            target.write_bytes(raw)
        # 统一用正斜杠入库：这个值既是 URL 片段（/api/images/...）也是
        # PDF 导出时 file:// 路径的拼装材料，Windows 反斜杠会让两者都失效。
        return (rel_dir / fname).as_posix()

    if item.get("data_url"):
        m = re.match(r"data:image/(\w+);base64,(.+)", item["data_url"], re.S)
        if not m:
            raise ValueError("images[].data_url 格式非法")
        ext = "jpg" if m.group(1) in ("jpeg", "jpg") else m.group(1)
        try:
            raw = base64.b64decode(m.group(2))
        except binascii.Error as e:
            raise ValueError(f"images[{idx}] base64 解码失败: {e}") from e
        out["path"] = _store(raw, ext)
        return out

    if item.get("path"):
        p = Path(item["path"])
        if not p.is_absolute() and source_dir:
            p = source_dir / p
        if p.exists() and source_dir is not None:
            out["path"] = _store(p.read_bytes(), p.suffix.lstrip(".") or "png")
        else:
            out["path"] = item["path"]  # 路径不存在时原样保留，待人工补
    return out


def _import_catalog(session: Session, data: dict, source_dir: Path | None) -> dict:
    book = _get_or_create_book(session, data["book"])
    existing_units = {u.seq: u for u in session.scalars(
        select(Unit).where(Unit.book_id == book.id)).all()}
    seen_seqs = set()
    for u in data["units"]:
        seen_seqs.add(u["seq"])
        unit = existing_units.get(u["seq"])
        if unit is None:
            unit = Unit(book_id=book.id, seq=u["seq"], name=u["name"])
            session.add(unit)
        unit.name = u["name"]
        unit.description = u.get("description")
        unit.knowledge_points = u.get("knowledge_points", [])
        session.flush()
        want_lessons = {l["seq"]: l for l in u.get("lessons", [])}
        have_lessons = {l.seq: l for l in session.scalars(
            select(Lesson).where(Lesson.unit_id == unit.id)).all()}
        for seq, l in want_lessons.items():
            if seq in have_lessons:
                have_lessons[seq].name = l["name"]
                have_lessons[seq].pages = l.get("pages")
            else:
                session.add(Lesson(unit_id=unit.id, seq=seq, name=l["name"], pages=l.get("pages")))
        for seq in set(have_lessons) - set(want_lessons):
            session.delete(have_lessons[seq])
        for p in u.get("pages", []):
            session.add(PageAsset(book_id=book.id, unit_id=unit.id,
                                  page_no=p.get("page_no"), kind=p.get("kind", "scan"),
                                  path=p["path"], note=p.get("note")))
    for seq in set(existing_units) - seen_seqs:
        session.delete(existing_units[seq])
    session.flush()
    return {"book_id": book.id, "units": len(data["units"]), "role": book.role}


def _norm_qno(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _import_questions(session: Session, data: dict, source_dir: Path | None) -> dict:
    meta = data["book"]
    book = _get_or_create_book(session, meta)
    batch = _get_or_create_batch(session, book, meta)

    textbook = None
    if data.get("source_textbook_title"):
        textbook = session.scalar(select(Book).where(
            Book.role == "textbook", Book.title == data["source_textbook_title"]))
    if textbook is None:
        textbook = scope_svc.find_textbook(
            session, meta["subject"], meta["grade"], meta["semester"],
            publisher=meta["publisher"] if meta["publisher"] in scope_svc.AUTO_MATCH_PUBLISHERS else None)
    kp_index = scope_svc.build_kp_index(textbook) if textbook else {}

    questions = data["questions"]
    stats = id_svc.ImportStats()
    for idx, q in enumerate(questions, start=1):
        q = dict(q)
        q["question_no"] = _norm_qno(q.get("question_no"))
        q["seq_in_batch"] = q.get("seq_in_batch") or idx

        status, unit_id, reason = scope_svc.classify(
            q.get("knowledge_points") or [], kp_index, unit_hint=q.get("unit_hint"))
        if q.get("scope_status"):
            status, reason = q["scope_status"], q.get("scope_reason", reason)
            if unit_id is None and q.get("unit_hint") and kp_index:
                for u in kp_index.values():
                    hint = q["unit_hint"]
                    if (hint.get("seq") and u["unit_seq"] == hint["seq"]) or \
                       (hint.get("name") and u["unit_name"] == hint["name"]):
                        unit_id = u["unit_id"]
                        break

        images = [_save_image(meta["title"], i, item, source_dir)
                  for i, item in enumerate(q.get("images", []))]

        content_hash = id_svc.compute_content_hash(meta["subject"], meta["grade"], q)
        kind, hit_q, hit_source = id_svc.classify(
            session, batch, q, meta["subject"], meta["grade"],
            batch_size=len(questions))

        # stem_html 是外部输入，落库前必须清洗（服务端第一道防线）
        from .sanitize import sanitize_stem_html

        values = {
            "stem": q["stem"],
            "stem_html": sanitize_stem_html(q.get("stem_html")),
            "options": q.get("options"),
            "analysis": q.get("analysis"),
            "q_type": q["q_type"],
            "difficulty": q.get("difficulty", 3),
            "knowledge_points": q.get("knowledge_points") or [],
            "images": images,
            "content": q.get("content"),
            "content_format": q.get("content_format") or "text",
        }

        # ---- 幂等重导：什么都不动，只补可能新增的答案
        if kind == id_svc.IDEMPOTENT:
            stats.skipped += 1
            if id_svc.apply_answer(hit_source, q):
                _recalc(session, hit_q)
            continue

        # ---- 身份未变，但题号/页码或附属字段变了：只同步，不新建题目
        if kind == id_svc.SLOT_SYNC:
            if hit_source is not None:
                new_no = q.get("question_no")
                if hit_source.question_no != new_no:
                    # 题号修正：先释放旧槽位再写新值，避免与唯一索引冲突
                    hit_source.unbound = 1
                    session.flush()
                    hit_source.question_no = new_no
                    hit_source.unbound = 0
                hit_source.source_page = q.get("source_page") or hit_source.source_page
                hit_source.seq_in_batch = q.get("seq_in_batch") or hit_source.seq_in_batch
            if hit_q is not None:
                id_svc.apply_detail(hit_q, values)
                if id_svc.apply_answer(hit_source, q):
                    _recalc(session, hit_q)
            stats.skipped += 1
            continue

        # ---- 身份变了但不可自动覆盖：保留旧内容，新内容入待复核
        if kind == id_svc.HIGH_RISK:
            id_svc.raise_review(
                session, "high_risk_revision", hit_q, hit_source, q,
                current=id_svc.question_snapshot(hit_q),
                note="内容差异涉及公式/图片，或来源为 OCR，需人工确认")
            stats.review += 1
            stats.warnings.append(
                f"第 {idx} 题（题号 {q['question_no'] or '无'}）内容变更需人工复核")
            continue

        # ---- 内容完全不像：判为两道题。旧来源行让出槽位，新题插入并待确认
        if kind == id_svc.MISPLACED:
            if hit_source is not None:
                hit_source.unbound = 1
                session.flush()
            new_q = _make_question(meta, values, content_hash, q, unit_id, status, reason)
            session.add(new_q)
            session.flush()
            src = _make_source(session, batch, new_q, q)
            id_svc.raise_review(
                session, "suspected_misplacement", new_q, src, q,
                current=id_svc.question_snapshot(hit_q),
                note=f"题号 {q['question_no']} 命中旧题但内容差异过大，已按新题插入")
            _recalc(session, new_q)
            stats.misplaced += 1
            stats.warnings.append(f"第 {idx} 题题号冲突且内容差异大，已拆为两题待确认")
            continue

        # ---- 新题
        if kind == id_svc.NEW:
            new_q = _make_question(meta, values, content_hash, q, unit_id, status, reason)
            session.add(new_q)
            session.flush()
            _make_source(session, batch, new_q, q)
            _recalc(session, new_q)
            stats.new += 1
            continue

        # ---- 内容修订（纯文字、确定性来源）：原地更新
        if kind == id_svc.REVISION:
            id_svc.apply_content(hit_q, values)
            hit_q.content_hash = content_hash
            if hit_source is not None:
                id_svc.apply_answer(hit_source, q)
            if q.get("scope_status") and hit_q.status == "draft":
                # 仅未审核的题接受 bundle 给的显式对纲结论；已确认的不动
                hit_q.scope_status = q["scope_status"]
                hit_q.scope_reason = q.get("scope_reason") or hit_q.scope_reason
            _recalc(session, hit_q)
            stats.updated += 1
            continue

        # ---- 同一题的另一个来源：仅新增来源行
        if kind == id_svc.SOURCE_MERGE:
            src = _make_source(session, batch, hit_q, q)
            # 同一道题可能在不同单元的页面出现，知识点取并集而不是丢弃
            merged_kps = list(dict.fromkeys(
                list(hit_q.knowledge_points or []) + list(q.get("knowledge_points") or [])))
            if merged_kps != list(hit_q.knowledge_points or []):
                hit_q.knowledge_points = merged_kps
            _recalc(session, hit_q)
            stats.merged += 1
            continue

    session.flush()
    batch.question_count = len(questions)
    return {
        "book_id": book.id,
        "batch_id": batch.id,
        "textbook_id": textbook.id if textbook else None,
        **stats.as_dict(),
    }


def _make_question(meta: dict, values: dict, content_hash: str, q: dict,
                   unit_id, status: str, reason: str | None) -> Question:
    """按契约组装一条新题。"""
    return Question(
        subject=meta["subject"], grade=meta["grade"], semester=meta["semester"],
        answer_status=q.get("answer_status") or
                     ("present" if (q.get("answer") or "").strip() else "missing"),
        answer_image=q.get("answer_image"),
        unit_id=unit_id, scope_status=status, scope_reason=reason,
        status=q.get("status", "draft"),
        content_hash=content_hash,
        source_project=q.get("source_project"),
        source_question_id=q.get("source_question_id"),
        tags=q.get("tags") or [],
        **values,
    )


def _recalc(session: Session, question: Question) -> None:
    """重算派生答案。

    注意不能调用 session.refresh()：那会把尚未 flush 的字段修改全部丢弃，
    导致刚写入的题干/答案被静默回滚。
    """
    from .answers import derive_answer

    if question.id is None:
        session.flush()
    # 关系集合需要显式加载；flush 后 ORM 会按需重查，不影响已修改的标量字段
    _ = question.sources
    derive_answer(session, question)


def _make_source(session: Session, batch: ImportBatch, question: Question,
                 q: dict) -> QuestionSource:
    """新增一条来源行，并写入该来源的答案。"""
    src = QuestionSource(
        question_id=question.id,
        batch_id=batch.id,
        question_no=q.get("question_no"),
        source_page=q.get("source_page"),
        seq_in_batch=q.get("seq_in_batch"),
        doc_date=batch.doc_date,
        answer=q.get("answer") or "",
        answer_image=q.get("answer_image"),
        answer_status=q.get("answer_status") or
                      ("present" if (q.get("answer") or "").strip() else "missing"),
    )
    session.add(src)
    session.flush()
    return src


def import_bundle(session: Session, data: dict,
                  source_dir: Path | None = None) -> dict:
    """校验并导入一个 bundle。返回统计信息；调用方负责 commit/rollback。"""
    kind = validate_bundle(data)
    if kind == "catalog":
        result = _import_catalog(session, data, source_dir)
    else:
        result = _import_questions(session, data, source_dir)
    result["kind"] = kind
    return result


def import_bundle_file(session: Session, path: str | Path) -> dict:
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    return import_bundle(session, data, source_dir=p.parent)
