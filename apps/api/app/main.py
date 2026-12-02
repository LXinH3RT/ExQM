"""tiku-studio API 入口。

- 开发：uvicorn app.main:app --app-dir apps/api --reload（前端另用 vite dev）
- 生产：uvicorn 直接挂载 apps/web/dist 的构建产物，单进程即可用

启动**不导入任何数据**，题库从空开始。

早先版本在空库时自动导入随包分发的样例题库，后果是首次启动就凭空多出
与用户素材无关的题目，且这些题默认 confirmed、混进组卷池。那份种子内容
已在 1.1.0 移除（它来自受版权保护的课本），现在**没有任何内置数据**：
纲与题都要由用户用自己的资料建，见 `agent/AGENTS.md`。
"""
import json
import logging
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import ALLOWED_ORIGINS, API_HOST, WEB_DIST, ensure_dirs
from .db import SessionLocal, init_db
from .routers import answers, books, ingest, meta, papers, questions, updates
from .security import SecurityMiddleware
from .version import __version__

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("exqm")

app = FastAPI(title="ExQM", version=__version__,
              description="题库与组卷系统：资料拆解入库 → 对纲校验 → 自动组卷导出 PDF")

# 中间件顺序：**后加的在外层**。SecurityMiddleware 必须最外层——
# 未通过 Host/Origin 校验的请求不该走到 CORS 处理逻辑里。
#
# CORS 不能写 ["*"]：那等于允许任意网页读走本机题库与设置（含 API key 前缀）。
# 真实前端是同源部署，同源请求不触发 CORS，这份白名单只为 vite dev 与
# 显式调试存在。
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
    allow_credentials=False,          # 本系统不用 cookie，关掉可缩小攻击面
)
app.add_middleware(SecurityMiddleware)

app.include_router(books.router)
app.include_router(questions.router)
app.include_router(papers.router)
app.include_router(ingest.router)
app.include_router(answers.router)
app.include_router(meta.router)
app.include_router(updates.router)


@app.on_event("startup")
def startup() -> None:
    ensure_dirs()
    init_db()
    _check_registry()
    _warn_if_exposed()


def _warn_if_exposed() -> None:
    """监听地址被改宽时在日志里大声说出来。

    `API_HOST` 写死回环，但 uvicorn CLI 的 `--host 0.0.0.0` 可以绕过 `main()`
    ——文档里那条启动命令就是 CLI 形式。这里读不到 uvicorn 的实际绑定参数，
    所以做的是「说清楚当前默认」而不是「检测违规」。

    真正的防线不在这里，而在 `security.SecurityMiddleware`：非回环来源的
    请求一律 403，没有任何开关可以放开。
    """
    log.info("监听 %s（仅本机可访问，非本机来源的请求一律拒绝）。", API_HOST)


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
    from .config import API_HOST, API_PORT

    # 只绑回环。这不是可配置项，理由见 config.API_HOST 的注释：
    # 跨机共享题库靠导出/导入 bundle 文件，不需要对外提供 HTTP 服务。
    uvicorn.run(app, host=API_HOST, port=API_PORT)


if __name__ == "__main__":
    main()
