"""服务随页面退出：浏览器 GUI 关掉后，后台服务自己收摊。

## 为什么需要这个

程序的使用方式就是「双击启动 → 在浏览器里用 → 用完关掉页面」。但早先
服务进程与浏览器之间没有任何关联：`launcher.py` 起完服务就退出，服务
便一直挂着占住 8100。后果是每次更新都要用户自己去任务管理器里找进程，
否则「更新完重启」根本不成立——重启只是又打开一个旧服务。

这在真实使用里反复卡住更新流程，所以必须让服务能自己退出。

## 判据：页面的心跳，而不是浏览器的进程

能想到的几种判据都有致命缺陷：

- **浏览器进程还在不在**：用户在多个标签页里开着别的东西，浏览器永远不退；
  反过来浏览器崩溃重启也会让进程号变。
- **`beforeunload` / `unload` 发一次「再见」**：不可靠。标签页崩溃、断电、
  强制结束时这个事件不触发；而单页应用里刷新、跳转也会触发它，
  误判成「用户关了」会把正在用的服务杀掉。
- **`sendBeacon` 在 `pagehide` 里发**：比上一条好，但同样区分不了
  「刷新」和「关闭」。刷新后页面会在几百毫秒内重新出现，关闭则不会。

所以用**正向心跳**：页面活着就每隔几秒打一次卡，服务发现「已经很久没有
任何页面在打卡」才认为没人用了。这个判据天然对刷新、跳转、崩溃、断电
全都正确——它们的共同点只是「之后不再有心跳」。

## 谁来打卡、谁不算

只认**页面**的心跳，不认其它请求。这点很关键：Agent、脚本、`curl` 都会
调 API，但它们在用户关掉页面之后可能还在跑。如果按「有没有请求」判断，
有后台任务时服务就永远不退。所以心跳是一个**专用端点**
（`POST /api/session/ping`），只有前端会调它。

反过来，`/api/health` 也不能算打卡：`launcher.py` 自己会轮询它。

## 首次打卡之前不启动倒计时

`launcher.py` 起完服务到浏览器真正加载页面之间有一段空档（浏览器冷启动
可能要十几秒）。如果服务一起来就开始倒计时，冷启动慢的机器上服务会在
页面出现之前自己退出。所以倒计时只在**收到过至少一次心跳之后**才开始。
"""
from __future__ import annotations

import logging
import os
import threading
import time

log = logging.getLogger("exqm.session")

# 开关：只有**由启动器拉起的服务**才装心跳判据。
#
# 为什么默认关闭而不是默认开启：这个判据会**结束进程**，误判的代价很大，
# 所以让「谁会开启」这件事显式化。`launcher.py` 起服务时设置它；
# 开发时 `uvicorn --reload` 直跑、跑测试、以及任何手工起的服务都不受影响。
#
# 换句话说：用户双击启动的那条路会随页面退出，开发环境不会突然自己关掉。
ENV_SESSION_WATCH = "EXQM_SESSION_WATCH"

# 关掉自动退出：即使启动器设了上面那个变量，也可以用它强行保留服务。
#
# 什么时候需要它：跑自动化测试、长时间挂着当本地服务用（比如让 Agent
# 连续跑几小时的拆解任务）、或者排查「服务为什么自己退了」时先关掉。
ENV_KEEP_ALIVE = "EXQM_KEEP_ALIVE"

# 页面每隔多久打一次卡。5 秒足够跟上，也不至于让日志刷屏。
PING_INTERVAL = 5.0

# 多久没心跳就认为页面已经关掉。**这是兜底判据，不是主判据。**
#
# 为什么定在 120 秒（而不是 30 秒）：在 macOS 上最小化窗口后，浏览器会把
# 后台页面的定时器降频——Chrome / Safari 对不可见页面是**约 60 秒一次**，
# 更久还可能叠加 App Nap 之类的节能机制。30 秒的阈值撑不过一个降频周期，
# 于是用户只是把窗口收进 Dock，服务就被判成「没人用了」而退出；再点 Dock
# 时页面已经连不上服务。这个现象在 macOS 上真实发生并被报告过。
#
# 60 秒的降频周期要求阈值至少 2 倍余量，120 秒给到 2 个周期，能扛过
# 一次被推迟的打卡。
#
# 为什么拉长到 120 秒不会让「关掉页面后要干等两分钟」变糟：**正常关闭
# 走的是告别信号**（见 `goodbye()` 与 `GRACE_AFTER_GOODBYE`），几秒内就
# 收摊。这个超时只在页面崩溃、断电、强杀进程——那些发不出告别信号的
# 情况——才起作用。分两条路各自取极值，比用一个折中值同时讨好两边好。
STALE_AFTER = 120.0

# 收到告别信号后等多久才退出。
#
# 这个宽限期是**刷新**能正常工作的关键。`pagehide` 在「关闭标签页」和
# 「刷新 / 站内跳转」时都会触发，前端**无法区分**这两者（这正是当初放弃
# 「关闭时发再见」、改用正向心跳的原因）。
#
# 但换个角度想：区分不了也没关系，只要给几秒宽限——
#
#   刷新：告别 → 页面重新加载 → 1 秒内重新打卡 → 退出被取消，一切正常
#   关闭：告别 → 没有后续打卡 → 宽限期到，服务退出
#
# 于是「关闭」能立刻收摊，而「刷新」不会被误杀。宽限期要比一次正常的
# 页面重载长（含浏览器重建上下文的开销），5 秒足够，又不至于让用户等。
GRACE_AFTER_GOODBYE = 5.0

# 允许覆盖兜底超时（秒）。**只用于排障与自动化验证**：正常使用不该调它，
# 调小了会在用户最小化窗口时误杀服务。写在这里是因为验证「兜底超时真的
# 会触发」必须能在几十秒内跑完，而不是干等 120 秒。
#
# 注意它只影响兜底那条路，不影响告别的 5 秒宽限期——那个由
# `GRACE_AFTER_GOODBYE` 控制，不是同一个判据。
ENV_STALE_AFTER = "EXQM_SESSION_STALE_AFTER"


def stale_after() -> float:
    """当前生效的超时阈值。

    **每次读，不缓存**：环境变量在进程启动后不再变，但没有理由把读它
    这件事算成一个需要失效的缓存。更重要的是模块级常量可以被同进程的
    调用方改掉（测试就这么做），构造时把值拿走会让那种改动静默失效。
    """
    raw = (os.environ.get(ENV_STALE_AFTER) or "").strip()
    if raw:
        try:
            v = float(raw)
            if v > 0:
                return v
        except ValueError:
            log.warning("%s 不是合法数字：%r，按默认 %.0f 秒处理",
                        ENV_STALE_AFTER, raw, STALE_AFTER)
    return STALE_AFTER

# 扫描间隔。比 STALE_AFTER 小一个数量级，判定才不会拖后太多。
_TICK = 2.0


def _env_flag(name: str) -> bool:
    """环境变量是否被显式打开（未设置、空、0、false、no 都算关）。"""
    v = (os.environ.get(name) or "").strip().lower()
    return v not in ("", "0", "false", "no")


def enabled() -> bool:
    """这个进程该不该装心跳判据。

    两个条件都要满足：启动器要求装（`EXQM_SESSION_WATCH`），
    且用户没有强行取消（`EXQM_KEEP_ALIVE`）。后者优先——它是排障用的
    逃生门，必须能压过前者。
    """
    return _env_flag(ENV_SESSION_WATCH) and not _env_flag(ENV_KEEP_ALIVE)


class SessionWatcher:
    """记录最后一次心跳，超时后调用 `on_idle`。

    刻意做成普通对象而不是中间件：判定是「多久没心跳」，与请求处理流程
    无关。中间件只在每次心跳时顺带更新一个时间戳。
    """

    def __init__(self, on_idle, *, stale_after: float | None = None,
                 tick: float = _TICK, clock=time.monotonic):
        self._on_idle = on_idle
        # None 表示「用当前生效的阈值」，在每次判定时读。不在这里固化：
        # 默认参数在函数定义时就被求值，之后改模块常量或环境变量都不会
        # 生效——那个失效模式很隐蔽（改了半天，行为一动不动）。
        self._stale_after = stale_after
        self._tick = tick
        self._clock = clock
        self._last: float | None = None
        # 最近一次「页面要走了」的时刻。见 goodbye() 与 GRACE_AFTER_GOODBYE。
        self._goodbye_at: float | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._fired = False
        # 不允许退出的原因。非空时即使超时也不退（见 hold/release）。
        self._holds: set[str] = set()

    # -------------------------------------------------- 暂停退出
    def hold(self, reason: str) -> None:
        """临时禁止退出。用于「正在做的事不能被中断」。

        目前的唯一场景是**在线更新**：它替换几十到几百个文件，中途把服务
        关掉会让程序目录停在「一半新一半旧」的状态——那是比更新失败严重
        得多的故障，而且用户完全没有心理准备（他只是顺手关了个标签页）。

        用理由字符串而不是计数器：同一个理由重复 hold 不该让计数漏减，
        而遗漏一个 release 就会让服务永久常驻（也是真实可能的 bug）。
        用集合，重复 hold 天然幂等。
        """
        with self._lock:
            self._holds.add(reason)
        log.info("暂停自动退出：%s", reason)

    def release(self, reason: str) -> None:
        """解除暂停。没有对应 hold 时静默返回（release 必须比 hold 更宽容）。"""
        with self._lock:
            had = reason in self._holds
            self._holds.discard(reason)
        if had:
            log.info("恢复自动退出：%s", reason)

    @property
    def held(self) -> bool:
        with self._lock:
            return bool(self._holds)

    # -------------------------------------------------- 页面侧
    def ping(self) -> None:
        """页面打了一次卡。"""
        with self._lock:
            self._last = self._clock()
            # 打卡即表示「我又在了」，撤销之前的告别。刷新、bfcache 恢复、
            # 以及任何一次正常的定时打卡都会走到这里。
            self._goodbye_at = None

    def goodbye(self) -> None:
        """页面说自己要被卸载了。

        `pagehide` 在「关闭」和「刷新 / 跳转」时都会触发，前端区分不了。
        所以这里**不当成确定要退出**，只记一个时刻，并等
        `GRACE_AFTER_GOODBYE` 秒看页面会不会回来重新打卡：

            刷新 → 重新加载后 1 秒内打卡 → `ping()` 清掉告别 → 不退
            关闭 → 没有后续打卡 → 宽限期满，退出

        这样做的好处是「关闭」能立刻收摊（5 秒），不必等满 `STALE_AFTER`
        那 120 秒的兜底超时——否则用户关掉页面后马上点更新，仍然会撞上
        「端口被占用」。
        """
        with self._lock:
            self._goodbye_at = self._clock()

    @property
    def seen(self) -> bool:
        """是否已收到过至少一次心跳。"""
        with self._lock:
            return self._last is not None

    def idle_seconds(self) -> float | None:
        """距上次心跳多久。还没收到过心跳时返回 None。"""
        with self._lock:
            last = self._last
        if last is None:
            return None
        return self._clock() - last

    @property
    def threshold(self) -> float:
        """当前生效的超时阈值（秒）。"""
        return self._stale_after if self._stale_after is not None else stale_after()

    # -------------------------------------------------- 判定侧
    def goodbye_remaining(self) -> float | None:
        """告别宽限期还剩多久。没有告别时返回 None。

        返回 None 与「剩 0 秒」必须区分：前者表示「没收到过告别，走兜底
        超时」，后者表示「告别已经过了宽限期」。混成一个值会让日志说不清
        是哪种情况退出的。
        """
        with self._lock:
            at = self._goodbye_at
        if at is None:
            return None
        return GRACE_AFTER_GOODBYE - (self._clock() - at)

    def should_exit(self) -> bool:
        """现在该不该退出。

        两条判据，**告别优先**：

        1. 收到过告别、且宽限期已过 → 退。这是正常关闭（关标签页 / 窗口）
           的路径，5 秒内收摊，用户不必等两分钟的兜底超时。
        2. 否则按兜底超时。这条覆盖崩溃、断电、强杀进程——它们发不出
           告别信号，只能靠「很久没有心跳」发现。

        `held` 必须最先判断：更新期间无论如何都不退出。
        """
        if self.held:
            return False

        remaining = self.goodbye_remaining()
        if remaining is not None:
            return remaining <= 0

        idle = self.idle_seconds()
        # idle is None：还没有页面连上来过。此时不能退出，否则服务在
        # 浏览器冷启动期间就自己关掉了。
        return idle is not None and idle >= self.threshold

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop,
                                        name="exqm-session", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self._tick):
            if self._fired:
                return
            if self.should_exit():
                self._fired = True
                self._log_exit()
                try:
                    self._on_idle()
                except Exception:                # noqa: BLE001
                    log.exception("空闲退出回调失败")
                return

    def _log_exit(self) -> None:
        """写一句能区分「正常关闭」与「异常掉线」的日志。

        排障时这两者的下一步完全不同：前者正常，后者要查是不是页面崩了、
        机器休眠了、或者网络断了。只写「已 N 秒没有页面在用了」看不出区别。
        """
        if self.goodbye_remaining() is not None:
            log.info("页面已关闭（收到告别信号），服务退出。")
            return
        log.info("已 %.0f 秒没有页面在用了，服务退出。",
                 self.idle_seconds() or 0.0)


# 进程内唯一的判定器。路由与启动逻辑都从这里取，避免两处各持一份状态
# 导致「页面在打卡、判定器却以为没人」。
_watcher: SessionWatcher | None = None


def watcher() -> SessionWatcher | None:
    return _watcher


def install(on_idle) -> SessionWatcher:
    """装一个判定器并开始计时。只能装一次。"""
    global _watcher
    if _watcher is None:
        _watcher = SessionWatcher(on_idle)
    return _watcher
