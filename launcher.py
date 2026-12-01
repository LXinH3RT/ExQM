"""启动 ExQM：后台起服务，然后在浏览器里打开 GUI。

Windows 上由 `start.bat`（或桌面快捷方式）以 `pythonw.exe` 运行——没有控制台
窗口；macOS 上由 `start.command` 以 `nohup` 方式运行。两个平台共用这一份代码，
平台差异集中在 `IS_WIN` 分支里。

## 这个脚本严禁启动控制台程序（Windows）

从 `pythonw.exe`（无控制台）里启动控制台程序，Windows 会给它新开一个
控制台窗口，屏幕上一闪。放进轮询里就会连闪几十次。本项目真实踩过：
`start.bat` 每轮调 `powershell.exe`、本文件用 `tasklist` 查进程，合起来
弹了几十次窗。

现在 Windows 上只允许两个子进程：`python.exe -m uvicorn`（带
CREATE_NO_WINDOW）与浏览器可执行文件（GUI 程序，本无控制台）。
查进程走 kernel32 API，不调 `tasklist`。

## 三种打开方式，按「对用户配置的破坏程度」排序

1. **浏览器默认配置**（最好）：能复用书签、扩展、登录态。
   浏览器已在运行时，URL 交给现有实例、新开标签页。

2. **交给系统 shell**：Windows 用 `os.startfile`（进程内调用，无窗口），
   macOS 用 `/usr/bin/open`（走 LaunchServices，等价于 Finder 里双击网址）。

3. **独立配置目录 `--user-data-dir`**（最后手段，仅 Chromium 系）：只在
   1、2 都失败时用。

为什么需要第 3 种：Windows 的强制完整性控制（MIC）不允许**低完整性**
进程向高完整性进程发启动请求。当本脚本从被降权的宿主启动时
（Electron 类应用的子进程、打包器沙箱等），启动 `msedge.exe` 会被拒——
Chromium 报退出码 **21**，日志是
`Lock file can not be created! Error code: 5`
（连默认 profile 里的 `SingletonLock` 都建不出来）。

这种情况下，给一个**本进程可写**的 `--user-data-dir` 是唯一能启动
浏览器的办法。代价是这个窗口用全新空白配置，没有用户的登录态与扩展。
这是真实的取舍，所以只在必要时用，并在日志里写明，不假装它是正常路径。

macOS 上不存在这个降权问题（普通用户直接双击 .command 就是正常完整性），
所以方式一通常一次成功，走不到第 3 种。

## 判定成功的方式

**不看返回值，也不看进程数**，看服务端日志里有没有出现**静态资源请求**
（`/assets/`）。只看首页（`GET / HTTP`）不够：降权环境里出现过「首页
请求到了 200、JS/CSS 一个都不请求」的残缺状态，窗口标题是「无标题」、
页面空白——只看首页会把坏的当成好的。

而 ShellExecute 类方式失败时既不抛异常也不返回错误码，返回值完全不可信。

另外，打开前必须**等健康检查通过**——服务没起来时浏览器拿到的是
连接失败，界面就是「无标题」，这一现象本项目也真实出现过。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "data" / "service.log"

IS_WIN = os.name == "nt"


def _find_python() -> Path:
    """找运行服务用的解释器。

    三种部署形态，按优先级：

    1. **免安装包**：包内自带 `python/`（python-build-standalone），
       第三方依赖装在这个解释器自己的 `site-packages` 里。
    2. **源码 + 虚拟环境**：`.venv/Scripts/python.exe`（Windows）
       或 `.venv/bin/python`（macOS）。
    3. 都找不到就退回当前解释器——用户可能就是用系统 Python 直接跑的。

    顺序不能颠倒：开发者机器上可能同时存在 `.venv` 和一个残留的
    `python/` 目录，那种情况下该用包里的。
    """
    if IS_WIN:
        for rel in ("python/python.exe",):
            p = ROOT / rel
            if p.is_file():
                return p
    else:
        for rel in ("python/bin/python3", "python/bin/python3.12"):
            p = ROOT / rel
            if p.is_file():
                return p
    venv = (ROOT / ".venv" / "Scripts" / "python.exe") if IS_WIN \
        else (ROOT / ".venv" / "bin" / "python")
    if venv.is_file():
        return venv
    return Path(sys.executable)


PY = _find_python()

PORT = int(os.environ.get("TIKU_PORT", "8100"))
BASE = f"http://127.0.0.1:{PORT}"
HEALTH = f"{BASE}/api/health"
URL = f"{BASE}/"

_WIN_BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files\Mozilla Firefox\firefox.exe",
)

# macOS 上浏览器就是一个 .app 包，可执行文件在 Contents/MacOS 里。
# 不用 `open -a` 之类的命令：那要经过 LaunchServices，拿不到进程句柄，
# 也就无法判断它到底起没起来。
_MAC_BROWSERS = (
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Firefox.app/Contents/MacOS/firefox",
    "/Applications/Safari.app/Contents/MacOS/Safari",
    str(Path.home() / "Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
    str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
)

BROWSER_CANDIDATES = _WIN_BROWSERS if IS_WIN else _MAC_BROWSERS


def log(msg: str) -> None:
    """写日志。失败不能影响主流程。"""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(msg.rstrip() + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- 服务

def _port_open(port: int, timeout: float = 0.2) -> bool:
    """端口上有没有人在听。

    为什么要先做这一层：本机连一个**没有监听**的回环端口时，系统**不回 RST**
    而是把 SYN 丢掉，于是每次探测都要耗完整个超时。实测 `connect_ex` 对
    未监听端口返回 10035（WSAEWOULDBLOCK）并卡满 1.0 秒。

    启动时这个探测要连做很多次，1 秒的超时会白等一两秒。TCP 握手一旦有
    服务在听就是毫秒级，所以这里用 0.2 秒足够；真正要等应用响应的是
    下面那次 HTTP 请求。
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def alive() -> bool:
    """服务能不能用。

    先花 0.2 秒确认端口在听，再发健康检查。端口没人听时能省下 0.8 秒；
    端口在听时多花的这次握手可以忽略。
    """
    if not _port_open(PORT):
        return False
    try:
        with urllib.request.urlopen(HEALTH, timeout=2) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def start_service() -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    f = open(LOG, "a", encoding="utf-8")
    f.write("\n===== start =====\n")
    f.flush()
    kwargs = {}
    if IS_WIN:
        # Windows 才有这个标志。不加它会从 pythonw 里弹出一个控制台窗口。
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        # 脱离启动它的终端进程组：关掉终端窗口不该连带杀掉服务。
        kwargs["start_new_session"] = True
    subprocess.Popen(
        [str(PY), "-m", "uvicorn", "app.main:app", "--app-dir", "apps/api",
         "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        stdout=f,
        stderr=subprocess.STDOUT,
        env=_service_env(),
        **kwargs,
    )
    # f 故意不关闭：交给子进程持有


def _service_env() -> dict:
    """给服务进程的环境变量。

    免安装包里几样东西的位置和源码版不同，必须显式指过去：

    - `TIKU_DATA_DIR`：让 data/ 落在包内，实现「整个文件夹拷走、题库跟着走」。
      不设的话 `config.ROOT` 算出来的位置恰好也是包根，两者一致；但用户可能
      想把它指到别处（放网盘同步盘），所以照设不误。
    - `TIKU_ASSETS_DIR`：包内的 KaTeX 资源（`assets/katex/`）。源码版没有
      这个目录，`config` 会自动回落到 node_modules。
    - `PLAYWRIGHT_BROWSERS_PATH`：只有内置了浏览器内核时才设。PDF 导出会
      优先用它，找不到就退到系统 Edge/Chrome。

    一律用 `setdefault`：用户在系统里显式设过就以用户为准。这是「排障时
    可以覆盖」和「默认开箱即用」之间的平衡。
    """
    env = dict(os.environ)
    env.setdefault("TIKU_DATA_DIR", str(ROOT / "data"))
    assets = ROOT / "assets"
    if assets.is_dir():
        env.setdefault("TIKU_ASSETS_DIR", str(assets))
    browsers = ROOT / "browsers"
    if browsers.is_dir():
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    # 免安装包不该在包目录里留 __pycache__/：包可能被放在只读位置、
    # 或放在网盘同步目录里，那会同步出一堆缓存文件。
    if _is_packaged():
        env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    return env


def _is_packaged() -> bool:
    """是不是免安装包（打包脚本会写 VERSION 文件）。"""
    return (ROOT / "VERSION").is_file()


# ---------------------------------------------------------------- 浏览器

def find_browser() -> Path | None:
    """找浏览器。

    macOS 直接看 .app 包里的可执行文件；Windows 先查注册表 App Paths
    （用户可能把浏览器装在非默认位置），再退到常见安装路径。
    """
    if IS_WIN:
        try:
            import winreg
            for exe in ("msedge.exe", "chrome.exe", "firefox.exe"):
                for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                        try:
                            with winreg.OpenKey(
                                root,
                                rf"SOFTWARE\Microsoft\Windows\CurrentVersion"
                                rf"\App Paths\{exe}",
                                0, winreg.KEY_READ | view,
                            ) as k:
                                path, _ = winreg.QueryValueEx(k, "")
                                if path:
                                    p = Path(str(path).strip('"'))
                                    if p.is_file():
                                        return p
                        except OSError:
                            continue
        except ImportError:
            pass

    for cand in BROWSER_CANDIDATES:
        p = Path(cand)
        if p.is_file():
            return p
    return None


def _log_offset() -> int:
    try:
        return LOG.stat().st_size
    except OSError:
        return 0


def _page_requested_since(offset: int) -> bool:
    """offset 之后服务端有没有收到页面请求（排除自己的 /api/health）。"""
    try:
        with open(LOG, "r", encoding="utf-8", errors="replace") as f:
            f.seek(offset)
            chunk = f.read()
    except OSError:
        return False
    return "GET / HTTP" in chunk


def _resources_loaded_since(offset: int) -> bool:
    """页面是不是真的跑起来了。

    判据是「浏览器发出了只有渲染页面才会发出的请求」。有两类，任一即可：

    - `/assets/`：JS/CSS 本体。首次打开必然出现。
    - 前端首屏的 XHR：`/api/stats`、`/api/papers` 等。它们由 Dashboard
      组件在挂载时发出，**只有 JS 执行了才会有**。

    为什么必须把第二类算进来（macOS 实测踩到）：浏览器已开着本站时再双击，
    macOS 上的 Edge 新进程把 URL 交给已有实例后**立刻以退出码 0 退出**，
    而那个实例走的是浏览器缓存——JS/CSS 命中缓存、服务端只收到
    `304` 之外的普通 XHR，**不会再有新的 `/assets/` 请求**。
    只看 `/assets/` 会把这种「页面其实好好显示了」的情况误判成失败，
    然后多余地走后面两级兜底，最终开出一个没有用户配置的空白窗口，
    还把一次双击拖成十几秒。这些现象都真实发生过。

    注意不能选一个会轮询的接口当信号，否则「服务能响应」和「页面渲染了」
    就分不开了。`/api/stats` 只在 Dashboard 挂载时请求一次，是安全的。
    """
    try:
        with open(LOG, "r", encoding="utf-8", errors="replace") as f:
            f.seek(offset)
            chunk = f.read()
    except OSError:
        return False
    if "/assets/" in chunk:
        return True
    # 前端首屏 XHR：出现说明 JS 已执行、组件已挂载。
    return "GET /api/stats" in chunk or "GET /api/papers" in chunk


def _wait_page(offset: int, seconds: float = 8.0) -> bool:
    """等页面**真的显示出来**（有资源请求，不只是首页）。

    浏览器首次启动（尤其带新 profile）要先建配置、跑首次检查，十几秒都可能；
    等太短会把成功的当成失败——实测遇到过：页面明明正常显示，日志却写
    「没能打开」。
    """
    deadline = time.time() + seconds
    while time.time() < deadline:
        if _resources_loaded_since(offset):
            return True
        time.sleep(0.3)
    return False


def _spawn(argv: list[str]) -> subprocess.Popen | None:
    try:
        return subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except OSError as e:
        log(f"启动 {Path(argv[0]).name} 失败: {e}")
        return None


def _terminate(p: subprocess.Popen) -> None:
    """结束一个由我们启动、但没用上的进程。"""
    try:
        p.terminate()
        p.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        try:
            p.kill()
        except OSError:
            pass


def _kill_browser() -> None:
    """结束我们刚启动却没用上的浏览器进程。

    前一两种方式失败时，可能已经拉起了一个「只请求首页、不加载资源」的
    残缺窗口。它还会占住 profile 锁。不清掉的话，后面那种方式会连
    profile 都拿不到，或者用户看到两个窗口（一个空白一个正常）。

    Windows 用 kernel32 的 API 直接结束，不调 taskkill（那是控制台程序，
    会闪窗）。macOS 用 `pkill -f`，同样不开窗口——默认配置的锁问题在
    macOS 上不存在（见 open_in_browser 的说明），所以那里极少会走到。
    """
    if not IS_WIN:
        names = ("Microsoft Edge", "Google Chrome", "firefox", "Safari")
        for n in names:
            try:
                subprocess.run(["/usr/bin/pkill", "-f",
                                f"/Applications/{n}.app/Contents/MacOS/{n}"],
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        return

    try:
        import ctypes
        from ctypes import wintypes

        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        arr = (wintypes.DWORD * 4096)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr),
                                   ctypes.byref(needed)):
            return
        count = needed.value // ctypes.sizeof(wintypes.DWORD)
        targets = []
        for i in range(count):
            pid = int(arr[i])
            if pid == 0:
                continue
            h = kernel32.OpenProcess(0x1000, False, pid)
            if not h:
                continue
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(h, 0, buf,
                                                       ctypes.byref(size)):
                    name = buf.value.rsplit("\\", 1)[-1].lower()
                    if name in ("msedge.exe", "chrome.exe"):
                        targets.append(pid)
            finally:
                kernel32.CloseHandle(h)
        for pid in targets:
            h = kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
            if h:
                kernel32.TerminateProcess(h, 1)
                kernel32.CloseHandle(h)
        if targets:
            log(f"已结束 {len(targets)} 个残留的浏览器进程")
    except Exception as e:
        log(f"清理浏览器进程失败: {e}")


def _wait_exit(p: subprocess.Popen, seconds: float = 3.0) -> int | None:
    """等进程退出。返回退出码；None 表示仍在运行（即启动成功）。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        rc = p.poll()
        if rc is not None:
            return rc
        time.sleep(0.25)
    return None


def _open_with_shell(url: str) -> None:
    """把 URL 交给系统默认处理程序，不产生任何窗口。

    Windows 用 `os.startfile`（等价于在地址栏粘地址），进程内调用。
    macOS 没有 `startfile`，但 `/usr/bin/open` 是系统自带的、不会开终端窗口
    ——它走 LaunchServices，和 Finder 里双击一个网址是同一件事。
    """
    if IS_WIN:
        os.startfile(url)  # noqa: S606
        return
    subprocess.run(["/usr/bin/open", url], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=15)


def _is_chromium(browser: Path) -> bool:
    """这个浏览器认不认 `--user-data-dir` 那套参数。

    Edge / Chrome / Brave 等 Chromium 系认；Safari、Firefox 不认，
    给它们加这些参数会导致启动失败。方式三只用在前者身上。
    """
    n = browser.name.lower()
    return any(k in n for k in ("edge", "chrome", "chromium", "brave", "vivaldi"))


def _wait_browser(p: subprocess.Popen, offset: int,
                  seconds: float = 8.0) -> tuple[bool, int | None]:
    """等浏览器把页面跑起来，**同时**盯着它的进程有没有退出。

    这两件事必须一起等。早先的写法是先 `_wait_exit(3.0)` 等进程稳定、
    再 `_wait_page(8.0)` 等资源，成功时也要先空转满 3 秒——而「进程没退出」
    恰恰是成功的样子，那 3 秒纯粹是白等。

    返回 (ok, rc)：
      (True, _)     页面已跑起来（见 `_resources_loaded_since` 的判据）；
      (False, None) 进程还活着但没观察到页面活动（降权环境的残缺窗口）；
      (False, n)    进程已退出且没观察到页面活动，退出码 n。
    """
    deadline = time.time() + seconds
    exit_at: float | None = None
    rc: int | None = None
    while time.time() < deadline:
        if _resources_loaded_since(offset):
            return True, rc
        if rc is None:
            rc = p.poll()
            if rc is not None:
                exit_at = time.time()
        elif time.time() - exit_at > 1.5:
            # 进程已退出、又给足了 1.5 秒仍无页面活动，可以下结论了。
            # 提前返回比死等满整个窗口快得多。
            break
        time.sleep(0.1)
    if _resources_loaded_since(offset):
        return True, rc
    return False, rc


def open_in_browser() -> bool:
    """在浏览器里打开 GUI，返回是否**确认**成功。"""
    br = find_browser()
    if br is None:
        log("!! 没找到浏览器，请手动访问 " + URL)
        return False

    # ---- 方式一：浏览器默认配置（能复用书签/扩展/登录态）
    offset = _log_offset()
    p = _spawn([str(br), URL])
    default_profile_rejected = False
    if p is not None:
        ok, rc = _wait_browser(p, offset)
        if ok:
            log(f"浏览器已打开 {URL}")
            return True
        if rc is None:
            # 进程还活着，但页面资源一个都没请求：降权环境下典型的
            # 「有窗口、无内容」。结束它再走后面的方式。
            log("浏览器已启动但页面没加载（可能受运行权限限制）")
            _terminate(p)
            _kill_browser()
            time.sleep(1.5)
        elif rc == 0:
            # 退出码 0 有两种含义，都**不是**失败：
            #   1. 新进程把 URL 交给**已在运行**的浏览器实例后自己退出
            #      （macOS 上 0.13 秒就退，Windows 上也会）；
            #   2. 首次启动时 Chromium 把工作交给实际的主进程后正常退出。
            # 页面到底有没有显示，不能靠退出码判断，只能看有没有页面活动。
            # 上面 `_wait_browser` 已经给足时间观察过，走到这里说明确实没看到。
            log("浏览器已接管请求，但没观察到页面加载")
        elif rc == 21:
            default_profile_rejected = True
            log("浏览器拒绝默认配置（退出码 21：无法创建 SingletonLock，"
                "通常是进程完整性级别受限）")
        else:
            log(f"浏览器启动异常退出，returncode={rc}")

    # ---- 方式二：系统 shell 打开（交给默认浏览器，不指定可执行文件）
    #
    # 等多久看方式一的结论：如果浏览器已经明确拒绝默认配置（退出码 21），
    # 系统 shell 走的是同一个浏览器、同一套限制，等满 8 秒纯属白等。
    offset = _log_offset()
    wait = 2.0 if default_profile_rejected else 8.0
    try:
        _open_with_shell(URL)
        if _wait_page(offset, seconds=wait):
            log(f"已通过系统默认方式打开 {URL}")
            return True
        log("系统打开请求已发出，但页面没加载")
    except Exception as e:
        log(f"交给系统打开失败: {e}")

    # ---- 方式三：本进程可写的独立配置目录（最后手段）
    #
    # 只对 Chromium 系有效：`--user-data-dir` 与 `--disable-features` 都是
    # Chromium 的参数。Safari / Firefox 没有等价物，给它们塞这些参数只会
    # 让程序启动不了。
    if not _is_chromium(br):
        log(f"!! {br.name} 不支持独立配置启动，请手动访问 {URL}")
        return False

    profile = ROOT / "data" / "tmp" / "browser-profile"
    try:
        profile.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log(f"独立配置目录创建失败: {e}")
        return False

    # 这组参数是实测出来的，改之前先读下面的说明。
    #
    # `--disable-features=RendererAppContainer`：**关键**。
    #   进程被降权（Low 完整性）时，Edge 的渲染进程容器初始化会失败。
    #   表现极具迷惑性：浏览器起来了、退出码正常、服务端也收到了
    #   `GET / HTTP 200`，但之后**一个资源请求都不发**（JS/CSS 全不请求），
    #   窗口标题是「无标题」、页面空白，刷新也一样。加上这个参数后
    #   同样的 URL 立刻正常：资源请求齐全、标题正确。
    #
    # `--no-first-run`：跳过首次运行流程。
    #
    # 三个**不要加**的（都是实测踩过的）：
    #   - `--no-sandbox`：有效，但 Edge 会在页面顶部弹一条
    #     「你使用的是不受支持的命令行标志」的黄色警告栏，很难看；
    #   - `--disable-gpu-sandbox`：Edge 根本不认，同样弹警告且无效果；
    #   - `--no-default-browser-check`：会导致只请求首页、不再加载资源，
    #     症状与上面那条一模一样，极易误判。
    #
    # 代价：这个窗口用独立的空白配置，没有用户的登录态与扩展。
    # 所以它是兜底，不是首选。
    offset = _log_offset()
    p = _spawn([str(br),
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--disable-features=RendererAppContainer",
                URL])
    if p is not None:
        ok, rc = _wait_browser(p, offset, seconds=20.0)
        if ok:
            log(f"已用独立配置打开 {URL}（该窗口不含你原有的浏览器配置）")
            return True
        if rc is None:
            # 进程活着就说明窗口开出来了。**不能因为没观察到资源请求就判失败**
            # ——首次带新 profile 启动会慢，实测出现过「页面已经正常显示、
            # 日志却写没能打开」的误报。
            log(f"已启动独立配置的浏览器窗口，但没观察到页面加载；"
                f"若窗口空白请手动刷新 {URL}")
            return True
        log(f"独立配置启动也未成功，returncode={rc}")

    return False


# ---------------------------------------------------------------- 主流程

def main() -> int:
    if not alive():
        start_service()

    # 必须等服务就绪再开浏览器：服务没起来时浏览器拿到的是连接失败，
    # 界面显示「无标题」，看起来像页面坏了。
    deadline = time.time() + 15
    while time.time() < deadline:
        if alive():
            break
        time.sleep(0.25)

    ok = open_in_browser()
    if not ok:
        log(f"!! 没能自动打开浏览器，请手动访问 {URL}")
    _notice_updated()
    return 0 if ok else 1


def _notice_updated() -> None:
    """上一次更新替换了文件、但用户还没重启过时，在日志里说清楚。

    这是最重要的排障线索：更新完不重启，页面上显示的仍是旧版本号，
    用户会以为更新没成功，再点一次「更新」，于是又下一遍同样的文件。
    """
    if not _is_packaged():
        return
    try:
        import json
        state = json.loads((ROOT / "data" / "update-state.json")
                           .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    log(f"提示：上次更新到 {state.get('target_version')}（{state.get('at')}），"
        f"本次启动已加载新版本。")


if __name__ == "__main__":
    sys.exit(main())

