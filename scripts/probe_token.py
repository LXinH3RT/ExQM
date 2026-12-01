"""关键验证：pythonw.exe 从 bat 启动时，子进程的完整性级别是什么。

用户的 Edge 手动能开，脚本启动却得到退出码 21（用户数据目录不可写）。
差别只可能在「启动脚本的进程令牌」。

本探针把关键事实写进日志：
  - 当前进程的完整性级别
  - 能否在 Edge 的 User Data 下创建文件
  - 当前登录会话 / 令牌类型

用户在自己桌面上跑一次，就能确定是不是脚本把权限弄丢了。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = Path(os.environ.get("TIKU_DATA_DIR", ROOT / "data")) / "token.log"


def log(msg: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(msg.rstrip() + "\n")
    except OSError:
        pass


def integrity_level() -> tuple[str, int]:
    """取当前进程的完整性级别（S-1-16-xxxx）。

    优先用 PowerShell 外的纯 ctypes 方式；失败则退回 `whoami /groups`
    解析——后者在受限会话里更稳（本机实测 ctypes 版会 OpenProcessToken 失败）。
    """
    # 方式一：whoami /groups，找 "Mandatory Label" 那一行的 SID 末段
    try:
        out = subprocess.run(
            ["whoami", "/groups"],
            capture_output=True, text=True, errors="replace", timeout=10,
        ).stdout
        names = {0x1000: "Low", 0x2000: "Medium",
                 0x3000: "High", 0x4000: "System"}
        import re
        for line in out.splitlines():
            if "Mandatory Label" in line or "强制标签" in line:
                m = re.search(r"S-1-16-(\d+)", line)
                if m:
                    rid = int(m.group(1))
                    return (names.get(rid, f"未知(0x{rid:x})"), rid)
    except (OSError, subprocess.TimeoutExpired):
        pass

    # 方式二：ctypes OpenProcessToken
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    TOKEN_QUERY = 0x0008
    TokenIntegrityLevel = 25
    h = wintypes.HANDLE()
    if advapi.OpenProcessToken(kernel32.GetCurrentProcess(),
                               TOKEN_QUERY, ctypes.byref(h)):
        try:
            size = wintypes.DWORD(0)
            advapi.GetTokenInformation(h, TokenIntegrityLevel, None, 0,
                                       ctypes.byref(size))
            buf = ctypes.create_string_buffer(size.value)
            if advapi.GetTokenInformation(h, TokenIntegrityLevel, buf,
                                          size, ctypes.byref(size)):
                sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
                arr = ctypes.cast(sid_ptr, ctypes.POINTER(ctypes.c_byte * 8))
                rid = int.from_bytes(bytes(arr.contents)[-4:], "little")
                names = {0x1000: "Low", 0x2000: "Medium",
                         0x3000: "High", 0x4000: "System"}
                return (names.get(rid, f"未知(0x{rid:x})"), rid)
        finally:
            kernel32.CloseHandle(h)

    return ("无法确定", -1)


def can_write_edge_ud() -> tuple[bool, str]:
    ud = Path(os.path.expandvars(
        r"%LOCALAPPDATA%\Microsoft\Edge\User Data"))
    probe = ud / "__write_probe.tmp"
    try:
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return (True, "可写")
    except OSError as e:
        return (False, f"{type(e).__name__}: {e}")


def main() -> None:
    log("\n===== token probe =====")
    log(f"可执行文件: {sys.executable}")
    name, rid = integrity_level()
    log(f"完整性级别: {name} (0x{rid:x})")
    log(f"用户: {os.environ.get('USERNAME')}")
    ok, msg = can_write_edge_ud()
    log(f"Edge User Data 可写: {ok} ({msg})")

    # 关键对照：尝试启动 Edge，看退出码
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    if edge.is_file():
        try:
            p = subprocess.Popen(
                [str(edge), "about:blank"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True)
            import time
            for _ in range(20):
                time.sleep(0.25)
                rc = p.poll()
                if rc is not None:
                    log(f"Edge 退出码: {rc}")
                    break
            else:
                log("Edge 仍在运行（成功）")
                p.terminate()
        except OSError as e:
            log(f"Edge 启动失败: {e}")
    log("===== end =====\n")


if __name__ == "__main__":
    main()
