"""杂项：统计、设置、题图文件、题型清单、schema 下载。"""
import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import LIBRARY_DIR, SCHEMA_DIR
from ..db import get_db
from ..models import Book, Paper, Question, Setting
from ..schemas import SettingsIn, SettingsOut, StatsOut
from ..services import ingest_llm
from ..services import qtypes as qtypes_svc

log = logging.getLogger("exqm.meta")

router = APIRouter(prefix="/api", tags=["meta"])

ALLOW_AI_DRAFT_KEY = "compose.allow_ai_draft"


@router.get("/stats", response_model=StatsOut)
def stats(db: Session = Depends(get_db)):
    def count(model, *conds):
        stmt = select(func.count()).select_from(model)
        if conds:
            stmt = stmt.where(*conds)
        return db.scalar(stmt) or 0

    by_subject = dict(db.execute(
        select(Question.subject, func.count()).group_by(Question.subject)).all())
    by_type = dict(db.execute(
        select(Question.q_type, func.count()).group_by(Question.q_type)).all())
    return StatsOut(
        books=count(Book), textbooks=count(Book, Book.role == "textbook"),
        questions=count(Question),
        confirmed_questions=count(Question, Question.status == "confirmed"),
        draft_questions=count(Question, Question.status == "draft"),
        suspect_questions=count(Question, Question.scope_status == "suspect"),
        extension_questions=count(Question, Question.scope_status == "extension"),
        missing_answer_questions=count(Question, Question.answer_status == "missing"),
        ai_draft_questions=count(Question, Question.answer_status == "ai_draft"),
        papers=count(Paper), by_subject=by_subject, by_type=by_type,
    )


def _allow_ai_draft(db: Session) -> bool:
    row = db.get(Setting, ALLOW_AI_DRAFT_KEY)
    return bool(row and (row.value or {}).get("value"))


@router.get("/settings", response_model=SettingsOut)
def get_settings(db: Session = Depends(get_db)):
    cfg = ingest_llm.get_settings(db)
    cfg["allow_ai_draft_in_paper"] = _allow_ai_draft(db)
    if cfg.get("llm_api_key"):
        cfg["llm_api_key"] = cfg["llm_api_key"][:4] + "****" if len(cfg["llm_api_key"]) > 4 else "****"
    return SettingsOut(**cfg)


@router.put("/settings", response_model=SettingsOut)
def put_settings(body: SettingsIn, db: Session = Depends(get_db)):
    patch = body.model_dump(exclude_unset=True)
    # 掩码值不覆盖真实 key。
    # `patch.get(...)` 可能是 None（客户端显式传 `llm_api_key: null`），
    # 早先直接 .endswith() 会 AttributeError → 500。
    masked = patch.get("llm_api_key")
    if isinstance(masked, str) and masked.endswith("****"):
        patch.pop("llm_api_key", None)
    allow_draft = patch.pop("allow_ai_draft_in_paper", None)
    if allow_draft is not None:
        row = db.get(Setting, ALLOW_AI_DRAFT_KEY)
        if row is None:
            db.add(Setting(key=ALLOW_AI_DRAFT_KEY, value={"value": bool(allow_draft)}))
        else:
            row.value = {"value": bool(allow_draft)}
        db.commit()
    cfg = ingest_llm.save_settings(db, patch)
    cfg["allow_ai_draft_in_paper"] = _allow_ai_draft(db)
    if cfg.get("llm_api_key"):
        cfg["llm_api_key"] = cfg["llm_api_key"][:4] + "****" if len(cfg["llm_api_key"]) > 4 else "****"
    return SettingsOut(**cfg)


# 允许通过 /api/images 提供的扩展名 → 强制 MIME。
#
# **绝不按扩展名推断 MIME。** `FileResponse` 默认走 `mimetypes.guess_type`，
# 于是 `x.svg` → `image/svg+xml`、`x.html` → `text/html`。这些类型会被浏览器
# 当**文档**解析并执行内嵌脚本，而这个 URL 与前端同源——等于任意 JS 执行。
#
# 两道独立防线，缺一不可：
# 1. 导入端只允许位图落盘（bundle_import._MIME_TO_EXT）；
#    但库里可能已有历史文件、或有人手工往 data/library 塞东西。
# 2. 这里按**扩展名白名单**强制给出 MIME，未知扩展名一律
#    `application/octet-stream` + `Content-Disposition: attachment`，
#    让浏览器只下载、绝不当文档渲染。
_IMAGE_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


@router.get("/images/{path:path}")
def image_file(path: str):
    """题图/答案图：path 是相对 data/library 的相对路径，禁止目录穿越。

    用 is_relative_to 而非字符串前缀比较——后者可被同前缀的兄弟目录绕过。
    """
    base = LIBRARY_DIR.resolve()
    target = (base / path).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        raise HTTPException(404)

    ext = target.suffix.lower()
    media_type = _IMAGE_EXT_TO_MIME.get(ext)
    headers = {
        # 即使 MIME 已经收窄，也明确告诉浏览器「不要猜类型」。
        # 这是防「服务器给错类型」的最后一道保险。
        "X-Content-Type-Options": "nosniff",
        # 题图是私有数据，别让中间层缓存
        "Cache-Control": "private, max-age=3600",
    }
    if media_type is None:
        # 非白名单扩展名（历史遗留的 .svg/.html、或手工放进来的文件）：
        # 一律当二进制附件，浏览器不会把它当页面渲染。
        media_type = "application/octet-stream"
        headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
        log.warning("提供了非白名单扩展名的文件：%s（按附件下发）", target.name)
    return FileResponse(target, media_type=media_type, headers=headers)


@router.get("/schema/{name}")
def schema_file(name: str):
    if name not in ("catalog-bundle.schema.json", "question-bundle.schema.json"):
        raise HTTPException(404)
    return FileResponse(SCHEMA_DIR / name, media_type="application/json")


@router.get("/qtypes")
def qtypes():
    """题型清单（四类）。单一来源在 services/qtypes.py，避免四处硬编码漂移。"""
    return qtypes_svc.TYPE_ORDER


@router.get("/qtypes/detail")
def qtypes_detail():
    return {
        "types": [
            {"name": t, "score": qtypes_svc.DEFAULT_SCORE_PER_TYPE.get(t, 2)}
            for t in qtypes_svc.TYPE_ORDER
        ],
        "answer_status": [
            {"value": v, "label": qtypes_svc.ANSWER_STATUS_LABEL[v]}
            for v in qtypes_svc.ANSWER_STATUS
        ],
        "difficulty": [
            {"value": k, "label": v} for k, v in qtypes_svc.DIFFICULTY_LABELS.items()
        ],
    }


@router.get("/health")
def health():
    from ..db import info
    from ..services.qtypes import validate_registry

    return {
        "ok": True,
        "schema": info(),
        "qtype_problems": validate_registry(),
    }
