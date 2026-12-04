"""会话心跳：让服务知道「还有页面在用」。

端点只有一个 `POST /api/session/ping`，由前端每 5 秒调一次。判定逻辑与
超时阈值都在 `..session`，这里只做 HTTP 层。

## 为什么单独一个端点，不复用别的接口

- 复用 `/api/health`：`launcher.py` 自己会轮询它，等于替用户「假装在用」，
  服务永远不会退出。
- 复用业务接口（`/api/stats` 之类）：Agent 与脚本也会调它们，用户关掉
  页面之后如果还有后台任务在跑，服务就退不掉了。

只有**专供页面**的端点才能表达「有人在看着界面」这件事。

## 为什么是 POST

写请求要过 `SecurityMiddleware` 的 Origin 校验（见 security.py）。心跳
本身不改数据，但它决定「服务什么时候关」，属于影响运行状态的动作，
让它走一遍 Origin 校验是合适的：一个跨源页面不该能替用户续命服务。
"""
from __future__ import annotations

from fastapi import APIRouter

from ..session import PING_INTERVAL, watcher

router = APIRouter(prefix="/api/session", tags=["session"])


@router.post("/ping")
def ping():
    """页面报一次「我还开着」。返回心跳间隔，供前端按服务端配置走。"""
    w = watcher()
    if w is None:
        # 没装判定器（开发直跑、跑测试、或 EXQM_KEEP_ALIVE 关闭时）。
        # 照样返回 200：前端不必区分，它只管按 interval 打卡。
        return {"watched": False, "interval": 0}
    w.ping()
    return {"watched": True, "interval": PING_INTERVAL}
