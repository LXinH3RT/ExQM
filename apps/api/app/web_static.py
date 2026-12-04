"""前端静态资源服务：在默认 `StaticFiles` 之上补一层缓存语义。

## 为什么要专门做这件事

`StaticFiles` 的默认响应**不带 `Cache-Control`**。浏览器于是按自己的启发式
规则缓存：资源多久算过期，取决于它的 `Last-Modified` 到现在过了多久。
对这套系统的后果是具体而严重的：

- 更新替换了 `index.html`、换了 JS 的文件名（Vite 带内容哈希），
  但浏览器认为缓存还新鲜，连请求都不发；
- 服务端日志里于是看不到新的 `GET /`，只有旧 JS 的残留请求；
- 用户看着完全正常的旧界面，反馈「更新了但功能没修好」。

2026-12 的真机反馈就是这样：磁盘上确实已经是新版，浏览器跑的是旧页面。

## 两类资源，两种策略

1. **带哈希的静态资源**（`/assets/index-<hash>.js`、KaTeX 字体）：内容变了
   文件名就变，可以放心长缓存——`immutable`，一年。这是 Vite 默认工作方式
   假设的前提，缺少这个头只是白丢性能。
2. **入口文件**（`index.html`、`build.json` 等所有不带哈希的东西）：
   必须每次向服务端确认。用 `no-cache` 而不是 `no-store`——`no-cache`
   的意思是「可以存，但用之前必须验证」，配合 ETag 命中时是 304，
   既不浪费带宽也不会拿到旧内容；`no-store` 连存都不存，每次都全量下。

**SPA 路由不能在这里处理**：前端用的是 hash 路由（`createWebHashHistory`），
路径部分永远是 `/`，不存在「服务端要回落到 index.html」的情况。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from starlette.responses import Response
from starlette.staticfiles import StaticFiles

log = logging.getLogger("exqm.web")

# 带内容哈希的资源目录。Vite 把 entry 与它的依赖都放在这里，
# 文件名形如 `index-C0gyZvoo.js`、`KaTeX_Main-Regular-B22Nviop.woff2`。
_HASHED_PREFIX = "/assets/"

# 长缓存。一年 + immutable：浏览器连条件请求都不发。
_IMMUTABLE = "public, max-age=31536000, immutable"

# 入口文件与其它无名资源：可以缓存，但每次使用前必须验证（走 ETag → 304）。
_REVALIDATE = "no-cache"


def cache_control_for(url_path: str) -> str:
    """这个请求路径该用哪种缓存策略。

    判据只有「在不在 /assets/ 下」——不能按扩展名判断：`build.json`
    也是 `.json`，`index.html` 也是无哈希文件，它们的正确策略完全不同。
    而 Vite 的产物目录约定是稳定的，按目录分比按扩展名分可靠。
    """
    if url_path.startswith(_HASHED_PREFIX):
        return _IMMUTABLE
    return _REVALIDATE


class CachedStaticFiles(StaticFiles):
    """`StaticFiles` + 明确的 `Cache-Control`。

    只重写 `file_response`，不碰查找与 404 逻辑：路径穿越防护、目录索引、
    条件请求、Range 全部沿用 Starlette 的实现。缓存策略是唯一需要补的东西，
    这部分不需要自己重写一遍。

    **不要重写 `get_response`**：在 Starlette 0.41 里它是 `async`，而
    `file_response` 是同步的。在同步的 `get_response` 里调它只会得到一个
    没被 await 的协程对象——测试里报的是
    `coroutine 'StaticFiles.get_response' was never awaited`，而线上表现是
    所有静态资源 500。所有文件响应都会经过 `file_response`，覆盖这一处足够。
    """

    def file_response(self, full_path, stat_result, scope, status_code: int = 200) -> Response:
        resp = super().file_response(full_path, stat_result, scope, status_code)
        url_path = scope.get("path") or ""
        resp.headers["Cache-Control"] = cache_control_for(url_path)
        return resp


def front_build(dist_dir: Path) -> str:
    """读 `dist/build.json` 里的构建指纹。读不到时返回空串。

    `vite.config.js` 的 `buildStamp` 插件每次构建写一次，前端把自己编译期
    的常量与它比对，不一致就自动重新加载（见 `apps/web/src/build-guard.js`）。

    读不到时返回空串而不是编一个值：前端对空串是「放弃比对」，
    这样旧包（没有 build.json）不会因此被反复刷新。
    """
    try:
        data = json.loads((dist_dir / "build.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    value = data.get("build")
    return value if isinstance(value, str) else ""
