"""拆解产物入口：Agent 投递的 bundle 文件 / 网页上传的 PDF（LLM 拆解）。

两条通道（见 docs/数据模型与实施决策.md §6.1）：
- 主通道：POST /api/ingest/import（JSON），ZhiTi 直接调用
- 降级通道：data/inbox/ 文件投递，tiku 未运行时先排队，启动后一键导入
"""
import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..config import INBOX_DIR, MAX_BUNDLE_BYTES, MAX_INBOX_BUNDLE_BYTES
from ..db import get_db
from ..models import ImportBatch
from ..services import bundle_import, ingest_llm

router = APIRouter(prefix="/api/ingest", tags=["ingest"])


def _mb(n: int) -> str:
    return f"{n / 1024 / 1024:.0f} MB"


def _check_size(raw: bytes) -> None:
    """网页上传的 bundle 体积检查。

    超限时要说清**为什么大**和**怎么办**。早先只有一句「bundle 超过 50 MB
    上限」，用户拿到这句话没法动：不知道是文件有问题还是程序设得太小，
    也不知道有没有别的路。拆解产物之所以大，几乎总是因为题图以 base64
    内嵌（体积涨约三分之一），这个原因必须写出来。
    """
    if len(raw) <= MAX_BUNDLE_BYTES:
        return
    raise HTTPException(413, (
        f"这个文件有 {_mb(len(raw))}，超过网页上传上限 {_mb(MAX_BUNDLE_BYTES)}。"
        f"它这么大通常是题图以 base64 内嵌在 JSON 里（体积涨约三分之一）。"
        f"有两条路可以继续：\n"
        f"  1）把文件放进程序目录的 data/inbox/，在「资料库」页点「校验并导入」"
        f"——那条路不走网页上传，上限 1 GB；\n"
        f"  2）如果不需要题图，重新导出时不带图。"))


# PDF 的上限单列。PDF 是原始字节、没有 base64 膨胀，用 bundle 的上限去卡
# 它没道理：一本扫得细的教辅 PDF 过 200 MB 并不稀奇。给 400 MB。
MAX_PDF_BYTES = 400 * 1024 * 1024


def _check_pdf_size(raw: bytes) -> None:
    if len(raw) > MAX_PDF_BYTES:
        raise HTTPException(
            413, f"这份 PDF 有 {_mb(len(raw))}，超过上限 {_mb(MAX_PDF_BYTES)}。"
                 f"请先压缩或拆分后再上传。")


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


@router.post("/probe")
async def probe_file(file: UploadFile = File(...)):
    """读一份 PDF，猜测导入表单要填的元信息（只建议，不入库）。

    导入页有七个字段，其中六项在文件里本来就有线索。让用户从页面上把
    「八年级上册 人教版 数学」抄进表单，既慢又容易抄错；抄错之后的表现是
    「整批题被判超纲」或「题进了错的册」，很难反查。这里先读一遍，
    界面据此预填，用户核对后仍可改。

    失败不阻断导入：读不出来就返回 probe_ok=false 与原因，表单值保持原样。
    """
    data = await file.read()
    _check_pdf_size(data)
    from ..services import doc_probe

    try:
        result = doc_probe.probe_pdf(data, filename=file.filename or "")
    except RuntimeError as e:
        raise HTTPException(501, str(e))
    except Exception as e:
        raise HTTPException(422, f"无法读取该 PDF：{e}")
    result["probe_ok"] = True
    result["filename"] = file.filename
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
    # 这条路是**从本地磁盘读**，不经 HTTP body，所以上限比网页上传宽得多
    # （见 config.MAX_INBOX_BUNDLE_BYTES）。整册课本级的拆解产物走这里最稳，
    # 网页上传撞上限时提示里指向的也正是这条路——两边必须真的不一样，
    # 否则那句提示是骗人的。
    size = path.stat().st_size
    if size > MAX_INBOX_BUNDLE_BYTES:
        raise HTTPException(413, (
            f"{name} 有 {_mb(size)}，超过收件箱上限 "
            f"{_mb(MAX_INBOX_BUNDLE_BYTES)}。请拆分后分批导入。"))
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


# ---------------------------------------------------------------- 反向：导出给另一台电脑

def _with_warnings(data: dict, warnings: list[str]) -> JSONResponse:
    """把 bundle 原样返回，告警放进响应头。

    告警必须能被看见：题图静默丢失事后极难发现（题还在、图没了，
    组卷时才发现是空白）。但它不能进 body——bundle 的 schema 是
    `additionalProperties: false`，加一个键就让另一端校验失败。
    """
    headers = {}
    if warnings:
        # 头值只能是 latin-1：中文要转义，否则 Starlette 编码时直接抛错
        joined = " | ".join(warnings)
        headers["X-Export-Warnings"] = joined.encode("utf-8").hex()
        headers["X-Export-Warnings-Count"] = str(len(warnings))
    return JSONResponse(data, headers=headers)


@router.get("/export/batch/{batch_id}")
def export_batch_api(batch_id: int, db: Session = Depends(get_db)):
    """把一个批次导出为 bundle JSON，供另一台电脑导入。

    返回值是**纯粹的 bundle**，可以直接喂给 `POST /api/ingest/import`。
    导出过程中的告警（某张图缺失等）走 `X-Export-Warnings` 响应头，
    不塞进 JSON：bundle 的 schema 是 `additionalProperties: false`，
    多一个键就会让另一端校验失败。
    """
    from ..services import bridge

    warnings: list[str] = []
    try:
        data = bridge.export_batch(db, batch_id, warnings)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return _with_warnings(data, warnings)


@router.post("/export/batch/{batch_id}/file")
def export_batch_to_inbox(batch_id: int, db: Session = Depends(get_db)):
    """把批次导出成文件投到 data/inbox/，供拷到另一台电脑。

    同时校验一遍导出结果能被自己的 schema 接受——导出端与导入端分离后，
    这条自检是唯一能保证「导出的 bundle 一定回得来」的护栏。
    """
    import json

    from ..services import bridge, bundle_import

    warnings: list[str] = []
    try:
        data = bridge.export_batch(db, batch_id, warnings)
    except ValueError as e:
        raise HTTPException(404, str(e))

    try:
        bundle_import.validate_bundle(data)
    except ValueError as e:
        raise HTTPException(500, f"导出的 bundle 未通过自身校验（这是缺陷）：{e}")

    batch = db.get(ImportBatch, batch_id)
    safe_title = re.sub(r'[\\/:*?"<>|]', "_", batch.book.title if batch and batch.book else f"batch{batch_id}")
    name = f"导出-{safe_title}-批次{batch_id}.json"
    path = INBOX_DIR / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "file": name, "questions": len(data["questions"]),
            "warnings": warnings}


@router.get("/export/book/{book_id}")
def export_book_api(book_id: int, db: Session = Depends(get_db)):
    """把整本书导出为单个 bundle（跨批次合并，同题只出一次）。"""
    from ..services import bridge

    warnings: list[str] = []
    try:
        data = bridge.export_book(db, book_id, warnings)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return _with_warnings(data, warnings)


@router.post("/export/book/{book_id}")
def export_book_to_inbox(book_id: int, db: Session = Depends(get_db)):
    """把整本书导出为文件投到 data/inbox/，供拷到另一台电脑。

    POST 与上面的 GET 语义不同：GET 只返回 JSON 供程序取用，
    POST 会落一个文件。手工搬运用 POST 更省事——
    直接去 data/inbox/ 拿那个文件即可。
    """
    import json

    from ..models import Book
    from ..services import bridge, bundle_import

    warnings: list[str] = []
    try:
        data = bridge.export_book(db, book_id, warnings)
    except ValueError as e:
        raise HTTPException(404, str(e))

    try:
        bundle_import.validate_bundle(data)
    except ValueError as e:
        raise HTTPException(500, f"导出的 bundle 未通过自身校验（这是缺陷）：{e}")

    book = db.get(Book, book_id)
    safe_title = re.sub(r'[\\/:*?"<>|]', "_", book.title if book else f"book{book_id}")
    name = f"导出-{safe_title}.json"
    (INBOX_DIR / name).write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "file": name, "questions": len(data["questions"]),
            "warnings": warnings}
