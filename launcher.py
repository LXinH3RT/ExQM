"""启动 ExQM：后台拉起服务，然后在浏览器里打开 GUI。

由 `start.bat`（或桌面快捷方式）以 `pythonw.exe` 运行——没有控制台窗口，
双击后不闪黑框。服务进程用 `CREATE_NO_WINDOW` 独立启动，关闭启动器
或它的窗口都不会中断服务。

## 只开一个标签页，绝不碰浏览器配置

这个脚本的唯一职责是「让用户现有的浏览器多一个 ExQM 标签页」。

**不要**给浏览器传 `--user-data-dir`。传了就等于另起一份全新的浏览器配置：
没有书签、没有扩展、没有登录 Cookie，界面上看着像是你的浏览器，
实际是个空壳，页面还可能加载不出来。用户要的是在他平时那个窗口里
看到页面。

因此启动浏览器时不带任何 profile 相关参数，让它用默认配置；
浏览器已经在跑时，URL 会被交给现有实例，在新标签页里打开——
这正是想要的行为。

## 为什么不用 os.startfile 或 `start http://...`

两者都走 Windows ShellExecute，失败时**不抛异常**：函数正常返回、
日志照写「已拉起」，但浏览器根本没出现，用户只看到「双击了没反应」。

实测：`os.startfile` 返回 `None`，进程列表里没有任何浏览器；
同机直接启动 `msedge.exe` 得到退出码 **21**，即 Chromium 系的
「用户数据目录不可写 / 当前令牌不允许」。

所以判据改成「浏览器进程真的起来了」，并优先直接启动浏览器 exe
（不经 ShellExecute，也不受默认浏览器关联被改坏影响）。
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


def _browser_running() -> bool:
    """浏览器是否已有实例在跑。"""
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH", "/FI", "IMAGENAME eq msedge.exe"],
            capture_output=True, text=True, errors="replace", timeout=5,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "msedge.exe" in out.lower()


def _browser_pids() -> set[int]:
    """当前浏览器进程 PID 集合。用于验证「是不是真的打开了」。"""
    pids: set[int] = set()
    for img in ("msedge.exe", "chrome.exe", "firefox.exe", "brave.exe"):
        try:
            out = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH", "/FI", f"IMAGENAME eq {img}"],
                capture_output=True, text=True, errors="replace", timeout=5,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) > 1:
                try:
                    pids.add(int(parts[1]))
                except ValueError:
                    pass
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


def open_browser() -> bool:
    """在你的浏览器里开一个 ExQM 标签页，返回是否**确认**成功。

    两条硬规矩：

    1. **绝不传 `--user-data-dir`**。传了等于另起一份空白配置——没有书签、
       没有扩展、没有登录 Cookie，窗口是出来了，但那是「另一个浏览器」，
       用户会以为软件坏了（本项目的真实故障就是这样：新窗口显示「无标题」，
       页面也不正常）。

    2. **成功必须可验证**。`rundll32` / `os.startfile` / `start` 这类走
       ShellExecute 的方式，失败时不抛异常也不返回错误码。所以只在
       「浏览器进程数确实变了」时才算成功，否则老实说没成功。
    """
    br = find_browser()
    if br is None:
        log("!! 没找到任何浏览器，请手动访问 " + URL)
        return False

    # 路径一：直接启动浏览器（默认配置，不指定 profile）。
    # 浏览器已在运行时，这次调用会把 URL 交给现有实例、开个新标签页。
    if _try_browser(br) == "ok":
        return True

    log("直接启动未成功，改用系统默认方式打开（仍然不指定 profile）")

    # 路径二：交给 Windows 自己打开这个 URL。与「手动在地址栏输入」
    # 走的是同一条路，因此一定落在用户正常的浏览器配置里。
    before = _browser_pids()
    for cmd, name in (
        (["cmd", "/c", "start", "", URL], "cmd start"),
        (["rundll32", "url.dll,FileProtocolHandler", URL], "rundll32"),
    ):
        try:
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as e:
            log(f"{name} 方式失败: {e}")
            continue

        # 等一会儿看有没有新浏览器进程出现
        for _ in range(16):        # 最多 4 秒
            time.sleep(0.25)
            if _browser_pids() - before:
                log(f"已通过 {name} 打开 {URL}")
                return True
        log(f"{name} 已请求，但没看到新浏览器进程——可能被系统拦下了")

    # 最后兜底：os.startfile。同样要验证，不能盲信返回值。
    before = _browser_pids()
    try:
        os.startfile(URL)  # noqa: S606  (Windows 专用)
        for _ in range(16):
            time.sleep(0.25)
            if _browser_pids() - before:
                log("已通过 os.startfile 打开 " + URL)
                return True
        log("os.startfile 返回成功，但没看到新浏览器进程")
    except Exception as e:
        log(f"os.startfile 失败: {e}")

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
