"""版本与在线更新接口。

四个端点，都在 `/api` 前缀下：

- `GET  /api/version`  当前版本与运行方式（源码 / 免安装包）
- `GET  /api/update/check`    查最新发布（带缓存，见下）
- `GET  /api/update/plan`     列出需要下载哪些文件（只读预览）
- `POST /api/update/apply`    执行更新（后台线程，立即返回）
- `GET  /api/update/progress` 轮询进度

## 为什么 check 要缓存

设置页一打开就会调它，而 GitHub 的匿名 API 是**每小时 60 次**。用户
反复刷新页面、或者多开几个标签页，很快就把额度用光，之后所有更新
检查都报「403 限流」——看起来像功能坏了。所以成功的结果缓存 10 分钟，
失败的结果缓存 30 秒（失败可能是临时的网络抖动，不值得缓存太久）。
缓存只在内存里，重启即失效，不需要清理逻辑。

## 为什么 apply 放后台线程

一次更新要下载并校验几十到几百个文件，几十秒。同步执行会让浏览器
等到超时（前端 fetch 没有设置长超时），用户看到的是「更新失败」，
而实际上服务端还在老老实实地做。所以立刻返回、由前端轮询进度。
"""
from __future__ import annotations

import threading
import time

from fastapi import APIRouter, HTTPException

from ..config import ROOT, WEB_DIST
from ..services import updater
from ..version import __version__, is_newer, platform_tag
from ..web_static import front_build

router = APIRouter(prefix="/api", tags=["update"])

# 详见模块文档：GitHub 匿名接口每小时 60 次，必须缓存
_CACHE_TTL_OK = 600
_CACHE_TTL_ERR = 30
_cache: dict = {"at": 0.0, "data": None}
_cache_lock = threading.Lock()


def _cached_check() -> dict:
    now = time.time()
    with _cache_lock:
        data = _cache["data"]
        if data is not None:
            ttl = _CACHE_TTL_OK if not data.get("error") else _CACHE_TTL_ERR
            if now - _cache["at"] < ttl:
                return dict(data, cached=True)
    fresh = updater.check()
    with _cache_lock:
        _cache["at"] = time.time()
        _cache["data"] = fresh
    return dict(fresh, cached=False)


@router.get("/version")
def version():
    """当前版本。前端「设置」页与启动器都用它。

    `root` 是**服务进程实际加载的目录**（`config.ROOT`），启动器靠它判断
    「8100 上应答的是不是我这个目录的服务」。

    为什么必须有这一项：启动器原先只问 `/api/health` 是否 200，不问这个
    200 是谁给的。于是只要端口上有个活着的服务——**哪怕是另一个目录的、
    或更新前遗留的旧进程**——启动器就认为「已就绪」，跳过启动直接开浏览器。
    用户双击了新包，看到的却是旧版本界面，或干脆是另一个安装的界面，
    而日志还写着「已加载新版本」。

    目录不同 → 不是同一个安装；目录相同但版本不同 → 内存里还是旧代码。
    两种情况都必须报出来，而不是替用户「凑合着用」。

    `front_build` 是**磁盘上前端产物**的构建指纹，前端拿它跟自己编译期
    的常量比：不一致说明浏览器里跑的是旧页面（更新换了文件，但那个标签页
    没重新加载）。这个字段只用于让前端自愈，不参与任何业务判断。
    """
    meta = updater._local_meta()
    return {
        "version": __version__,
        "platform": platform_tag(),
        # 服务实际加载的目录。启动器做身份比对用，不要删。
        "root": str(ROOT),
        # 免安装包里才有 VERSION；源码运行时为 False，前端据此隐藏
        # 「一键更新」按钮，只给一句「请用 git pull」。
        "packaged": updater.available(),
        # 磁盘上前端产物的构建指纹。前端比自己那份，不一致就自动重载。
        "front_build": front_build(WEB_DIST),
        "build": {
            "python": meta.get("python"),
            "built_at": meta.get("built_at"),
            "runtime": meta.get("runtime"),
        },
    }


@router.get("/update/check")
def check():
    """查最新发布。连不上 GitHub 时返回 has_update=False + error 说明。"""
    return _cached_check()


@router.get("/update/plan")
def get_plan():
    """预览这次更新会下载多少。不改任何东西。"""
    try:
        p = updater.plan()
    except updater.UpdateError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    # zip 只是回落路径，不在预览里展示体积（会让人误以为要下整包）
    p.pop("zip", None)
    # 内部字段，不该给前端。前缀下划线在接口层显式剔除——
    # 靠「调用方不会看」来保护内部字段，迟到会被某个打印语句泄露出去。
    p.pop("_manifest_files", None)
    return p


@router.post("/update/apply")
def apply_update():
    """开始更新。立刻返回，用 /api/update/progress 轮询。"""
    if not updater.available():
        raise HTTPException(
            status_code=400,
            detail="当前是源码运行，请用 git pull 更新。",)
    state = updater.progress()
    if state["running"]:
        raise HTTPException(status_code=409, detail="已经有一个更新在进行中。")

    result: dict = {}

    def run() -> None:
        try:
            result.update(updater.apply())
        except updater.UpdateError as e:
            # 失败原因已经写进 progress()，这里不需要再抛
            result["error"] = str(e)
        except Exception as e:                   # noqa: BLE001
            result["error"] = f"更新失败：{e}"

    threading.Thread(target=run, name="exqm-update", daemon=True).start()
    return {"started": True}


@router.get("/update/progress")
def update_progress():
    """进度。`stage` 取 idle / planning / downloading / applying / done / failed。"""
    return updater.progress()


@router.get("/update/state")
def update_state():
    """上一次更新的结果记录（重启后仍可查，用于排障）。"""
    return updater.last_state()


@router.get("/update/latest-note")
def latest_note():
    """最新版的更新说明。设置页展开「更新内容」时用，走同一份缓存。"""
    data = _cached_check()
    return {
        "latest": data.get("latest"),
        "notes": data.get("notes") or "",
        "published_at": data.get("published_at"),
        "newer": bool(data.get("latest")) and is_newer(data.get("latest"),
                                                       __version__),
        "page": data.get("page"),
        "error": data.get("error"),
    }
