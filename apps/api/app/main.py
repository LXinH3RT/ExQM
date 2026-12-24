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

from .config import ALLOWED_ORIGINS, API_HOST, WEB_DIST, ensure_dirs
from .db import SessionLocal, init_db
from .routers import (answers, books, ingest, kp, liveness, meta, papers,
                      questions, updates)
from .security import SecurityMiddleware
from .version import __version__
from .web_static import CachedStaticFiles

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("exqm")

app = FastAPI(title="ExQM", version=__version__,
              description="题库与组卷系统：资料拆解入库 → 对纲校验 → 自动组卷导出 PDF")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
    allow_credentials=False,
)
app.add_middleware(SecurityMiddleware)

app.include_router(books.router)
app.include_router(questions.router)
app.include_router(papers.router)
app.include_router(ingest.router)
app.include_router(answers.router)
app.include_router(kp.router)
app.include_router(meta.router)
app.include_router(updates.router)
app.include_router(liveness.router)


@app.on_event("startup")
def startup() -> None:
    ensure_dirs()
    init_db()
    _check_schema()
    _check_registry()
    _warn_if_exposed()
    _watch_session()


def _check_schema() -> None:
    """库版本与应用版本必须一致，不一致就明确报出来。

    ## 为什么需要这条

    迁移只在 `init_db()` 这一刻跑。任何绕过它的路径（旧版本程序打开新版库、
    手工跑脚本、备份回滚后忘了升级）都会读到**半套 schema**——列缺了、
    索引没了，而代码照常运行，报错会出现在很远的地方（某个字段读不到）。

    实测本地库曾落后两个版本（v8 vs 代码 v10），`questions` 里没有
    `answer_images` / `answer_crops`，直到某个接口用它才炸出
    「no such column」。这条断言把问题提前到启动那一刻。

    只写日志、不抛异常：起不来比「带着旧 schema 跑」更糟——用户至少还能
    进界面看提示，也该有机会自己备份。
    """
    from .db import info

    state = info()
    if state["version"] == state["expected"]:
        return
    log.error(
        "库架构版本不一致：库里是 v%s，程序需要 v%s。"
        "多半是用旧版程序打开了新版库，或迁移被跳过。"
        "请升级到最新版本再打开；若刚回滚过备份，重新启动一次即可补齐。",
        state["version"], state["expected"])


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


_SERVER = None


def _watch_session() -> None:
    """页面全关了就退出进程。

    ## 为什么用 `Server.should_exit` 而不是 `sys.exit()` / 发信号

    uvicorn 跑在自己的事件循环里，`sys.exit()` 在别的线程里抛 `SystemExit`
    只会结束那个线程，主循环照旧；`os.kill(os.getpid(), SIGINT)` 在 Windows
    上会走 `KeyboardInterrupt`，把一次正常收摊变成一条异常堆栈，而且
    Windows 的信号语义与 POSIX 不一致，不能指望。

    `Server.should_exit = True` 是 uvicorn 自己的收摊开关：它会让
    serve 循环走正常的 shutdown 流程——关闭监听套接字、等在途请求结束、
    触发 shutdown 事件、正常返回。实测这样退出后端口立刻释放，退出码 0。

    ## 为什么在这里而不是在 launcher 里等

    启动器起完服务就退出了（它是双击后一闪而过的那个进程）。让它留着等
    会和 `start.bat` 的「立刻返回」设计冲突，也会让任务管理器里多一个
    常驻的 pythonw。判定放在服务进程自己身上最直接。
    """
    from . import session

    if not session.enabled():
        return

    srv = _SERVER
    if srv is None:
        log.info("未由启动器托管，不启用「随页面退出」。")
        return

    def on_idle() -> None:
        srv.should_exit = True

    w = session.install(on_idle)
    w.start()
    log.info("已启用「随页面退出」：连续 %.0f 秒没有页面心跳后自动关闭服务。",
             w.threshold)


if WEB_DIST.exists():
    app.mount("/", CachedStaticFiles(directory=WEB_DIST, html=True), name="web")
else:
    @app.get("/")
    def root():
        return {"app": "tiku-studio", "docs": "/docs",
                "hint": "前端未构建：cd apps/web && pnpm install && pnpm build"}


def main() -> None:
    """直接以 `python -m app.main` 运行（启动器用的就是这条路径）。

    刻意不用 `uvicorn.run(app, ...)`：那个便捷函数内部自己建 Server 又
    立刻丢弃引用，我们就拿不到句柄，也就没法让「页面全关了就退出」生效。
    自己建 Server 是为了握住它。
    """
    global _SERVER

    import uvicorn

    from .config import API_HOST, API_PORT

    config = uvicorn.Config(app, host=API_HOST, port=API_PORT,
                            log_level="info")
    _SERVER = uvicorn.Server(config)
    _SERVER.run()


if __name__ == "__main__":
    main()
