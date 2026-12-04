"""会话心跳：让服务知道「还有页面在用」，以及页面什么时候走了。

两个端点：

- `POST /api/session/ping`     页面每 5 秒报一次「我还开着」
- `POST /api/session/goodbye`  页面即将被卸载时报一次「我要走了」

判定逻辑与超时阈值都在 `..session`，这里只做 HTTP 层。

## 为什么单独这两个端点，不复用别的接口

- 复用 `/api/health`：`launcher.py` 自己会轮询它，等于替用户「假装在用」，
  服务永远不会退出。
- 复用业务接口（`/api/stats` 之类）：Agent 与脚本也会调它们，用户关掉
  页面之后如果还有后台任务在跑，服务就退不掉了。

只有**专供页面**的端点才能表达「有人在看着界面」这件事。

## 为什么还需要 goodbye

只有 ping 也能工作（靠兜底超时），但兜底超时被定得很宽（120 秒），
因为要容忍 macOS 上最小化后浏览器把后台定时器降到约 60 秒一次。
那 120 秒对「正常关闭」来说太久了：用户关掉页面后马上点更新，会撞上
「端口被占用」，而这正是这套功能要消除的麻烦。

goodbye 让「正常关闭」走一条快速通道（`GRACE_AFTER_GOODBYE` 5 秒），
兜底超时只管崩溃、断电、强杀这些发不出告别的场景。两条路各自取极值。

**goodbye 不是「确定要退出」**：`pagehide` 在刷新和站内跳转时也会触发。
所以它只记一个时刻，5 秒内若有新的 ping 就撤销（刷新场景），
没有才退（关闭场景）。

## 为什么是 POST

写请求要过 `SecurityMiddleware` 的 Origin 校验（见 security.py）。这两个
端点本身不改数据，但它们决定「服务什么时候关」，属于影响运行状态的动作，
让它们走一遍 Origin 校验是合适的：一个跨源页面不该能替用户续命服务，
也不该能把用户的服务关掉。
"""
from __future__ import annotations

from fastapi import APIRouter

from ..session import (GRACE_AFTER_GOODBYE, PING_INTERVAL, watcher)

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


@router.post("/goodbye")
def goodbye():
    """页面即将被卸载。服务端等一个宽限期，看它会不会回来重新打卡。

    前端用 `navigator.sendBeacon` 调它——页面卸载过程中普通 `fetch` 会被
    取消，而 `sendBeacon` 由浏览器接管发送，页面关掉也能送达。
    """
    w = watcher()
    if w is None:
        return {"watched": False, "grace": 0}
    w.goodbye()
    return {"watched": True, "grace": GRACE_AFTER_GOODBYE}
