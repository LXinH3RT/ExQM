"""会话心跳与缓存的单元测试。

这两块都对应真机上暴露过的问题：

- 更新后界面还是旧的（浏览器缓存 + 只切标签页不重载）；
- 关掉浏览器 GUI 后后台服务不退出，导致下次更新撞端口。

判据必须在这里固定住，否则它们会以「看起来偶发」的方式再次回归。
"""
import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))


def test_hashed_assets_are_immutable():
    """带内容哈希的产物可以长缓存。

    `index-<hash>.js` 的文件名随内容变，缓存一年的风险为零；不给这个头
    只是白丢性能。这是 Vite 默认工作方式假设的前提。
    """
    from app.web_static import cache_control_for

    assert "immutable" in cache_control_for("/assets/index-C0gyZvoo.js")
    assert "max-age=31536000" in cache_control_for("/assets/index-C0gyZvoo.js")


def test_entry_files_must_revalidate():
    """入口文件必须每次向服务端确认，不能长缓存。

    这是「更新后界面还是旧的」的直接原因：`index.html` 与 `build.json`
    一旦被浏览器按启发式规则缓存，新的 JS 文件名就不会被请求到。
    用 `no-cache`（存但必须验证）而不是 `no-store`：配合 ETag 命中是 304，
    既不浪费带宽也不会拿到旧内容。
    """
    from app.web_static import cache_control_for

    for path in ("/", "/index.html", "/build.json"):
        assert cache_control_for(path) == "no-cache", path
        assert "immutable" not in cache_control_for(path), path


def test_cache_policy_is_by_directory_not_extension():
    """判据是目录而不是扩展名。

    `build.json` 与 `index.html` 都不带哈希，而 KaTeX 字体带哈希；
    按扩展名分会把 `build.json` 误判成可长缓存——它正是那个用来发现
    「页面是旧的」的文件，缓存住就完全失效了。
    """
    from app.web_static import cache_control_for

    assert cache_control_for("/build.json") != cache_control_for(
        "/assets/KaTeX_Main-Regular-B22Nviop.woff2")


def test_static_files_sets_cache_control(tmp_path):
    """真的挂上 StaticFiles 时要能发出这个头（不只是函数返回对）。"""
    from starlette.testclient import TestClient
    from app.web_static import CachedStaticFiles

    (tmp_path / "index.html").write_text("<html>hi</html>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc.js").write_text("var x=1", encoding="utf-8")

    from fastapi import FastAPI
    a = FastAPI()
    a.mount("/", CachedStaticFiles(directory=tmp_path, html=True), name="web")
    client = TestClient(a)

    r = client.get("/assets/index-abc.js")
    assert r.headers.get("cache-control", "").find("immutable") >= 0, \
        "带哈希的资源没有长缓存头"

    r = client.get("/")
    assert r.headers.get("cache-control") == "no-cache", \
        "首页没有强制重新验证，更新后用户会看到旧页面"


def test_front_build_reads_dist_stamp(tmp_path):
    from app.web_static import front_build

    assert front_build(tmp_path) == "", "dist 里没有 build.json 时应返回空串"

    (tmp_path / "build.json").write_text('{"build": "abc123"}', encoding="utf-8")
    assert front_build(tmp_path) == "abc123"


def test_front_build_tolerates_broken_json(tmp_path):
    """读坏了要返回空串，不能抛。

    这个函数在 `/api/version` 里被调用，而所有东西都依赖那个接口——
    为一份坏文件让整个版本接口 500，代价远大于收益。
    """
    from app.web_static import front_build

    (tmp_path / "build.json").write_text("{ 不是 json", encoding="utf-8")
    assert front_build(tmp_path) == ""

    (tmp_path / "build.json").write_text('{"build": 42}', encoding="utf-8")
    assert front_build(tmp_path) == "", "非字符串值也该当成没有"


def test_version_endpoint_exposes_front_build():
    """`/api/version` 必须给出前端构建指纹，前端靠它发现自己过期。"""
    from starlette.testclient import TestClient
    from app.main import app

    data = TestClient(app).get("/api/version").json()
    assert "front_build" in data


def test_no_exit_before_first_ping():
    """还没收到过心跳时**不能**退出。

    启动器起完服务到浏览器真的加载页面之间有十几秒空档（浏览器冷启动）。
    如果服务一起来就开始倒计时，慢的机器上页面还没出现服务就自己关了。
    """
    from app.session import SessionWatcher

    fired = []
    w = SessionWatcher(lambda: fired.append(1), stale_after=0.05)
    time.sleep(0.2)
    assert w.should_exit() is False, "没有页面连上来过就判定退出，服务会自己关掉"
    assert not fired


def test_exits_after_stale():
    """收到过心跳、又静默超时之后才退出。"""
    from app.session import SessionWatcher

    w = SessionWatcher(lambda: None, stale_after=0.05)
    w.ping()
    assert w.should_exit() is False
    time.sleep(0.12)
    assert w.should_exit() is True


def test_ping_keeps_alive():
    """持续心跳时必须一直不退——用户正开着页面。"""
    from app.session import SessionWatcher

    w = SessionWatcher(lambda: None, stale_after=0.15)
    for _ in range(4):
        w.ping()
        time.sleep(0.06)
        assert w.should_exit() is False, "还在心跳却判定退出"


def test_idle_threshold_survives_background_throttling():
    """兜底超时要能扛住后台页面的定时器降频。

    **这条阈值在 macOS 上真实出过事故**：最小化窗口后，浏览器把后台页面的
    定时器降到约 60 秒一次（Chrome / Safari 都这样，还可能叠加 App Nap）。
    原来的 30 秒撑不过一个降频周期，于是用户只是把窗口收进 Dock，服务就被
    判成「没人用了」而退出；再点 Dock 里那个窗口时页面已经连不上服务，
    体感是「窗口自己弹回来了」。

    所以要求阈值至少覆盖 **2 个** 60 秒的降频周期，即 120 秒。
    按心跳间隔表达就是 24 倍。
    """
    from app.session import PING_INTERVAL, STALE_AFTER

    periods = STALE_AFTER / 60.0
    assert periods >= 2, (
        f"兜底超时 {STALE_AFTER:.0f}s 只有 {periods:.1f} 个 60 秒降频周期，"
        f"macOS 上最小化窗口会被误判成关闭")
    assert STALE_AFTER >= PING_INTERVAL * 24, (
        f"超时 {STALE_AFTER}s 相对心跳 {PING_INTERVAL}s 太短")


def test_goodbye_exits_within_grace():
    """收到告别、又没有新的心跳 → 宽限期过后退出。

    这是「正常关闭页面」的快速通道。没有它，用户关掉页面后要干等两分钟的
    兜底超时才能重开或更新，等于把原来的麻烦换了个形式。
    """
    from app.session import GRACE_AFTER_GOODBYE
    from app.session import SessionWatcher

    w = SessionWatcher(lambda: None, stale_after=99.0)
    w.ping()
    assert w.should_exit() is False

    w.goodbye()
    assert w.should_exit() is False, "刚发出告别就退出了，刷新会被误杀"
    assert w.goodbye_remaining() is not None
    assert w.goodbye_remaining() <= GRACE_AFTER_GOODBYE


def test_goodbye_is_cancelled_by_a_new_ping():
    """告别之后又有心跳 → 撤销退出。**这就是「刷新」能正常工作的原因。**

    `pagehide` 在刷新时也会触发，前端区分不了「刷新」和「关闭」。
    区分它们的是**之后有没有下一次打卡**：刷新会在 1 秒内重新打卡，
    关闭不会。
    """
    from app.session import SessionWatcher

    w = SessionWatcher(lambda: None, stale_after=99.0)
    w.ping()
    w.goodbye()
    w.ping()
    assert w.goodbye_remaining() is None, "新的打卡没有撤销告别"
    assert w.should_exit() is False, "刷新之后仍然判定退出，页面会失联"


def test_goodbye_does_not_bypass_hold():
    """更新期间即使收到告别也不许退出。

    「关掉页面就退出」与「更新不许中断」是两条互相冲突的要求。告别是更
    激进的退出路径（5 秒 vs 120 秒），如果它能绕过 hold，那么用户在更新
    进行中关掉标签页照样会把替换拦腰截断——正是 1.1.3 修的那个问题。
    """
    from app.session import SessionWatcher

    w = SessionWatcher(lambda: None, stale_after=99.0)
    w.ping()
    w.hold("在线更新正在进行")
    w.goodbye()
    assert w.should_exit() is False, "告别绕过了 hold，更新会被中断"


def test_no_exit_without_any_signal():
    """既没心跳也没告别时不能退出。

    服务刚起来、浏览器还在冷启动的那十几秒属于这种情况。
    """
    from app.session import SessionWatcher

    w = SessionWatcher(lambda: None, stale_after=0.01)
    time.sleep(0.05)
    assert w.should_exit() is False
    assert w.goodbye_remaining() is None


def test_heartbeat_ignores_page_visibility():
    """心跳**不能**因为页面不可见就停发。

    这是本轮 macOS bug 的核心：最小化窗口也会让 `document.visibilityState`
    变成 `'hidden'`，早先的实现据此跳过打卡，30 秒后服务退出。用户只是把
    窗口收进 Dock，回来时页面已经连不上服务。

    比对前先剥掉字符串字面量以外的注释再断言，这样即便日后有人把说明
    写回 `ping()` 里，也不会被当成违规代码误报。
    """
    import re

    src = (ROOT / "apps" / "web" / "src" / "heartbeat.js").read_text(
        encoding="utf-8")

    body = src.split("async function ping()")[1].split("\n}")[0]
    code = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)

    assert "visibilityState" not in code, (
        "ping() 仍在按页面可见性跳过打卡；最小化窗口会导致服务被误判为无人使用")

    assert "if (stopped) return" in code, "ping() 丢了 stopped 判断"


def test_pagehide_distinguishes_bfcache():
    """`pagehide` 必须判断 `persisted`。

    `persisted === true` 是进了往返缓存（bfcache），页面之后还会回来。
    无条件停掉打卡会让「后退」回到的页面连不上已经退出的服务。
    """
    src = (ROOT / "apps" / "web" / "src" / "heartbeat.js").read_text(
        encoding="utf-8")

    assert "pagehide" in src
    assert "persisted" in src, "pagehide 没有判断 persisted，后退回来会失联"
    assert "pageshow" in src, "没有 pageshow 处理，bfcache 恢复后不会重新打卡"
    assert "resume" in src, "没有恢复打卡的逻辑"


def test_goodbye_uses_sendbeacon():
    """告别必须用 sendBeacon（或 keepalive fetch）。

    页面卸载过程中普通 `fetch` 会被浏览器取消，请求根本发不出去——
    那样 goodbye 永远送不到，快速收摊就失效了。
    """
    src = (ROOT / "apps" / "web" / "src" / "heartbeat.js").read_text(
        encoding="utf-8")

    assert "sendBeacon" in src, "告别没有用 sendBeacon，卸载时请求会被取消"
    assert "/api/session/goodbye" in src
    assert "keepalive" in src, "没有 keepalive 退化路径"


def test_goodbye_endpoint_exists():
    """服务端要真有这个端点，且能接受 sendBeacon 的 text/plain 请求。"""
    from starlette.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    r = client.post("/api/session/goodbye",
                    content=b"",
                    headers={"Content-Type": "text/plain;charset=UTF-8"})
    assert r.status_code == 200, f"告别端点不接受 text/plain：{r.status_code}"
    assert "grace" in r.json()


def test_watcher_only_fires_once():
    """退出回调只能触发一次。重复触发会让收摊流程重入。"""
    from app.session import SessionWatcher

    fired = []
    w = SessionWatcher(lambda: fired.append(1), stale_after=0.02, tick=0.01)
    w.start()
    w.ping()
    time.sleep(0.3)
    w.stop()
    assert len(fired) == 1, f"退出回调触发了 {len(fired)} 次"


def test_session_watch_is_opt_in(monkeypatch):
    """心跳判据必须由启动器显式开启。

    它最终会**结束进程**，误判代价大。所以开发直跑 uvicorn、跑测试、
    手工起服务时都必须不受影响——默认关闭，只有启动器设
    `EXQM_SESSION_WATCH` 才装。
    """
    from app import session

    monkeypatch.delenv(session.ENV_SESSION_WATCH, raising=False)
    monkeypatch.delenv(session.ENV_KEEP_ALIVE, raising=False)
    assert session.enabled() is False, "默认就装了心跳判据，开发环境会被自己关掉"

    monkeypatch.setenv(session.ENV_SESSION_WATCH, "1")
    assert session.enabled() is True

    monkeypatch.setenv(session.ENV_KEEP_ALIVE, "1")
    assert session.enabled() is False, "EXQM_KEEP_ALIVE 没能压过 SESSION_WATCH"


def test_launcher_enables_session_watch():
    """启动器必须真的把开关传给服务进程。

    漏了这一步的影响是静默的：所有测试都过，而用户关掉页面后服务照旧
    常驻——正是这一轮要修的问题。
    """
    text = (ROOT / "launcher.py").read_text(encoding="utf-8")
    assert "EXQM_SESSION_WATCH" in text, "启动器没有开启随页面退出"
    assert "setdefault(\"EXQM_SESSION_WATCH\"" in text, (
        "用了硬赋值，用户没法覆盖（排障时想常驻服务就做不到了）")


def test_launcher_uses_a_fresh_url_each_time():
    """打开界面用的 URL 每次都要不同。

    把同一个 URL 交给已在运行的浏览器实例时，浏览器只切标签页、**不发
    任何请求**，页面还是旧 JS。这是「更新了但界面没变」的直接原因：
    服务端日志里连一条 `GET /` 都没有。
    """
    text = (ROOT / "launcher.py").read_text(encoding="utf-8")
    assert "def launch_url()" in text, "没有生成一次性 URL 的函数"
    assert "launch_url()" in text.split("def open_in_browser")[1], (
        "open_in_browser 没用一次性 URL")


def test_frontend_self_heals_on_build_mismatch():
    """前端要比对构建指纹并自动重新加载。

    启动器的一次性 URL 能绕开大部分缓存，但浏览器缓存异常、或 dist 里
    有两份产物时仍会拿到旧页面。这层兜底让页面自己发现并纠正。
    """
    guard = (ROOT / "apps" / "web" / "src" / "build-guard.js").read_text(
        encoding="utf-8")
    assert "/api/version" in guard
    assert "front_build" in guard
    assert "sessionStorage" in guard, "没有记录已重载过，会无限刷新"
    assert "import.meta.env.DEV" in guard

    main_js = (ROOT / "apps" / "web" / "src" / "main.js").read_text(encoding="utf-8")
    assert "checkBuild" in main_js, "构建比对没有被调用"


def test_hold_prevents_exit():
    """被 hold 住时超时也不退。

    真实场景是**在线更新**：替换几十到几百个文件，中途把进程关掉会让程序
    目录停在「一半新一半旧」——比更新失败严重得多，而用户只是顺手关了
    一个标签页，完全没有预期。
    """
    from app.session import SessionWatcher

    w = SessionWatcher(lambda: None, stale_after=0.02)
    w.ping()
    time.sleep(0.08)
    assert w.should_exit() is True, "没有 hold 时应该判超时"

    w.hold("在线更新正在进行")
    assert w.should_exit() is False, "hold 之后仍然判定退出，更新会被拦腰截断"

    w.release("在线更新正在进行")
    assert w.should_exit() is True, "release 之后应该恢复超时判定"


def test_hold_is_idempotent_and_release_is_tolerant():
    """重复 hold 不能靠计数，没有对应 hold 的 release 不能出错。

    用计数器实现的话，同一个理由 hold 两次、release 一次就会永久挂住服务
    （服务再也不退，用户下次更新撞端口）；而 release 一次没有 hold 的
    理由会变成负数、判据失效。集合天然免疫这两种。
    """
    from app.session import SessionWatcher

    w = SessionWatcher(lambda: None, stale_after=0.02)

    w.release("不存在的理由")

    w.hold("A")
    w.hold("A")
    assert w.held is True
    w.release("A")
    assert w.held is False, "重复 hold 只 release 一次就解除了，说明用了计数器"

    w.hold("A"); w.hold("B")
    w.release("A")
    assert w.held is True, "另一个理由还 hold 着，不该解除"
    w.release("B")
    assert w.held is False


def test_update_holds_session_exit():
    """`updater.apply()` 必须整段 hold 住自动退出。

    这条是「功能互相打架」的典型：新加的「随页面退出」会让用户关掉标签页
    就把正在跑的更新拦腰截断。两者单独都测得过，合在一起才出问题。
    """
    src = (ROOT / "apps" / "api" / "app" / "services" / "updater.py").read_text(
        encoding="utf-8")
    body = src.split("def apply()")[1].split("class _hold_session_exit")[0]
    assert "_hold_session_exit" in body, "apply() 没有 hold 住会话退出"
    assert "_set(running=False)" in body, "apply() 没有在 finally 里解除进度锁"


def test_vite_emits_build_stamp():
    """构建指纹必须真的产出 `dist/build.json`，否则前端无从比对。"""
    cfg = (ROOT / "apps" / "web" / "vite.config.js").read_text(encoding="utf-8")
    assert "build.json" in cfg, "vite 没有产出 build.json"
    assert "__EXQM_BUILD__" in cfg, "没有把指纹定义给前端"


def test_launcher_never_kills_browsers_by_name():
    """绝不按进程名批量结束浏览器。

    早先的实现枚举所有 `msedge.exe` / `chrome.exe` 逐个终止，真机上把用户
    正开着的窗口一起关了（日志写着「已结束 3 个残留的浏览器进程」，而那
    3 个正是用户自己的窗口）。清理的正确边界是「我们自己持有的 Popen
    句柄」，按名字杀无法区分这两者，所以这条路整体放弃。

    这条测试守着「别又把那段代码加回来」——它当时看起来是有用的清理。
    """
    text = (ROOT / "launcher.py").read_text(encoding="utf-8")
    assert "TerminateProcess" not in text, "又在按进程名批量结束浏览器了"
    assert "pkill" not in text, "又在用 pkill 批量结束浏览器了"
    assert "EnumProcesses" not in text, "又在枚举全部进程了"


def test_launcher_starts_service_through_main():
    """必须用 `-m app.main` 起服务，不能用 uvicorn 的命令行入口。

    uvicorn 的 CLI 入口会自己建 `Server` 又立刻丢掉引用，于是服务进程里
    `_SERVER` 永远是 None，「页面关了就退出」完全不生效——而且**不报任何
    错**，服务照常工作、只是永不退出。这个失效模式真实发生过：功能看起来
    装好了，日志里只有一句「未由启动器托管」。
    """
    text = (ROOT / "launcher.py").read_text(encoding="utf-8")
    assert '"-m", "app.main"' in text, "服务没走 app.main:main()"
    assert '"uvicorn", "app.main:app"' not in text, (
        "又用 uvicorn CLI 起服务了，随页面退出会失效")


def test_launcher_has_single_instance_lock():
    """启动器必须有单实例锁。

    没有它时，双击 N 次就是 N 个 launcher 同时跑，每个都要走完浏览器打开的
    三级兜底（最长约 28 秒），而**三级都会把浏览器窗口提到最前**。macOS 真机
    上的表现因此是「最小化窗口后自己弹回来」和「双击几次就有几次弹出来」，
    用户看到的现象与代码里的意图毫无相似之处。

    锁按平台选：Windows `msvcrt.locking`，其余 `fcntl.flock`。两者都是进程
    退出自动释放，所以崩溃、断电、强杀都不会留下死锁——比 PID 文件可靠
    （PID 会被复用）。
    """
    text = (ROOT / "launcher.py").read_text(encoding="utf-8")
    assert "def acquire_single_instance" in text, "没有单实例锁"
    assert 'open(LOCK, "a+b")' in text, "锁文件没以可创建的方式打开"
    assert "fcntl.flock" in text, "POSIX 分支没有加锁"
    assert "msvcrt.locking" in text, "Windows 分支没有加锁"
    body = text.split("def main()")[1]
    assert "acquire_single_instance()" in body, (
        "main() 没有先拿锁，锁写了但不生效")


def test_launcher_skips_browser_when_page_active():
    """已经有页面在用界面时，**不该再去激活浏览器**。

    这是 macOS 上「最小化后被拉出来」的第二个成因：每个 launcher 都会主动
    开一次浏览器，而开浏览器必然把窗口提到最前——用户什么都没要求，焦点
    却被抢走。

    判据查 `/api/session/status`，与服务端的会话判定同一份结论。这里**不能
    改成 ping**：那等于替用户假装在用，服务将永不退出，正是 `/api/health`
    当初不能当心跳的同一个理由。
    """
    text = (ROOT / "launcher.py").read_text(encoding="utf-8")
    assert "def page_active" in text, "没有查明「有没有页面在用」的函数"
    assert "/api/session/status" in text, "没查会话状态端点"
    body = text.split("def main()")[1]
    assert "page_active()" in body, "main() 没按页面活跃状态分流"
    assert "不再重复激活" in body, "没有可辨识的「跳过激活」分支"
    assert "started" in body.split("page_active()")[1][:400], (
        "重启过服务时必须仍然开浏览器，否则页面上的 JS 还是旧的")


def test_session_status_endpoint_is_read_only():
    """`/api/session/status` 必须是只读的 GET，且不得顺手 ping。

    它一旦 ping，就等于替用户续命，服务永远不会因为「没人用」而退出。
    那种 bug 极难发现：功能看起来正常，只是每次都要手动关进程。
    """
    src = (ROOT / "apps" / "api" / "app" / "routers" / "liveness.py").read_text(
        encoding="utf-8")
    assert '@router.get("/status")' in src, "会话状态端点不是只读的 GET"
    body = src.split('@router.get("/status")')[1].split("@router.post")[0]
    assert "w.ping()" not in body, "状态查询顺手打了卡，服务将永不退出"
    assert "should_exit()" in body, "没有复用会话判定的结论"
