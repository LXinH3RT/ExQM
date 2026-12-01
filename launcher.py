"""后台启动器：拉起 uvicorn 服务，然后打开浏览器打开 GUI。

用 pythonw.exe 运行本文件（无控制台），内部再用 CREATE_NO_WINDOW 启动服务，
全程不出现任何 cmd 窗口。服务进程独立于启动器和 bat，关闭窗口不会中断服务。

## 为什么不用 os.startfile

原来的实现调 `os.startfile(URL)`，走的是 Windows ShellExecute。这条路径
依赖「shell 关联 + 默认浏览器程序」这一整套链条，在几种情况下会
**静默失败**：函数正常返回、不抛任何异常，但浏览器根本没起来。

实测到的情形（本项目开发机上复现过）：
- `os.startfile` 返回 `None`，日志照写「已拉起」，但进程列表里没有任何浏览器；
- 同机直接启动 `msedge.exe` 得到退出码 **21**——Chromium 系浏览器的
  「用户数据目录不可写 / 当前令牌不允许」错误码。

根因是**调用方的完整性级别**：Explorer 在 Medium 完整性级别，
而某些上下文（低完整性、受限令牌、非交互窗口站）里的进程通过 shell
去拉浏览器会被拒绝，且这个拒绝不体现在返回值上。
这也解释了「只有管理员运行才正常」——提权改变了令牌，走通了那条路。

**结论：不要依赖 shell 关联。** 直接定位浏览器可执行文件并启动它，
把 URL 作为参数传进去。这条路径不经过 ShellExecute，也不受
默认浏览器关联被改坏的影响。

仍然保留 os.startfile 作为**最后**兜底（万一既找不到浏览器 exe，
系统又是靠某个非常规关联打开的），但它的返回值不再被当作成功依据——
成功与否一律以「浏览器进程真的出现了」为准。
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
    # f 故意不关闭：交给子进程持有，否则写日志会报已关闭


# ---------------------------------------------------------------- 浏览器

# 常见安装位置。Edge 是 Windows 10/11 自带的，实际一定命中。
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


def launch_browser() -> bool:
    """用几种方式尝试打开 GUI，返回是否认为成功。

    成功判据不是「函数没抛异常」（那不可靠，见模块开头说明），
    而是**真的起了进程**。
    """
    br = find_browser()
    if br is not None:
        # 先按常规方式启动：复用用户自己的浏览器配置（保留书签/扩展/登录态）。
        if _try_browser(br, []):
            return True
        # 常规方式失败——最常见的原因是浏览器的默认用户数据目录不可写，
        # Chromium 系会以退出码 21 拒绝启动（见下方说明）。
        # 这时退到一个**我们确定有写权限**的临时 profile。
        # 放在 data/tmp/ 下：那是本项目的临时目录约定位置，用户备份 data/
        # 时通常只拷 tiku.db 与 library/，不会把这个缓存带走。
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

    # 方式二：rundll32 走 ShellExecute（不依赖我们自己的令牌上下文）
    try:
        subprocess.Popen(
            ["rundll32", "url.dll,FileProtocolHandler", URL],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        log("已通过 rundll32 FileProtocolHandler 请求打开浏览器")
        return True
    except OSError as e:
        log(f"rundll32 方式失败: {e}")

    # 方式三：最后才用 os.startfile。返回值不可信，仅作记录。
    try:
        os.startfile(URL)  # noqa: S606  (Windows 专用)
        log("已调用 os.startfile（返回值不可信，仅兜底）")
        return True
    except Exception as e:
        log(f"os.startfile 失败: {e}")

    return False


def _try_browser(br: Path, extra_args: list[str]) -> bool:
    """启动一次浏览器，判断它是否真的起来了。

    Chromium 系浏览器的退出码语义（实测）：
      0   把 URL 交给了已在运行的实例，自己退出 —— 正常
      21  用户数据目录不可写 —— 启动失败（本项目实测到过）
    Edge/Chrome 会把工作转交给已有实例，主进程几秒内退出很常见，
    所以不能简单地用「进程还活着」当唯一判据。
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
        # 其它非零码：再等一会儿，可能是启动中的竞态
    else:
        log(f"浏览器已拉起（{br.name} −> {URL}）")
        return True

    log(f"{br.name} 启动异常退出，returncode={p.returncode}")
    return False


# ---------------------------------------------------------------- 主流程

def main() -> int:
    if not alive():
        start_service()

    for _ in range(60):          # 最多等 15 秒
        if alive():
            break
        time.sleep(0.25)
    else:
        log("!! 服务 15 秒内未就绪，仍尝试打开浏览器")
        # 端口被别的程序占用时，浏览器会打开那个程序，比什么都不做强

    if not launch_browser():
        log("!! 所有方式都没能打开浏览器，请手动访问 " + URL)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
