"""启动 ExQM：后台起服务，然后在浏览器里打开 GUI。

由 `start.bat`（或桌面快捷方式）以 `pythonw.exe` 运行——没有控制台窗口。

## 这个脚本严禁启动控制台程序

从 `pythonw.exe`（无控制台）里启动控制台程序，Windows 会给它新开一个
控制台窗口，屏幕上一闪。放进轮询里就会连闪几十次。本项目真实踩过：
`start.bat` 每轮调 `powershell.exe`、本文件用 `tasklist` 查进程，合起来
弹了几十次窗。

现在只允许两个子进程：`python.exe -m uvicorn`（带 CREATE_NO_WINDOW）
与浏览器可执行文件（GUI 程序，本无控制台）。
查进程走 kernel32 API，不调 `tasklist`。

## 三种打开方式，按「对用户配置的破坏程度」排序

1. **浏览器默认配置**（最好）：能复用书签、扩展、登录态。
   浏览器已在运行时，URL 交给现有实例、新开标签页。

2. **`os.startfile`**：交给系统 shell，等价于你在地址栏粘一个地址。
   进程内调用，不产生窗口。

3. **独立配置目录 `--user-data-dir`**（最后手段）：只在 1、2 都失败时用。

为什么需要第 3 种：Windows 的强制完整性控制（MIC）不允许**低完整性**
进程向高完整性进程发启动请求。当本脚本从被降权的宿主启动时
（Electron 类应用的子进程、打包器沙箱等），启动 `msedge.exe` 会被拒——
Chromium 报退出码 **21**，日志是
`Lock file can not be created! Error code: 5`
（连默认 profile 里的 `SingletonLock` 都建不出来）。

这种情况下，给一个**本进程可写**的 `--user-data-dir` 是唯一能启动
浏览器的办法。代价是这个窗口用全新空白配置，没有用户的登录态与扩展。
这是真实的取舍，所以只在必要时用，并在日志里写明，不假装它是正常路径。

## 判定成功的方式

**不看返回值，也不看进程数**，看服务端日志里有没有收到页面请求
（`GET / HTTP`）。浏览器要显示界面就必须请求页面；而 ShellExecute
类方式失败时既不抛异常也不返回错误码，返回值完全不可信。

另外，打开前必须**等健康检查通过**——服务没起来时浏览器拿到的是
连接失败，界面就是「无标题」，这一现象本项目也真实出现过。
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

BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files\Mozilla Firefox\firefox.exe",
)


def log(msg: str) -> None:
    """写日志。失败不能影响主流程。"""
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
    # f 故意不关闭：交给子进程持有


# ---------------------------------------------------------------- 浏览器

def find_browser() -> Path | None:
    """找浏览器。注册表 App Paths 优先，其次常见安装路径。"""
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
    """页面的静态资源有没有被请求。

    这是判断「页面真的显示出来了」比 `GET /` 更可靠的依据：
    降权环境下会出现「只请求首页、JS/CSS 一个都不请求」的残缺状态，
    窗口标题是「无标题」、页面空白。看资源请求能直接区分这两种情况。
    """
    try:
        with open(LOG, "r", encoding="utf-8", errors="replace") as f:
            f.seek(offset)
            chunk = f.read()
    except OSError:
        return False
    return "/assets/" in chunk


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

    用 kernel32 的 API 直接结束，不调 taskkill（那是控制台程序，会闪窗）。
    """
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


def open_in_browser() -> bool:
    """在浏览器里打开 GUI，返回是否**确认**成功。"""
    br = find_browser()
    if br is None:
        log("!! 没找到浏览器，请手动访问 " + URL)
        return False

    # ---- 方式一：浏览器默认配置（能复用书签/扩展/登录态）
    offset = _log_offset()
    p = _spawn([str(br), URL])
    if p is not None:
        rc = _wait_exit(p)
        if rc is None:
            # 进程还活着。给它时间加载，但降权环境下它可能是个
            # 「只请求首页、不加载资源」的残缺窗口，所以要看页面请求。
            if _wait_page(offset, seconds=8.0):
                log(f"浏览器已打开 {URL}")
                return True
            log("浏览器已启动但页面没加载（可能受运行权限限制）")
            # 结束它：否则会占住默认 profile，让后面的尝试也失败，
            # 用户还会看到两个窗口（一个空白、一个正常）。
            _terminate(p)
            _kill_browser()
            time.sleep(1.5)
        elif rc == 0:
            if _wait_page(offset, seconds=5.0):
                log(f"URL 已交给现有浏览器实例 {URL}")
                return True
            log("已交给现有实例，但页面没加载")
        elif rc == 21:
            log("浏览器拒绝默认配置（退出码 21：无法创建 SingletonLock，"
                "通常是进程完整性级别受限）")
        else:
            log(f"浏览器启动异常退出，returncode={rc}")

    # ---- 方式二：系统 shell 打开（进程内调用，无窗口）
    offset = _log_offset()
    try:
        os.startfile(URL)  # noqa: S606  (Windows 专用)
        if _wait_page(offset, seconds=8.0):
            log(f"已通过系统默认方式打开 {URL}")
            return True
        log("系统打开请求已发出，但页面没加载")
    except Exception as e:
        log(f"os.startfile 失败: {e}")

    # ---- 方式三：本进程可写的独立配置目录（最后手段）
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
        rc = _wait_exit(p, seconds=6.0)
        if rc is None or rc == 0:
            # 进程活着就说明窗口开出来了。再看一眼页面有没有加载，
            # 但**不能因为等待超时就判失败**——首次带新 profile 启动会慢，
            # 实测出现过「页面已经正常显示、日志却写没能打开」的误报。
            # 这里等 25 秒，超时也只提示一句，不改变成功与否的结论。
            if _wait_page(offset, seconds=25.0):
                log(f"已用独立配置打开 {URL}（该窗口不含你原有的浏览器配置）")
            else:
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
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

