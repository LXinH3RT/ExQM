#!/usr/bin/env python3
"""发布 zip 的「解压即用」回归测试。

存在的原因：v1.0.1 的 macOS 包在真机上双击直接失败，报「安装目录可能
不完整，请重新解压整个压缩包」，而**重新解压永远修不好**——文件一个
都不缺，只是 `python/bin/python3` 丢了可执行位。当时的 CI 冒烟测试是
自己起 uvicorn 的，完全绕过了 `start.command`，所以这个 bug 一路走到
了用户手上。

这里补上的正是那一环：**解压，然后真的执行用户的启动入口**。

    python scripts/verify_package.py dist/ExQM-1.0.1-macos-arm64.zip
    python scripts/verify_package.py dist/ExQM-*.zip --probe-only

检查项：
  1. zip 结构：无重名、无反斜杠、无绝对路径、单顶层目录、关键路径 CRC 正确；
  2. 权限位：python3 与 start.command 在 zip 里记为 0755；
  3. 解压后**模拟最坏情况**：把两个可执行位抹成 0644（第三方解压器、
     经 Windows 中转都会这样），启动脚本必须仍能自愈并通过；
  4. 用 `EXQM_DRY_RUN=1` 真跑启动脚本，必须 exit 0 且打印版本号；
  5. 非 ASCII 资源名（启动说明）能正常解出。

在非 macOS 主机上，第 3/4 项会自动跳过并明确报告，不静默通过。
"""
from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

KEY_PATHS = (
    "start.command",
    "start.bat",
    "启动.bat",
    "launcher.py",
    "apps/web/dist/index.html",
    "python/bin/python3",
    "python/python.exe",
    "VERSION",
)


def _scratch_dir(prefix: str) -> Path:
    """给解压用的临时目录。

    不能直接信任 `tempfile.mkdtemp()`：在受限环境里系统临时目录可能不可写，
    而 `tempfile.gettempdir()` 会**静默退回当前目录**——于是临时目录被建到
    仓库根目录下，跑一次就多几个 `tmpXXXX` 垃圾，甚至被误提交。
    这里显式排除「gettempdir 恰好等于工作目录」这种退回结果，再退而用
    包内的 data/tmp。
    """
    cands: list[Path] = []
    tmp = Path(tempfile.gettempdir()).resolve()
    if tmp != Path.cwd().resolve() and tmp != ROOT.resolve():
        cands.append(tmp)
    cands.append(ROOT / "data" / "tmp")
    for base in cands:
        try:
            base.mkdir(parents=True, exist_ok=True)
            probe = base / f".write-probe-{os.getpid()}"
            probe.write_bytes(b"")
            probe.unlink()
            return Path(tempfile.mkdtemp(prefix=prefix, dir=base))
        except OSError:
            continue
    raise SystemExit("找不到可写的临时目录")


def _c(*a):
    print(*a)


def _fix_stdout_encoding() -> None:
    """Windows 控制台默认是 cp1252（英文版系统），打中文会 UnicodeEncodeError。

    这与 scripts/build_release.py 里那个函数的成因完全一样：CI 的
    windows-latest 就是英文版，`print("构建 …")` 会直接抛异常并以 1 退出。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def check_zip_structure(zpath: Path) -> list[str]:
    """静态结构检查。返回问题列表。"""
    bad: list[str] = []
    with zipfile.ZipFile(zpath) as z:
        infos = z.infolist()
        names = [i.filename for i in infos]

        if not infos:
            return ["zip 是空的"]

        # 重名
        seen = set()
        for n in names:
            if n in seen:
                bad.append(f"重名条目：{n}")
            seen.add(n)

        # 反斜杠 / 绝对路径 / 上跳
        for n in names:
            if "\\" in n:
                bad.append(f"条目含反斜杠：{n}")
            if n.startswith("/") or n.startswith("../") or "/../" in n:
                bad.append(f"条目是绝对路径或含上跳：{n}")

        # 单顶层目录
        tops = {n.split("/")[0] for n in names}
        if len(tops) != 1:
            bad.append(f"顶层目录不唯一，解压后不会得到一个自包含文件夹：{sorted(tops)[:5]}")

        # 关键路径可读且 CRC 正确
        for k in KEY_PATHS:
            hits = [n for n in names if n == k or n.endswith("/" + k)]
            if not hits:
                continue                          # 平台差异，缺了不算错
            try:
                z.read(hits[0])
            except Exception as e:                # noqa: BLE001
                bad.append(f"{k} 读取/CRC 失败：{e}")

        # 权限位
        for k in ("python/bin/python3", "start.command"):
            hits = [i for i in infos
                    if i.filename == k or i.filename.endswith("/" + k)]
            if not hits:
                continue
            mode = (hits[0].external_attr >> 16) & 0o777
            if mode != 0o755:
                bad.append(
                    f"{k} 在 zip 里记的权限是 0o{mode:o}，应为 0o755"
                    f"（create_system={hits[0].create_system}）")
    return bad


def extract(zpath: Path, dest: Path) -> Path:
    with zipfile.ZipFile(zpath) as z:
        z.extractall(dest)
    tops = list(dest.iterdir())
    if len(tops) != 1:
        raise SystemExit(f"解压后顶层不唯一：{tops}")
    return tops[0]


def check_launcher_runs(pkg: Path, *, wipe_exec: bool) -> list[str]:
    """真跑启动脚本。`wipe_exec` 时先把可执行位抹掉，模拟最坏解压器。"""
    bad: list[str] = []
    is_win_pkg = (pkg / "python" / "python.exe").is_file()
    script = pkg / ("start.bat" if is_win_pkg else "start.command")
    if not script.is_file():
        return [f"包里没有 {script.name}"]

    # 没有 dry-run 开关的脚本绝不能执行。
    #
    # 这条护栏是真的踩出来的：拿 1.0.1 的旧包测时，旧 start.bat 不认
    # EXQM_DRY_RUN，于是它**真的起了服务、真的打开了 Edge**，还在解压出的
    # 临时目录里留下 data/tmp/browser-profile 与一个活着的 python 进程，
    # 把目录句柄占住导致清理失败。测试脚本擅自启动真实服务、擅自弹浏览器，
    # 在任何机器上都是不可接受的副作用。
    text = script.read_text(encoding="utf-8", errors="replace")
    if "EXQM_DRY_RUN" not in text:
        return [f"{script.name} 不支持 EXQM_DRY_RUN 开关，拒绝执行"
                f"（否则会真的启动服务并打开浏览器）"]

    if wipe_exec and not is_win_pkg:
        # 最容易丢位的两个：python3 是最大的文件，start.command 是入口
        for rel in ("python/bin/python3", "start.command"):
            p = pkg / rel
            if p.is_file():
                p.chmod(0o644)
        if (pkg / "python/bin/python3").is_file():
            mode = stat.S_IMODE((pkg / "python/bin/python3").stat().st_mode)
            if mode & 0o111:
                bad.append("测试自身没生效：python3 仍可执行")

    env = dict(os.environ)
    env["EXQM_DRY_RUN"] = "1"
    env["TIKU_NO_UPDATE_CHECK"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if is_win_pkg:
        env["PYTHONUTF8"] = "1"
        cmd = ["cmd", "/c", "call", script.name]
    else:
        cmd = ["bash", str(script)]
    try:
        r = subprocess.run(cmd, cwd=str(pkg), env=env,
                           capture_output=True, text=True, errors="replace",
                           encoding="utf-8",
                           timeout=300)
    except Exception as e:                        # noqa: BLE001
        return [f"{script.name} 无法执行：{e}"]

    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        bad.append(f"{script.name} 退出码 {r.returncode}")
    # die() 刻意 exit 0（为了让 Terminal 关窗口），所以不能只看退出码，
    # 必须确认它走的是通过分支。
    if "检查通过" not in out:
        bad.append(f"{script.name} 没走到通过分支，输出：\n{out.strip()[:1500]}")
    if "重新解压" in out:
        bad.append(f"{script.name} 报了「重新解压」类错误（说明自愈没生效）")
    return bad


def main() -> int:
    _fix_stdout_encoding()
    ap = argparse.ArgumentParser()
    ap.add_argument("zip", nargs="+")
    ap.add_argument("--probe-only", action="store_true",
                    help="只做静态检查，不解压执行")
    args = ap.parse_args()

    failures = 0
    for zs in args.zip:
        zpath = Path(zs)
        _c(f"\n=== {zpath.name} ===")
        if not zpath.is_file():
            _c("  不存在，跳过")
            failures += 1
            continue

        problems = check_zip_structure(zpath)
        if problems:
            for p in problems:
                _c(f"  !! {p}")
            failures += 1
        else:
            _c("  结构检查通过")

        if args.probe_only:
            continue

        # 哪个平台的包就看宿主能不能执行它的二进制
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
        is_win_pkg = any(n.endswith("/python/python.exe") for n in names)
        host_ok = (sys.platform == "win32") if is_win_pkg else (
            sys.platform == "darwin")
        if not host_ok:
            _c("  跳过解压执行：宿主平台与包不匹配，无法执行包内的二进制。")
            _c("  （静态检查已覆盖权限位；执行验证由 CI 对应 runner 完成。）")
            continue

        tmp = _scratch_dir("exqm-verify-")
        try:
            pkg = extract(zpath, tmp)
            # 先测最坏情况：可执行位被抹掉也必须能起来
            _c("  执行验证：抹掉可执行位（模拟最坏解压器）")
            errs = check_launcher_runs(pkg, wipe_exec=True)
            if errs:
                for e in errs:
                    _c(f"  !! {e}")
                failures += 1
            else:
                _c("  ok")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    _c("")
    if failures:
        _c(f"失败项：{failures}")
        return 1
    _c("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
