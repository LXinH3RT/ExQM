"""启动 ExQM：后台拉起服务，然后在浏览器里打开 GUI。

由 `start.bat`（或桌面快捷方式）以 `pythonw.exe` 运行——没有控制台窗口，
双击后不会闪黑框。服务进程用 `CREATE_NO_WINDOW` 独立启动，因此关闭
启动器或它的窗口都不会中断服务。

## 为什么不用 os.startfile 或 `start http://...`

两者都走 Windows ShellExecute，失败时**不抛异常**：函数正常返回、
日志照写「已拉起」，但浏览器根本没出现，用户只看到「双击了没反应」。

实测（本机用 pythonw.exe 复现）：
  - `os.startfile` 返回 `None`，进程列表里没有任何浏览器；
  - 同机直接启动 `msedge.exe` 得到退出码 **21**，即 Chromium 系的
    「用户数据目录不可写 / 当前令牌不允许」。

两个叠加因素：

1. **依赖 shell 关联**。ShellExecute 需要关联链完整。精简或受限会话里
   （无 explorer、非交互窗口站、低完整性）它会静默失败，返回值无法区分。
2. **浏览器自己的用户数据目录写不进去**。Chromium 系直接拒绝启动（码 21），
   既不降级也不报错给调用方。

管理员身份之所以「能用」，是提权同时打通了两条路——那是副作用，不是修法。

## 做法

判据不是「没抛异常」，而是**浏览器进程真的起来了**。依次尝试：
直接启动浏览器 exe → 码 21 时换可写 profile 重试 → rundll32 → os.startfile。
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


def _try_browser(br: Path, extra_args: list[str]) -> bool:
    """启动一次浏览器，判断它是否真的起来了。

    Chromium 系退出码语义（实测）：
      0   把 URL 交给了已在运行的实例，自己退出 —— 正常
      21  用户数据目录不可写 —— 启动失败
    Edge/Chrome 会把工作转交给已有实例，主进程几秒内退出很常见，
    所以不能只用「进程还活着」当唯一判据。
    """
    args = [str(br), URL, *extra_args]
    try:
        p = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except OSError as e:
        log(f"启动 {br.name} 失败: {e}")
        return False

    for _ in range(8):            # 最多观察 2 秒
        time.sleep(0.25)
        rc = p.poll()
        if rc is None:
            log(f"浏览器已拉起（{br.name} −> {URL}）")
            return True
        if rc == 0:
            log(f"{br.name} 已把 URL 交给现有实例")
            return True
        if rc == 21:
            log(f"{br.name} 退出码 21（用户数据目录不可写），准备换 profile 重试")
            return False
    else:
        log(f"浏览器已拉起（{br.name} −> {URL}）")
        return True

    log(f"{br.name} 启动异常退出，returncode={p.returncode}")
    return False


def open_browser() -> bool:
    """尝试打开 GUI，返回是否认为成功。"""
    br = find_browser()
    if br is not None:
        # 先按常规方式：复用用户自己的浏览器配置（书签/扩展/登录态都在）
        if _try_browser(br, []):
            return True
        # 常规失败——最常见原因是浏览器默认用户数据目录不可写（码 21）。
        # 退到一个我们确定有写权限的临时 profile。放 data/tmp/ 下：
        # 那是本项目的临时目录约定位置，不会被当作用户数据备份。
        fallback = ROOT / "data" / "tmp" / "browser-profile"
        try:
            fallback.mkdir(parents=True, exist_ok=True)
            if _try_browser(br, [f"--user-data-dir={fallback}",
                                 "--no-first-run",
                                 "--no-default-browser-check"]):
                log(f"已用备用 profile 启动浏览器：{fallback}")
                return True
        except OSError as e:
            log(f"备用 profile 创建失败: {e}")

    # rundll32：令牌上下文不同，有时 shell 失败它能成
    try:
        subprocess.Popen(
            ["rundll32", "url.dll,FileProtocolHandler", URL],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        log("已通过 rundll32 FileProtocolHandler 请求打开浏览器")
        return True
    except OSError as e:
        log(f"rundll32 方式失败: {e}")

    # 最后兜底。返回值不可信，仅作记录。
    try:
        os.startfile(URL)  # noqa: S606  (Windows 专用)
        log("已调用 os.startfile（返回值不可信，仅兜底）")
        return True
    except Exception as e:
        log(f"os.startfile 失败: {e}")

    return False


# ---------------------------------------------------------------- 主流程

def main() -> int:
    if not alive():
        start_service()

    # 等服务就绪再开浏览器，否则用户看到的是「连接被拒」
    deadline = time.time() + 15
    while time.time() < deadline:
        if alive():
            break
        time.sleep(0.25)

    if not open_browser():
        log(f"!! 所有方式都没能打开浏览器，请手动访问 {URL}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
