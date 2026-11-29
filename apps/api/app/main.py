"""tiku-studio API 入口。

- 开发：uvicorn app.main:app --app-dir apps/api --reload（前端另用 vite dev）
- 生产：uvicorn 直接挂载 apps/web/dist 的构建产物，单进程即可用

启动**不导入任何种子数据**。早先版本在空库时自动导入 seed/ 下的样例题库，
后果是首次启动就凭空多出与用户素材无关的一年级自编卷，且这些题默认
confirmed、混进组卷池。seed/ 现在只作为测试夹具与纲的来源，要导入请显式执行
`python scripts/seed_demo.py`。
"""
import json
import logging
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import WEB_DIST, ensure_dirs
from .db import SessionLocal, init_db
from .routers import answers, books, ingest, meta, papers, questions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("exqm")

app = FastAPI(title="ExQM", version="0.1.0",
              description="题库与组卷系统：资料拆解入库 → 对纲校验 → 自动组卷导出 PDF")
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])

app.include_router(books.router)
app.include_router(questions.router)
app.include_router(papers.router)
app.include_router(ingest.router)
app.include_router(answers.router)
app.include_router(meta.router)


@app.on_event("startup")
def startup() -> None:
    ensure_dirs()
    init_db()
    _check_registry()


def _check_registry() -> None:
    """启动自检：题型清单必须自洽，否则组卷配额会静默失效。"""
    from .services.qtypes import validate_registry

    problems = validate_registry()
    for p in problems:
        log.error("题型清单自检失败: %s", p)
    if not problems:
        log.info("题型清单自检通过")


if WEB_DIST.exists():
    app.mount("/", StaticFiles(directory=WEB_DIST, html=True), name="web")
else:
    @app.get("/")
    def root():
        return {"app": "tiku-studio", "docs": "/docs",
                "hint": "前端未构建：cd apps/web && npm install && npm run build"}


def main() -> None:
    import uvicorn
    from .config import API_PORT

    uvicorn.run(app, host="0.0.0.0", port=API_PORT)


if __name__ == "__main__":
    main()
