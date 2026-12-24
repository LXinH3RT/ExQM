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
    """保存设置。`llm_api_key` 有两条「不修改」规则。

    ## 掩码值表示「没改」

    读取接口把 key 打码成 `abcd****` 回给前端，前端原样提交表示「保持原值」。
    以 `****` 结尾的视为未修改。

    ## 空串也表示「没改」

    早先只挡了掩码这一条。用户在界面上把输入框清空再保存，空串会被当成
    「改成空字符串」直接落库——**已存的 key 被静默删除**，界面还提示
    「已保存」。这是很容易踩的误操作。

    现在空串同样视为未修改。要真正删除 key 请用 `DELETE /api/settings/llm-key`，
    把「清空」变成一个显式动作。
    """
    patch = body.model_dump(exclude_unset=True)
    masked = patch.get("llm_api_key")
    if isinstance(masked, str):
        if masked.endswith("****") or not masked.strip():
            patch.pop("llm_api_key", None)
    if "llm_base_url" in patch:
        current = ingest_llm.get_settings(db)
        old_base = (current.get("llm_base_url") or "").strip()
        new_base = (patch.get("llm_base_url") or "").strip()
        patch["llm_base_url"] = new_base
        if new_base != old_base and "llm_api_key" not in patch:
            patch["llm_api_key"] = ""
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


@router.delete("/settings/llm-key")
def delete_llm_key(db: Session = Depends(get_db)):
    """显式清除已保存的 LLM key。

    `PUT /api/settings` 把空串视为「未修改」（见该函数说明），所以「清空
    key」必须有一个明确的入口——否则用户永远删不掉它，只能直接改库。
    """
    cfg = ingest_llm.save_settings(db, {"llm_api_key": ""})
    return {"ok": True, "llm_api_key": "" if not cfg.get("llm_api_key") else "****"}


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
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
    }
    if media_type is None:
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
    """健康检查。`schema_stale` 为 true 时前端应在顶栏提示。

    库版本与应用版本不一致意味着读到的可能是半套 schema（列缺失、索引没建）。
    这类问题在启动日志里已经报错，但用户不一定看日志——界面上给一条可见
    提示更有效。
    """
    from ..db import info
    from ..services.qtypes import validate_registry

    state = info()
    return {
        "ok": True,
        "schema": state,
        "schema_stale": state["version"] != state["expected"],
        "qtype_problems": validate_registry(),
    }
