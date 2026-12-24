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

from ..config import LIBRARY_DIR, MAX_IMAGE_BYTES, SCHEMA_DIR
from ..models import Book, ImportBatch, Lesson, PageAsset, Question, QuestionSource, Unit
from . import identity as id_svc
from . import roles as roles_svc
from . import scope as scope_svc

_VALIDATORS: dict[str, Draft202012Validator] = {}

_MIME_TO_EXT = {
    "png": "png",
    "jpeg": "jpg", "jpg": "jpg",
    "gif": "gif",
    "webp": "webp",
}

_ALLOWED_EXT = frozenset({"png", "jpg", "gif", "webp"})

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


def _precheck_qtypes(data: dict) -> None:
    """在任何 schema 校验之前，先指着题号说清题型该怎么改。

    为什么需要这一步：`计算题` 之外的旧名（口算、选择、作文题 …）已从
    schema 枚举里删除。含这些名字的 bundle 过不了校验，但 jsonschema
    只会报 `/questions/17/q_type: '口算' is not one of ['单选题', ...]`，
    既不说第几题是哪个题（题号是人看着卷子核对的依据），也不说该改什么。

    这一步**不改数据**，只在发现旧名时直接失败。静默改名会让拆解端
    以为自己的写法仍然有效，下次继续产出同样的东西。
    """
    from . import qtypes as qtypes_svc

    for i, q in enumerate(data.get("questions") or [], start=1):
        if not isinstance(q, dict):
            continue
        raw = q.get("q_type")
        if qtypes_svc.is_accepted_q_type(raw):
            continue
        hint = qtypes_svc.explain_rejected_q_type(raw)
        if not hint:
            continue
        label = q.get("question_no") or f"第 {i} 条"
        raise ValueError(f"题型需要改写：{label} —— {hint}")


def validate_bundle(data: dict) -> str:
    kind = detect_kind(data)
    if kind == "question":
        _precheck_qtypes(data)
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


def extract_exam_year(title: str | None) -> str | None:
    """从标题抽考学年份：`2026-2027` 优先，退化到单个 `2026`。

    与 `extract_doc_date` 用的正则一致，但用途不同：那个是给排序用的日期，
    这个是给资料库「按年份筛选」用的标签。抽不到返回 None——
    宁可留空按「未标注」筛，也不要猜一个错年份。
    """
    if not title:
        return None
    m = _YEAR_PATTERN.search(title)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m = _SINGLE_YEAR.search(title)
    if m:
        return m.group(1)
    return None


def _book_key(meta: dict) -> tuple:
    return (meta["title"], meta["publisher"], meta["subject"],
            meta["grade"], meta["semester"], meta["edition_year"],
            meta.get("source_file") or "")


def _get_or_create_book(session: Session, meta: dict) -> Book:
    source_file = meta.get("source_file") or ""
    role = roles_svc.normalize_role(meta.get("role"))
    stmt = select(Book).where(
        Book.title == meta["title"], Book.publisher == meta["publisher"],
        Book.subject == meta["subject"], Book.grade == meta["grade"],
        Book.semester == meta["semester"], Book.edition_year == meta["edition_year"],
        Book.source_file == source_file)
    book = session.scalar(stmt)
    if book is None:
        book = Book(
            role=role, subject=meta["subject"], grade=meta["grade"],
            semester=meta["semester"], publisher=meta["publisher"],
            edition_year=meta["edition_year"], title=meta["title"],
            source_file=source_file,
            doc_date=meta.get("doc_date") or extract_doc_date(meta.get("title")),
            exam_year=meta.get("exam_year") or extract_exam_year(meta.get("title")),
            description=meta.get("description"),
        )
        session.add(book)
        session.flush()
    else:
        if meta.get("doc_date") and not book.doc_date:
            book.doc_date = meta["doc_date"]
        elif not book.doc_date:
            book.doc_date = extract_doc_date(meta.get("title"))
        if not book.exam_year:
            book.exam_year = (meta.get("exam_year")
                              or extract_exam_year(meta.get("title")))
        if meta.get("description"):
            book.description = meta["description"]
        if book.role != role:
            book.role = role
    return book


def _get_or_create_batch(session: Session, book: Book, meta: dict) -> ImportBatch:
    source_file = meta.get("source_file") or ""
    stmt = select(ImportBatch).where(
        ImportBatch.book_id == book.id, ImportBatch.source_file == source_file)
    batch = session.scalar(stmt)
    doc_kind = roles_svc.normalize_doc_kind(
        meta.get("doc_kind") or roles_svc.doc_kind_for_role(meta.get("role")))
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


def _check_image_size(raw: bytes, idx: int, where: str) -> None:
    """单图大小上限。超限直接拒收。

    没有这道检查时，一份 bundle 可以塞进任意大的图片：
    base64 解码与写盘都在内存里过一遍，几个 GB 的数据足以把进程撑爆。
    """
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError(
            f"images[{idx}] 的图片（{where}）有 {len(raw) / 1024 / 1024:.1f} MB，"
            f"超过单图上限 {MAX_IMAGE_BYTES // 1024 // 1024} MB。"
            "请压缩后再投递。")


def _resolve_source_image(raw_path: str, idx: int,
                          source_dir: Path | None) -> Path:
    """把 bundle 里的图片路径解析成一个**确定在 source_dir 内**的真实文件。

    这是路径穿越的防线。修好之前这里只做 `source_dir / p`，
    于是两种写法都能读到宿主机任意文件：

    - **绝对路径**：`source_dir / "C:/Users/me/desktop/私照.png"` 里，
      `Path` 的 `/` 运算遇到绝对路径会**直接丢弃左边**，返回那个绝对路径。
    - **相对路径穿越**：`"../../data/tiku.db"` 拼完再 `exists()` 为真。

    读到的字节会被复制进图库，而图库由 `/api/images/...` 提供下载——
    只要宿主机上有那个 `.png`，攻击者就能把它下载走。

    正确的判据是：先 `resolve()`（跟随符号链接、消掉 `..`），
    再要求结果 `is_relative_to(source_dir)`。两者缺一不可——
    只做字符串前缀比较会被 `source_dir_evil/` 这类兄弟目录绕过。
    """
    p = Path(raw_path)

    if source_dir is None:
        raise ValueError(
            f"images[{idx}] 用了 path={raw_path!r}，但本次导入没有基准目录。"
            "API 投递请改用 images[].data_url 内嵌图片，"
            "或让图片先落进资料库再给相对路径。")

    base = source_dir.resolve()
    candidate = (base / p).resolve() if not p.is_absolute() else p.resolve()

    if not candidate.is_relative_to(base):
        raise ValueError(
            f"images[{idx}] 的路径 {raw_path!r} 指到了导入目录之外"
            f"（解析结果 {candidate}）。图片路径必须位于 bundle 所在目录内，"
            "不接受绝对路径与 `..` 穿越。")

    if not candidate.is_file():
        raise ValueError(
            f"images[{idx}] 的路径 {raw_path!r} 在导入目录内不存在。")

    size = candidate.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise ValueError(
            f"images[{idx}] 的图片 {candidate.name!r} 有 "
            f"{size / 1024 / 1024:.1f} MB，超过单图上限 "
            f"{MAX_IMAGE_BYTES // 1024 // 1024} MB。请压缩后再投递。")

    return candidate


def _save_image(book_key: str, idx: int, item: dict, source_dir: Path | None,
                content_key: str = "",
                written: list[Path] | None = None) -> dict:
    """把 bundle 里的图片落库到 data/library，返回 {path, caption?}。

    `written` 收集本次新写出的文件路径，供导入失败时清理。

    文件名用内容哈希而非序号：重跑拆解时按序命名会覆盖旧图，
    使已出试卷里固化的题图变成另一道题。

    **扩展名只允许实际会用到的位图格式**（见 `_MIME_TO_EXT`）。这不是洁癖：
    文件名会直接变成 URL 的一段，而 `/api/images/...` 与前端同源提供。
    早先这里用 `data:image/(\\w+)` 取扩展名，于是 `data:image/svg` 会落盘成
    `.svg`，`FileResponse` 按扩展名推断成 `image/svg+xml`——浏览器直接打开
    那个 URL 就会执行 SVG 里的 `<script>`，且脚本与本站同源，能读全部 API。
    一个改题目图的接口就这样变成了任意 JS 执行入口。

    **path 分支必须防穿越**（见 `_resolve_source_image`），
    且单图有大小上限（`MAX_IMAGE_BYTES`）。
    """
    caption = item.get("caption")
    out: dict = {}
    if caption:
        out["caption"] = caption

    def _store(raw: bytes, ext: str) -> str:
        digest = hashlib.sha256(raw).hexdigest()[:16]
        safe_key = re.sub(r'[\\/:*?"<>| ]', "_", book_key).strip(".")
        if not safe_key:
            safe_key = "_"
        rel_dir = Path("images") / safe_key
        abs_dir = LIBRARY_DIR / rel_dir
        fname = f"{digest}.{ext}"
        target = abs_dir / fname
        abs_dir.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_bytes(raw)
            if written is not None:
                written.append(target)
        return (rel_dir / fname).as_posix()

    if item.get("data_url"):
        m = re.match(r"data:image/([\w.+-]+);base64,(.+)", item["data_url"], re.S)
        if not m:
            raise ValueError("images[].data_url 格式非法")
        mime = m.group(1).lower()
        ext = _MIME_TO_EXT.get(mime)
        if ext is None:
            raise ValueError(
                f"images[{idx}] 的图片格式 {mime!r} 不被接受。"
                f"只允许 {'、'.join(sorted(_MIME_TO_EXT))}。"
                "SVG 与 HTML 会被浏览器当文档执行脚本（与服务同源），"
                "必须转成位图后再投递。")
        try:
            raw = base64.b64decode(m.group(2))
        except binascii.Error as e:
            raise ValueError(f"images[{idx}] base64 解码失败: {e}") from e
        _check_image_size(raw, idx, "data_url")
        out["path"] = _store(raw, ext)
        return out

    if item.get("path"):
        if source_dir is None:
            out["path"] = item["path"]
            return out

        source = _resolve_source_image(item["path"], idx, source_dir)
        suffix = source.suffix.lstrip(".").lower()
        if suffix not in _ALLOWED_EXT:
            raise ValueError(
                f"images[{idx}] 指向的文件 {source.name!r} 不是受支持的位图格式"
                f"（只允许 {'、'.join(sorted(_ALLOWED_EXT))}）。")
        raw = source.read_bytes()
        _check_image_size(raw, idx, str(source))
        out["path"] = _store(raw, suffix)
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
        scope_svc.sync_unit_kp(session, unit)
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

        have_pages = {(p.path, p.page_no): p for p in session.scalars(
            select(PageAsset).where(PageAsset.unit_id == unit.id)).all()}
        seen_pages = set()
        for p in u.get("pages", []):
            key = (p["path"], p.get("page_no"))
            seen_pages.add(key)
            existing = have_pages.get(key)
            if existing is None:
                session.add(PageAsset(book_id=book.id, unit_id=unit.id,
                                      page_no=p.get("page_no"), kind=p.get("kind", "scan"),
                                      path=p["path"], note=p.get("note")))
            else:
                existing.kind = p.get("kind", "scan")
                existing.note = p.get("note")
        for key, asset in have_pages.items():
            if key not in seen_pages:
                session.delete(asset)
    for seq in set(existing_units) - seen_seqs:
        session.delete(existing_units[seq])
    session.flush()
    return {"book_id": book.id, "units": len(data["units"]), "role": book.role}


def _norm_qno(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _normalized_type(q: dict) -> str:
    """把拆解端的题型写法折叠为四类之一。

    入库前必须归一：库里存一个字面 `计算题`，组卷配额按四类算，
    那道题就永远抽不出来，却又真实占着题库——是最难查的一类缺陷。
    """
    from . import qtypes as qtypes_svc

    return qtypes_svc.normalize_q_type(
        q.get("q_type"), q.get("options"), q.get("answer"))


def _content_with_raw_type(q: dict) -> dict | None:
    """保留卷面原始题型名，供追溯与卷面排版细化使用。

    归一化会丢掉「这题原印的是综合题还是计算题」这一信息。它不影响分类，
    但有助于日后核对拆解质量，所以塞进 content.raw_q_type 而不是另开字段。
    raw_q_type 与本条 q_type 相同时不写——绝大多数题属于这种情况，
    全都记一遍只会让 content 字段膨胀。
    """
    content = q.get("content")
    raw = (q.get("raw_q_type") or q.get("q_type") or "").strip()
    normalized = _normalized_type(q)
    if not raw or raw == normalized:
        return content
    out = dict(content) if isinstance(content, dict) else {}
    out["raw_q_type"] = raw
    return out


def _sync_slot(session: Session, source: QuestionSource, q: dict,
               *, seq: bool = False) -> bool:
    """把 bundle 里的槽位信息（题号/页码/排列序）写回来源行。

    **所有「命中已有来源行」的分支都必须调用它。**

    早先只有 SLOT_SYNC 分支改题号，REVISION / HIGH_RISK / MISPLACED /
    IDEMPOTENT 都不改。后果不是「题号没更新」这么轻：本项目的核心设计是
    「题号属于出现，而不属于题目」（见 docs/数据模型与实施决策.md），
    答案按题号回填进来源行、卷面按题号排版。一道题在重导时被修正了题号
    （比如从 `5` 改成 `5-1`），若来源行还留着旧题号，那么：
      - 补答案时按旧题号 `5` 找，会把 A 题的答案填到 B 题上；
      - 打印出来的卷子题号与实际不符。
    两种都是静默的错配，事后极难发现。

    所以题号同步放在**分支之前的公共路径**上，而不是散在各分支里：
    任何未来新增的分支都自动获得正确行为，不会因为「忘了写」又漏掉。

    改题号要两段式：先把旧槽位让出来（unbound=1 让它退出部分唯一索引）
    并 flush，再写新值。否则「1→2 且 2→1」这类互换会在索引校验时自己撞自己。
    """
    changed = False
    new_no = q.get("question_no")
    if source.question_no != new_no:
        source.unbound = 1
        session.flush()
        source.question_no = new_no
        source.unbound = 0
        changed = True

    page = q.get("source_page")
    if page and source.source_page != page:
        source.source_page = page
        changed = True

    if seq:
        new_seq = q.get("seq_in_batch")
        if new_seq is not None and source.seq_in_batch != new_seq:
            if not changed:
                session.flush()
            source.seq_in_batch = new_seq
            changed = True
    return changed


def _write_images(book_key: str, q: dict, source_dir: Path | None,
                  written: list[Path] | None = None) -> list[dict]:
    """把一题的图片落盘，返回入库用的 images 列表。

    `written` 收集「本次真正写到磁盘上的文件路径」。导入在后续某一步
    失败回滚时，`_discard_new_files` 据此把这些文件删掉——数据库能回滚，
    磁盘不能，不清理就会留下没人引用的孤儿图片。
    """
    return [_save_image(book_key, i, item, source_dir, written=written)
            for i, item in enumerate(q.get("images") or [])]


def _discard_new_files(paths: list[Path]) -> None:
    """删掉本次新写、但因回滚而无人引用的图片文件。

    只看 `paths` 里登记过的文件——`written_images` 只收集本次**真正新建**
    的文件（`target.exists()` 为假的那些）。内容哈希相同的图可能早就被
    别的题目用过，那种文件不在列表里，不会被误删。
    """
    for p in paths:
        try:
            if p.is_file():
                p.unlink()
        except OSError:
            pass


def _save_page_image(book_key: str, item: dict, source_dir: Path | None,
                     written: list[Path] | None = None) -> str | None:
    """把一页整页图落进资料库，返回相对 LIBRARY_DIR 的路径。

    与题图共用同一套落库规则（内容哈希命名、`pages/<book_key>/` 目录、
    正斜杠相对路径）：用序号命名的话，重跑拆解会覆盖旧图，
    而整页图是要长期留着对照原卷的。

    路径解析复用 `_resolve_source_image`，因此同样受防穿越保护——
    bundle 里写 `../../data/tiku.db` 读不到任何东西。

    读不到文件返回 None 而不抛异常：整页图是辅助信息，
    缺一张不该让整批题导入失败。
    """
    raw_path = item.get("path")
    if not raw_path:
        return None
    try:
        source = _resolve_source_image(raw_path, item.get("page_no") or 0,
                                       source_dir)
        raw = source.read_bytes()
    except (ValueError, OSError):
        return None
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return None
    suffix = source.suffix.lstrip(".").lower()
    if suffix not in _ALLOWED_EXT:
        return None

    digest = hashlib.sha256(raw).hexdigest()[:16]
    safe_key = re.sub(r'[\\/:*?"<>| ]', "_", book_key).strip(".")
    if not safe_key:
        safe_key = "_"
    rel_dir = Path("pages") / safe_key
    abs_dir = LIBRARY_DIR / rel_dir
    target = abs_dir / f"{digest}.{suffix}"
    try:
        abs_dir.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_bytes(raw)
            if written is not None:
                written.append(target)
    except OSError:
        return None
    return (rel_dir / target.name).as_posix()


def _write_pages(session: Session, book, pages: list[dict],
                 source_dir: Path | None,
                 written: list[Path] | None = None) -> int:
    """写入书册级整页图（`book.pages` → `page_assets`）。

    与 `_import_catalog` 里按单元写 `PageAsset` 的那段并存：
    那边是课本的「每单元扫描页」，这里是「整份卷子的原卷页」，
    以 `unit_id` 为空来区分。

    按 `page_no` 对齐已有记录：重导同一份卷子时更新而不是叠加，
    否则每导一次就多留一份整页图，越用越乱。
    """
    existing = {a.page_no: a for a in session.scalars(
        select(PageAsset).where(PageAsset.book_id == book.id,
                                PageAsset.unit_id.is_(None))).all()}
    seen: set[int | None] = set()
    count = 0
    for i, item in enumerate(pages or []):
        rel = _save_page_image(book.title, item, source_dir, written)
        if not rel:
            continue
        page_no = item.get("page_no")
        if page_no is None:
            page_no = i + 1
        seen.add(page_no)
        hit = existing.get(page_no)
        if hit is None:
            session.add(PageAsset(book_id=book.id, unit_id=None,
                                  page_no=page_no,
                                  kind=item.get("kind") or "exam",
                                  path=rel, note=item.get("note")))
        else:
            hit.path = rel
            hit.kind = item.get("kind") or "exam"
            hit.note = item.get("note")
        count += 1
    for page_no, asset in existing.items():
        if page_no not in seen:
            session.delete(asset)
    return count


def _import_questions(session: Session, data: dict, source_dir: Path | None) -> dict:
    meta = data["book"]
    book = _get_or_create_book(session, meta)
    batch = _get_or_create_batch(session, book, meta)

    alias_map = scope_svc.build_alias_index(session)
    kp_index = scope_svc.build_scope_index(
        session, meta["subject"], meta["grade"], meta["semester"],
        title=data.get("source_textbook_title"),
        publisher=meta["publisher"] if meta["publisher"] in scope_svc.AUTO_MATCH_PUBLISHERS else None)

    questions = data["questions"]
    stats = id_svc.ImportStats()

    align_by_seq_snapshot = id_svc.count_bound_sources(session, batch.id)

    all_written: list[Path] = []

    for idx, q in enumerate(questions, start=1):
        q = dict(q)
        q["question_no"] = _norm_qno(q.get("question_no"))
        q["seq_in_batch"] = q.get("seq_in_batch") or idx

        problems = id_svc.check_question_ready(q)
        if problems:
            id_svc.raise_review(
                session, "bad_question", None, None,
                incoming={**q, "seq_in_batch": q["seq_in_batch"]},
                note="该题未入库，待补全：" + "；".join(problems),
                batch_id=batch.id, book_id=book.id,
                source_dir=source_dir,
            )
            stats.quarantined += 1
            label = q["question_no"] or f"第 {idx} 题（无题号）"
            stats.warnings.append(f"题号 {label} 未入库待补全：" + "；".join(problems))
            continue

        detail = scope_svc.classify_detail(
            q.get("knowledge_points") or [], kp_index,
            unit_hint=q.get("unit_hint"),
            grade=meta["grade"], semester=meta["semester"],
            aliases=alias_map)
        status, unit_id, reason = (detail["status"], detail["unit_id"],
                                   detail["reason"])
        unmatched = detail["unmatched"]
        manual_override = None
        if q.get("scope_status"):
            declared = q["scope_status"]
            reason = q.get("scope_reason", reason)
            if declared == scope_svc.EXTENSION:
                manual_override = "extend"
            elif declared == "ok" and status != "ok":
                manual_override = "include"
            elif declared == "suspect" and status == "ok":
                manual_override = "exclude"
            if unit_id is None and q.get("unit_hint") and kp_index:
                for u in kp_index.values():
                    hint = q["unit_hint"]
                    if (hint.get("seq") and u["unit_seq"] == hint["seq"]) or \
                       (hint.get("name") and u["unit_name"] == hint["name"]):
                        unit_id = u["unit_id"]
                        break

        written_images: list[Path] = []

        try:
            with session.begin_nested():
                kind, hit_q, hit_source = id_svc.classify(
                    session, batch, q, meta["subject"], meta["grade"],
                    batch_size=align_by_seq_snapshot,
                    align_baseline=align_by_seq_snapshot)

                content_hash = id_svc.compute_content_hash(
                    meta["subject"], meta["grade"], q)

                if hit_source is not None and kind != id_svc.SOURCE_MERGE and \
                        kind != id_svc.MISPLACED:
                    _sync_slot(session, hit_source,
                               q, seq=(kind == id_svc.SLOT_SYNC))

                from .sanitize import sanitize_stem_html

                values = {
                    "stem": q["stem"],
                    "stem_html": sanitize_stem_html(q.get("stem_html")),
                    "options": q.get("options"),
                    "analysis": q.get("analysis"),
                    "q_type": _normalized_type(q),
                    "difficulty": q.get("difficulty", 3),
                    "knowledge_points": q.get("knowledge_points") or [],
                    "content": _content_with_raw_type(q),
                    "content_format": q.get("content_format") or "text",
                }

                if kind == id_svc.IDEMPOTENT:
                    stats.skipped += 1
                    if id_svc.apply_answer(hit_source, q):
                        _recalc(session, hit_q)
                    continue

                if kind == id_svc.SLOT_SYNC:
                    images = _write_images(meta["title"], q, source_dir, written=written_images)
                    values["images"] = images
                    if hit_q is not None:
                        id_svc.apply_detail(hit_q, values)
                        if id_svc.apply_answer(hit_source, q):
                            _recalc(session, hit_q)
                    stats.skipped += 1
                    continue

                if kind == id_svc.HIGH_RISK:
                    id_svc.raise_review(
                        session, "high_risk_revision", hit_q, hit_source, q,
                        current=id_svc.question_snapshot(hit_q),
                        note="内容差异涉及公式/图片，或来源为 OCR，需人工确认",
                        batch_id=batch.id, book_id=book.id)
                    stats.review += 1
                    stats.warnings.append(
                        f"第 {idx} 题（题号 {q['question_no'] or '无'}）内容变更需人工复核")
                    continue

                if kind == id_svc.MISPLACED:
                    if hit_source is not None:
                        hit_source.unbound = 1
                        session.flush()
                    images = _write_images(meta["title"], q, source_dir, written=written_images)
                    values["images"] = images
                    new_q = _make_question(meta, values, content_hash, q, unit_id, status, reason,
                                override=manual_override,
                                unmatched=unmatched)
                    session.add(new_q)
                    session.flush()
                    scope_svc.sync_question_kp(session, new_q)
                    src = _make_source(session, batch, new_q, q)
                    id_svc.raise_review(
                        session, "suspected_misplacement", new_q, src, q,
                        current=id_svc.question_snapshot(hit_q),
                        note=f"题号 {q['question_no']} 命中旧题但内容差异过大，已按新题插入",
                        batch_id=batch.id, book_id=book.id)
                    _recalc(session, new_q)
                    stats.misplaced += 1
                    stats.warnings.append(f"第 {idx} 题题号冲突且内容差异大，已拆为两题待确认")
                    continue

                if kind == id_svc.NEW:
                    images = _write_images(meta["title"], q, source_dir, written=written_images)
                    values["images"] = images
                    new_q = _make_question(meta, values, content_hash, q, unit_id, status, reason,
                                override=manual_override,
                                unmatched=unmatched)
                    session.add(new_q)
                    session.flush()
                    scope_svc.sync_question_kp(session, new_q)
                    _make_source(session, batch, new_q, q)
                    _recalc(session, new_q)
                    stats.new += 1
                    continue

                if kind == id_svc.REVISION:
                    images = _write_images(meta["title"], q, source_dir, written=written_images)
                    values["images"] = images
                    id_svc.apply_content(hit_q, values)
                    id_svc.refresh_identity(hit_q)
                    session.flush()
                    if hit_source is not None:
                        id_svc.apply_answer(hit_source, q)
                    if q.get("scope_status") and hit_q.status == "draft":
                        hit_q.scope_status = q["scope_status"]
                        hit_q.scope_reason = q.get("scope_reason") or hit_q.scope_reason
                    _recalc(session, hit_q)
                    stats.updated += 1
                    continue

                if kind == id_svc.SOURCE_MERGE:
                    src = _make_source(session, batch, hit_q, q)
                    merged_kps = list(dict.fromkeys(
                        list(hit_q.knowledge_points or []) + list(q.get("knowledge_points") or [])))
                    if merged_kps != list(hit_q.knowledge_points or []):
                        hit_q.knowledge_points = merged_kps
                        scope_svc.sync_question_kp(session, hit_q)
                    _recalc(session, hit_q)
                    stats.merged += 1
                    continue

        except IntegrityError as e:
            _discard_new_files(written_images)
            id_svc.raise_review(
                session, "import_conflict", hit_q, hit_source, q,
                note=("内容与库中另一道题完全相同（同学科同年级按内容去重），"
                      f"本题未导入：{e.orig}"),
                batch_id=batch.id, book_id=book.id)
            stats.review += 1
            stats.warnings.append(
                f"第 {idx} 题（题号 {q['question_no'] or '无'}）与库中已有题内容重复，"
                "已转入待复核")
        except Exception:
            _discard_new_files(written_images)
            raise
        finally:
            all_written.extend(written_images)

    session.flush()
    batch.question_count = len(questions)
    written_pages: list[Path] = []
    try:
        pages_written = _write_pages(
            session, book, (meta.get("pages") or data.get("pages") or []),
            source_dir, written=written_pages)
    except Exception:
        _discard_new_files(all_written + written_pages)
        raise
    primary = scope_svc.find_textbook(
        session, meta["subject"], meta["grade"], meta["semester"],
        title=data.get("source_textbook_title"),
        publisher=meta["publisher"] if meta["publisher"] in scope_svc.AUTO_MATCH_PUBLISHERS else None)
    result = {
        "book_id": book.id,
        "batch_id": batch.id,
        "textbook_id": primary.id if primary else None,
        **stats.as_dict(),
    }
    if pages_written:
        result["pages"] = pages_written
    if stats.quarantined and not (stats.new or stats.updated or stats.merged
                                  or stats.misplaced or stats.skipped or stats.review):
        result["all_quarantined"] = True
        result["warnings"].append(
            f"整批 {stats.quarantined} 题均未通过体检，未入库。"
            "请在「待审核 · 未入库」中补全或替换源文件后重新导入。")
    return result


def _make_question(meta: dict, values: dict, content_hash: str, q: dict,
                   unit_id, status: str, reason: str | None,
                   override: str | None = None,
                   unmatched: list | None = None) -> Question:
    """按契约组装一条新题。

    `scope_status` 仍写入——旧代码与回滚要靠它。但真正的判据是
    `scope_computed`（自动结论）与 `scope_override`（人工决定）两列，
    由 `scope.effective_scope()` 合成。
    """
    return Question(
        subject=meta["subject"], grade=meta["grade"], semester=meta["semester"],
        answer_status=q.get("answer_status") or
                     ("present" if (q.get("answer") or "").strip() else "missing"),
        answer_image=q.get("answer_image"),
        unit_id=unit_id, scope_status=status, scope_reason=reason,
        scope_computed=status, scope_override=override,
        scope_unmatched=unmatched or None,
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


def import_question_one(session: Session, book: Book, batch: ImportBatch,
                        q: dict, source_dir: Path | None = None) -> dict:
    """把单道题目导入指定批次。供「待复核 → 补全后采纳」使用。

    走与批量导入相同的身份判定，因此同一道题被隔离后补全再采纳，不会产生
    重复记录；若它与库里已有题目相同，会按 SOURCE_MERGE / IDEMPOTENT 处理。
    `source_dir` 是该题原始 bundle 所在目录（从待复核项取回），用于解析
    `images[].path` 形式的题图；缺省时只接受 data_url 内嵌图。
    """
    q = dict(q)
    q["question_no"] = _norm_qno(q.get("question_no"))

    problems = id_svc.check_question_ready(q)
    if problems:
        raise ValueError("不满足入库条件：" + "；".join(problems))

    alias_map = scope_svc.build_alias_index(session)
    kp_index = scope_svc.build_scope_index(
        session, book.subject, book.grade, book.semester,
        publisher=book.publisher if book.publisher in scope_svc.AUTO_MATCH_PUBLISHERS else None)

    detail = scope_svc.classify_detail(
        q.get("knowledge_points") or [], kp_index,
        unit_hint=q.get("unit_hint"),
        grade=book.grade, semester=book.semester,
        aliases=scope_svc.build_alias_index(session))
    status, unit_id, reason = (detail["status"], detail["unit_id"],
                               detail["reason"])
    unmatched = detail["unmatched"]
    manual_override = None
    if q.get("scope_status"):
        declared = q["scope_status"]
        reason = q.get("scope_reason", reason)
        if declared == scope_svc.EXTENSION:
            manual_override = "extend"
        elif declared == "ok" and status != "ok":
            manual_override = "include"
        elif declared == "suspect" and status == "ok":
            manual_override = "exclude"

    images = [_save_image(book.title, i, item, source_dir)
              for i, item in enumerate(q.get("images") or [])]

    content_hash = id_svc.compute_content_hash(book.subject, book.grade, q)
    kind, hit_q, hit_source = id_svc.classify(
        session, batch, q, book.subject, book.grade, batch_size=0)

    from .sanitize import sanitize_stem_html

    values = {
        "stem": q["stem"],
        "stem_html": sanitize_stem_html(q.get("stem_html")),
        "options": q.get("options"),
        "analysis": q.get("analysis"),
        "q_type": _normalized_type(q),
        "difficulty": q.get("difficulty", 3),
        "knowledge_points": q.get("knowledge_points") or [],
        "images": images,
        "content": _content_with_raw_type(q),
        "content_format": q.get("content_format") or "text",
    }

    if kind in (id_svc.IDEMPOTENT, id_svc.SLOT_SYNC) and hit_q is not None:
        id_svc.apply_detail(hit_q, values)
        if id_svc.apply_answer(hit_source, q):
            _recalc(session, hit_q)
        session.flush()
        return {"question_id": hit_q.id, "kind": kind}

    if kind in (id_svc.REVISION, id_svc.HIGH_RISK) and hit_q is not None:
        id_svc.apply_content(hit_q, values)
        id_svc.refresh_identity(hit_q)
        if hit_source is not None:
            id_svc.apply_answer(hit_source, q)
        _recalc(session, hit_q)
        session.flush()
        return {"question_id": hit_q.id, "kind": kind}

    if kind == id_svc.SOURCE_MERGE and hit_q is not None:
        _make_source(session, batch, hit_q, q)
        _recalc(session, hit_q)
        session.flush()
        return {"question_id": hit_q.id, "kind": kind}

    meta = {"subject": book.subject, "grade": book.grade, "semester": book.semester}
    new_q = _make_question(meta, values, content_hash, q, unit_id, status, reason,
                                override=manual_override,
                                unmatched=unmatched)
    session.add(new_q)
    session.flush()
    scope_svc.sync_question_kp(session, new_q)
    _make_source(session, batch, new_q, q)
    _recalc(session, new_q)
    session.flush()
    return {"question_id": new_q.id, "kind": kind}


def import_bundle(session: Session, data: dict,                  source_dir: Path | None = None) -> dict:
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
