"""拆解产物入口：Agent 投递的 bundle 文件 / 网页上传的 PDF（LLM 拆解）。

两条通道（见 docs/数据模型与实施决策.md §6.1）：
- 主通道：POST /api/ingest/import（JSON），ZhiTi 直接调用
- 降级通道：data/inbox/ 文件投递，tiku 未运行时先排队，启动后一键导入
"""
import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..config import INBOX_DIR, MAX_BUNDLE_BYTES
from ..db import get_db
from ..services import bundle_import, ingest_llm

router = APIRouter(prefix="/api/ingest", tags=["ingest"])


def _check_size(raw: bytes) -> None:
    if len(raw) > MAX_BUNDLE_BYTES:
        raise HTTPException(
            400, f"bundle 超过 {MAX_BUNDLE_BYTES // (1024 * 1024)} MB 上限")


@router.post("/import")
async def import_bundle_api(request: Request, db: Session = Depends(get_db)):
    """导入一个 bundle JSON（ZhiTi 产物或 LLM 拆解产物）。校验失败返回 400。"""
    raw = await request.body()
    _check_size(raw)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise HTTPException(400, f"不是合法 JSON：{e}")
    try:
        result = bundle_import.import_bundle(db, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return result


@router.post("/validate")
async def validate_only(request: Request):
    """只校验不落库。ZhiTi 在投递前可先调这个，失败时留在本地重试。"""
    raw = await request.body()
    _check_size(raw)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise HTTPException(400, f"不是合法 JSON：{e}")
    try:
        kind = bundle_import.validate_bundle(data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "kind": kind,
            "book": data.get("book", {}).get("title"),
            "question_count": len(data.get("questions") or []),
            "unit_count": len(data.get("units") or [])}


@router.post("/import-file")
async def import_file(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """上传 bundle .json 文件导入（对应本地 Agent 拆解的投递方式之一）。"""
    raw = await file.read()
    _check_size(raw)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise HTTPException(400, f"不是合法 JSON：{e}")
    try:
        result = bundle_import.import_bundle(db, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    return result


@router.post("/parse")
async def parse_pdf(
    file: UploadFile = File(...),
    subject: str = Form(...), grade: int = Form(...), semester: str = Form("上册"),
    publisher: str = Form("未知"), edition_year: int = Form(2024),
    role: str = Form("workbook"), title: str = Form(""),
    db: Session = Depends(get_db),
):
    """实验性：上传 PDF，用配置的视觉模型拆解为 bundle（不直接入库）。"""
    data = await file.read()
    meta = {
        "role": role, "subject": subject, "grade": grade, "semester": semester,
        "publisher": publisher, "edition_year": edition_year,
        "title": title or Path(file.filename or "未命名").stem,
        "source_file": file.filename,
    }
    try:
        bundle = ingest_llm.parse_pdf(db, data, meta)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    except ValueError as e:
        raise HTTPException(422, f"模型返回的 bundle 未通过校验：{e}")
    except Exception as e:  # 网络/接口错误原样透出
        raise HTTPException(502, f"调用 LLM 失败：{e}")
    return JSONResponse(bundle)


@router.get("/inbox")
def list_inbox():
    """列出 data/inbox 下的待导入 bundle 文件（降级通道的投递目录）。"""
    if not INBOX_DIR.exists():
        return []
    out = []
    for p in sorted(INBOX_DIR.glob("*.json")):
        out.append({"file": p.name, "size": p.stat().st_size})
    return out


@router.post("/inbox/{name}/import")
def import_inbox(name: str, db: Session = Depends(get_db)):
    safe = Path(name)
    if safe.name != name or "/" in name or "\\" in name:
        raise HTTPException(400, "非法文件名")
    path = INBOX_DIR / name
    if not path.exists():
        raise HTTPException(404, "inbox 中没有该文件")
    try:
        result = bundle_import.import_bundle_file(db, path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.commit()
    # 导入成功后归档，避免重复导入
    try:
        path.unlink()
    except OSError:
        pass
    return result


@router.delete("/inbox/{name}")
def remove_inbox(name: str):
    safe = Path(name)
    if safe.name != name or "/" in name or "\\" in name:
        raise HTTPException(400, "非法文件名")
    path = INBOX_DIR / name
    if path.exists() and path.suffix == ".json":
        path.unlink()
    return {"ok": True}
