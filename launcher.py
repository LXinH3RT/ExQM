"""后台启动器：拉起 uvicorn 服务，然后打开浏览器 GUI。

用 pythonw.exe 运行本文件（无控制台），内部再用 CREATE_NO_WINDOW 启动服务，
全程不出现任何 cmd 窗口。服务进程独立于启动器和 bat，关闭窗口不会中断服务。

浏览器拉起的逻辑放在 `scripts/open_browser.py`——便携版的启动器也要用同一
份实现，放一处避免两边行为漂移。那边的模块开头说明了为什么不能依赖
`os.startfile` / `start http://`（会静默失败，且返回值无法区分成功）。
"""
from __future__ import annotations

import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = ROOT / ".venv" / "Scripts" / "python.exe"
LOG = ROOT / "data" / "service.log"

PORT = int(os.environ.get("TIKU_PORT", "8100"))
HEALTH = f"http://127.0.0.1:{PORT}/api/health"

# 浏览器模块放在 scripts/ 下。直接按路径加载，不依赖 sys.path 上有没有它，
# 这样从任何工作目录启动都能找到。
sys.path.insert(0, str(ROOT / "scripts"))
import open_browser  # noqa: E402


def log(msg: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(msg.rstrip() + "\n")
    except OSError:
        pass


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


def main() -> int:
    if not alive():
        start_service()

    if not open_browser.wait_and_open(PORT):
        log(f"!! 所有方式都没能打开浏览器，请手动访问 http://127.0.0.1:{PORT}/")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
