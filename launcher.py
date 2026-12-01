"""启动 ExQM：后台拉起服务，然后在浏览器里打开 GUI。

由 `start.bat`（或桌面快捷方式）以 `pythonw.exe` 运行——没有控制台窗口。

## 绝对不能启动控制台程序

从 `pythonw.exe`（无控制台）里启动控制台程序，Windows 会**给它新开一个
控制台窗口**，屏幕上就是一闪而过的黑框。轮询里反复调用就会连续闪几十次。
本项目真实踩过：`start.bat` 每轮调 `powershell.exe` 探测端口，
`launcher.py` 用 `tasklist` 查浏览器进程——合起来弹了几十次窗。

现在只允许两个子进程：`python.exe -m uvicorn`（带 CREATE_NO_WINDOW）
与浏览器可执行文件（GUI 程序，本无控制台）。
查进程走 kernel32 API，不调 `tasklist`；打开链接用 `os.startfile`
与 `explorer.exe`，不用 `cmd /c start` 和 `rundll32`。

## 绝不碰浏览器配置

**不要**给浏览器传 `--user-data-dir`。传了等于另起一份全新空白配置：
没有书签、没有扩展、没有登录 Cookie。窗口是出来了，但那不是用户的
浏览器，页面还可能加载不出来——本项目的真实故障就是这样：
新窗口显示「无标题」，刷新也不加载。

## 怎么判断成功

不看返回值，看**服务端有没有收到页面请求**。浏览器必须请求 `/` 与
`/assets/*` 才能显示界面；而 ShellExecute 类方式失败时既不抛异常也不
返回错误码，返回值完全不可信。

也不按「浏览器进程数变化」判断：浏览器已开着时，新标签页不新增主进程。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = ROOT / ".venv" / "Scripts" / "python.exe"
LOG = ROOT / "data" / "service.log"

PORT = int(os.environ.get("TIKU_PORT", "8100"))
BASE = f"http://127.0.0.1:{PORT}"
HEALTH = f"{BASE}/api/health"
URL = f"{BASE}/"

# 常见安装位置。Edge 是 Windows 10/11 自带的，实际几乎一定命中。
BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files\Mozilla Firefox\firefox.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Opera\opera.exe"),
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
)


def log(msg: str) -> None:
    """写日志。失败不能影响主流程（只读介质、被占用等）。"""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(msg.rstrip() + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- 服务

def alive() -> bool:
    try:
        with urllib.request.urlopen(HEALTH, timeout=1) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def start_service() -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    f = open(LOG, "a", encoding="utf-8")
    f.write("\n===== start =====\n")
    f.flush()
    subprocess.Popen(
        [str(PY), "-m", "uvicorn", "app.main:app", "--app-dir", "apps/api",
         "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        stdout=f,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    # f 故意不关闭：交给子进程持有，否则后续写日志会报已关闭


# ---------------------------------------------------------------- 浏览器

def _from_registry() -> Path | None:
    """从 App Paths 找浏览器——比写死路径更跟得上安装位置变化。"""
    try:
        import winreg
    except ImportError:
        return None
    for exe in ("msedge.exe", "chrome.exe", "firefox.exe", "brave.exe"):
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(
                        root,
                        rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}",
                        0, winreg.KEY_READ | view,
                    ) as k:
                        path, _ = winreg.QueryValueEx(k, "")
                        if path:
                            p = Path(str(path).strip('"'))
                            if p.is_file():
                                return p
                except OSError:
                    continue
    return None


def find_browser() -> Path | None:
    p = _from_registry()
    if p is not None:
        return p
    for cand in BROWSER_CANDIDATES:
        p = Path(cand)
        if p.is_file():
            return p
    return None


def _browser_pids() -> set[int]:
    """当前浏览器进程 PID 集合。

    **不用 `tasklist`。** 它是控制台程序，从一个没有控制台的进程
    （pythonw.exe）里启动它，每次都会闪出一个黑窗口。这个函数曾在
    轮询里被反复调用，屏幕上就会连续闪几十次 cmd——本项目真实踩过。
    改用 kernel32 的 EnumProcesses，纯 API 调用，不起子进程、不闪窗。
    """
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return set()

    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    arr = (wintypes.DWORD * 4096)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr),
                               ctypes.byref(needed)):
        return set()

    count = needed.value // ctypes.sizeof(wintypes.DWORD)
    wanted = {"msedge.exe", "chrome.exe", "firefox.exe", "brave.exe",
              "opera.exe"}
    pids: set[int] = set()

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    for i in range(count):
        pid = int(arr[i])
        if pid == 0:
            continue
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf,
                                                   ctypes.byref(size)):
                name = buf.value.rsplit("\\", 1)[-1].lower()
                if name in wanted:
                    pids.add(pid)
        finally:
            kernel32.CloseHandle(h)
    return pids


def _try_browser(br: Path) -> str:
    """用浏览器默认配置打开 URL。

    返回：
      "ok"      进程起来了，或 URL 已交给现有实例（rc=0）
      "dirty"   退出码 21：用户数据目录不可写
      "fail"    其它失败
    """
    try:
        p = subprocess.Popen(
            [str(br), URL],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except OSError as e:
        log(f"启动 {br.name} 失败: {e}")
        return "fail"

    for _ in range(12):            # 最多观察 3 秒
        time.sleep(0.25)
        rc = p.poll()
        if rc is None:
            log(f"浏览器已拉起（{br.name} −> {URL}）")
            return "ok"
        if rc == 0:
            log(f"{br.name} 已把 URL 交给现有实例（新标签页）")
            return "ok"
        if rc == 21:
            log(f"{br.name} 退出码 21（用户数据目录不可写）")
            return "dirty"
    else:
        log(f"浏览器已拉起（{br.name} −> {URL}）")
        return "ok"

    log(f"{br.name} 启动异常退出，returncode={p.returncode}")
    return "fail"


def _log_size() -> int:
    try:
        return LOG.stat().st_size
    except OSError:
        return 0


def _page_loaded_since(offset: int) -> bool:
    """自 offset 之后，服务端有没有收到过**页面请求**。

    这是判断「浏览器到底打开了没有」最可靠的依据：浏览器必须向本服务
    请求 `/` 与 `/assets/*` 才能显示出界面。比数进程可靠得多——
    浏览器已经开着时，新开标签页不会产生新的主进程，按进程数判断会
    得出「没打开」的错误结论（本脚本上一版就吃了这个亏）。
    """
    try:
        with open(LOG, "r", encoding="utf-8", errors="replace") as f:
            f.seek(offset)
            chunk = f.read()
    except OSError:
        return False
    # 只认页面请求，不认我们自己发的 /api/health
    return "GET / HTTP" in chunk


def _wait_page(offset: int, seconds: float = 6.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if _page_loaded_since(offset):
            return True
        time.sleep(0.25)
    return False


def open_browser() -> bool:
    """在你的浏览器里开一个 ExQM 标签页，返回是否**确认**成功。

    两条硬规矩：

    1. **绝不传 `--user-data-dir`**。传了等于另起一份空白配置——没有书签、
       没有扩展、没有登录 Cookie，窗口是出来了，但那是「另一个浏览器」，
       用户会以为软件坏了（本项目真实故障就是这样：新窗口显示「无标题」，
       页面也加载不出来）。

    2. **成功必须可验证**，而且判据要选对。这里以「服务端收到了页面请求」
       为准，不以进程数为准：浏览器已经在跑时，新标签页不会新增主进程。

    打开方式按「尽量贴近用户手动操作」的顺序尝试：
      a) 已经有浏览器在跑 → 交给系统 shell 打开 URL，走的是用户现有实例
         （与在地址栏粘一个地址完全一样，不会碰配置目录）；
      b) 没有浏览器在跑 → 直接启动浏览器 exe（默认配置）。
    每条之后都看服务端有没有收到页面请求。
    """
    br = find_browser()
    if br is None:
        log("!! 没找到任何浏览器，请手动访问 " + URL)
        return False

    running = bool(_browser_pids())

    if running:
        # 浏览器已开着：让 shell 把 URL 交给它。这条路径不启动新进程，
        # 因此不会碰到「用户数据目录不可写（码 21）」那类问题。
        if _open_via_shell():
            return True

    # 浏览器没在跑，或交给 shell 没成：直接启动浏览器（用默认配置）。
    offset = _log_size()
    if _try_browser(br) == "ok" and _wait_page(offset):
        return True

    # 再试一次 shell 方式（有时浏览器刚起、或者前一次被拦下了）
    offset = _log_size()
    if _open_via_shell() and _wait_page(offset):
        return True

    return False


def _open_via_shell() -> bool:
    """让系统用默认浏览器打开 URL，并确认服务端收到了页面请求。

    只让**GUI 程序**去做这件事，两种方式都是进程内调用或启动 GUI 程序，
    因此绝不会闪窗：

      1. `os.startfile`：进程内调 ShellExecute，最贴近"用户双击链接"。
      2. `explorer.exe <url>`：explorer 是 shell 本体，交给它打开链接
         与用户在地址栏粘贴完全等价。它是 GUI 进程，没有控制台，不闪窗。

    刻意**不**用 `cmd /c start` 和 `rundll32`：两者都是控制台程序，
    从 pythonw.exe 启动会在屏幕上闪黑框。宁可如实报失败，也不打扰用户。
    而且它们失败时既不抛异常也不返回错误码，返回值根本无法判成败——
    所以成败一律以"服务端有没有收到页面请求"为准。
    """
    for trigger, name in (
        (lambda: os.startfile(URL), "os.startfile"),  # noqa: S606
        (lambda: subprocess.Popen(
            ["explorer.exe", URL],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        ), "explorer.exe"),
    ):
        offset = _log_size()
        try:
            trigger()
        except Exception as e:
            log(f"{name} 调用失败: {e}")
            continue
        if _wait_page(offset):
            log(f"已通过 {name} 在你的浏览器里打开 {URL}")
            return True
        log(f"{name} 已请求，但服务端没收到页面请求")
    return False


# ---------------------------------------------------------------- 主流程

def main() -> int:
    already = alive()
    if not already:
        start_service()

    # 等服务就绪再开浏览器，否则用户看到的是「连接被拒」
    deadline = time.time() + 15
    while time.time() < deadline:
        if alive():
            break
        time.sleep(0.25)

    if not open_browser():
        log(f"!! 没能打开浏览器，请手动访问 {URL}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
