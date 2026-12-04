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
import socket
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
    # 用户可见的工作流依赖下面四项。1.0.x 的包缺了它们：界面上的
    # 「方式一：本地 Agent 拆解」指向不存在的 agent/AGENTS.md，
    # 手册里的校验命令依赖不存在的 scripts/import_bundle.py。
    "agent/AGENTS.md",
    "agent/prompts/题目级拆解-试卷教辅入库.md",
    "docs/Agent拆解指南.md",
    "scripts/import_bundle.py",
)

# 平台无关、**必须存在**的工作流资源。与 KEY_PATHS 的区别见 check_zip 里的说明。
WORKFLOW_PATHS = (
    "agent/AGENTS.md",
    "agent/prompts/题目级拆解-试卷教辅入库.md",
    "agent/prompts/目录级拆解-课本建纲.md",
    "docs/Agent拆解指南.md",
    "docs/组卷指南.md",
    "scripts/import_bundle.py",
    "packages/schema/catalog-bundle.schema.json",
    "packages/schema/question-bundle.schema.json",
)

# 包里**不该有**的东西。发出去只会让用户以为包坏了：
# 这些脚本要么需要 node_modules、要么需要写权限或网络。
FORBIDDEN_PATHS = (
    "scripts/build_release.py",
    "scripts/fetch_deps.py",
    "scripts/verify_package.py",
    "scripts/verify_updater.py",
    "scripts/probe_token.py",
    "scripts/requirements-pack.txt",
)

# 只允许出现在**包根第一层**的禁用文件。不能并进 FORBIDDEN_PATHS：
# 那里按 `n.endswith("/" + k)` 匹配，而 `agent/AGENTS.md` 也以
# `AGENTS.md` 结尾，会把合法文件误判成违禁——这个误报真出现过。
FORBIDDEN_ROOT_FILES = (
    "AGENTS.md",   # 根 AGENTS.md 指向不入库的 AgentsReadMe.md
)

# 包里不得再出现的教材/试题内容（1.1.0 起清空）。
# 用目录前缀判断，不枚举文件名——枚举会随内容变化而失效。
FORBIDDEN_PREFIXES = (
    "seed/",
)
FORBIDDEN_SEED_ALLOWED = ("seed/README.md",)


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

        # 工作流资源必须**真的在**，不能像上面那样「缺了不算错」。
        # 平台差异只影响 python/bin/python3 与 python/python.exe 那两个；
        # 下面这几项与平台无关，缺一个就说明用户会照着界面指引扑空。
        for k in WORKFLOW_PATHS:
            if not [n for n in names if n == k or n.endswith("/" + k)]:
                bad.append(
                    f"包里缺少 {k}——界面上的「方式一：本地 Agent 拆解」"
                    f"与手册里的命令都会指向不存在的文件")

        # 开发工具与本地专用文件不得混进包
        for k in FORBIDDEN_PATHS:
            if [n for n in names if n == k or n.endswith("/" + k)]:
                bad.append(f"包里混进了不该发布的文件：{k}")

        # 包根第一层的禁用文件。用「顶层目录名 + 文件名」精确判断，
        # 避免把 agent/AGENTS.md 这类合法文件误伤。
        tops_for_check = {n.split("/")[0] for n in names if "/" in n}
        root_dir = tops_for_check.pop() if len(tops_for_check) == 1 else None
        if root_dir:
            for k in FORBIDDEN_ROOT_FILES:
                if f"{root_dir}/{k}" in names:
                    bad.append(f"包里混进了不该发布的根文件：{k}")

        # 教材/试题内容不得再随包分发
        for n in names:
            rel = n.split("/", 1)[1] if "/" in n else n
            if rel in FORBIDDEN_SEED_ALLOWED:
                continue
            for pref in FORBIDDEN_PREFIXES:
                if rel.startswith(pref):
                    bad.append(
                        f"包里仍有 {rel}。教材纲与样例题从 1.1.0 起不再随包"
                        f"分发，{pref} 下只允许 README.md")
                    break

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


def check_session_exit(pkg: Path) -> list[str]:
    """包里真的起一次服务，验证「页面全关了服务就退出」。

    ## 为什么这条必须在**包**里测

    这条功能完全依赖启动器与服务进程之间的约定：启动器设
    `EXQM_SESSION_WATCH`、服务用 `-m app.main` 启动才拿得到 `Server` 句柄。
    任何一环在打包时丢掉（例如只打了代码包、或 launcher 是旧版），
    功能就静默失效——**服务照常工作，只是永不退出**，测试不会报错，
    用户却仍然要自己去任务管理器杀进程。

    所以这里解压后直接起服务、打心跳、停心跳，看它会不会自己退。
    用 `EXQM_SESSION_STALE_AFTER` 把 30 秒压到 5 秒，不然一次验证要等半分钟。

    ## 判据

    - 有心跳时必须**活着**（否则用户在用的服务会被误杀）；
    - 心跳停止后必须**退出且端口释放**（否则功能等于没做）；
    - 退出码必须是 0（非 0 说明是异常收摊，日志里会留堆栈）。
    """
    import json
    import socket
    import time
    import urllib.error
    import urllib.request

    bad: list[str] = []
    is_win_pkg = (pkg / "python" / "python.exe").is_file()
    py = pkg / ("python/python.exe" if is_win_pkg else "python/bin/python3")
    if not py.is_file():
        return ["包里没有 Python 解释器，无法验证随页面退出"]

    port = _free_port()
    base = f"http://127.0.0.1:{port}"

    env = dict(os.environ)
    env["TIKU_PORT"] = str(port)
    env["TIKU_DATA_DIR"] = str(pkg / "data")
    env["PYTHONIOENCODING"] = "utf-8"
    if (pkg / "assets").is_dir():
        env["TIKU_ASSETS_DIR"] = str(pkg / "assets")
    # 这两项由 start 脚本设置；这里直接设，避免依赖脚本里的 dry-run 分支
    env["EXQM_SESSION_WATCH"] = "1"
    env["EXQM_SESSION_STALE_AFTER"] = "5"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(pkg), str(pkg / "apps" / "api")])

    proc = subprocess.Popen([str(py), "-m", "app.main"], cwd=str(pkg),
                            env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace")

    def api(path, method="GET", timeout=5):
        req = urllib.request.Request(base + path, method=method)
        req.add_header("Origin", base)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())

    try:
        deadline = time.time() + 60
        ready = False
        while time.time() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                return [f"服务启动即退出（码 {proc.returncode}）：\n{out[:1200]}"]
            try:
                api("/api/health")
                ready = True
                break
            except (urllib.error.URLError, OSError):
                time.sleep(0.3)
        if not ready:
            return ["服务在 60 秒内没有就绪"]

        # 1) 心跳必须被接受
        r = api("/api/session/ping", "POST")
        if r.get("watched") is not True:
            bad.append(f"心跳没被接受：{r}。启动器可能没设 EXQM_SESSION_WATCH")

        # 2) 有心跳时必须活着（阈值 5 秒，这里持续 7 秒）
        for _ in range(7):
            api("/api/session/ping", "POST")
            time.sleep(1)
        if proc.poll() is not None:
            bad.append(f"还在心跳服务却退出了（码 {proc.returncode}），"
                       f"会在用户正常使用时误杀服务")

        # 3) 停心跳后必须自己退
        deadline = time.time() + 40
        while time.time() < deadline and proc.poll() is None:
            time.sleep(0.4)
        rc = proc.poll()
        if rc is None:
            bad.append("心跳停止 40 秒后服务仍未退出——"
                       "「关掉页面就退出」没有生效")
        elif rc != 0:
            bad.append(f"服务自行退出但退出码是 {rc}（应为 0，非 0 说明异常收摊）")

        # 4) 端口必须释放
        for _ in range(30):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) != 0:
                    break
            time.sleep(0.2)
        else:
            bad.append("进程已退但端口仍被占用")

        # 5) 告别路径：关闭页面要立刻收摊，刷新则不许误杀
        #
        # 这条是 1.1.4 的主要改动。`pagehide` 在刷新和关闭时都触发，
        # 前端区分不了；能区分的是「告别之后有没有下一次打卡」。
        # 若这个时序不对，用户每刷新一次页面就会把自己的服务关掉，
        # 而单测里手动调 ping() 证明不了真实时序。
        bad.extend(_check_goodbye_flow(py, pkg, env))
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    return bad


def _check_goodbye_flow(py, pkg, base_env) -> list[str]:
    """验证「告别 → 无心跳 → 退出」与「告别 → 打卡 → 不退」。

    ## 这里必须用宽松的兜底超时，不能复用主验证那份

    主验证（`check_session_exit`）为了加速把 `EXQM_SESSION_STALE_AFTER`
    压到 5 秒，好让它几十秒内跑完。但那条兜底超时对**刷新场景**同样有效：
    压到 5 秒之后，「告别 → 1 秒后打卡 → 观察 8 秒」会在这 8 秒里撞上
    兜底超时，看起来像「刷新把服务关掉了」，其实是验证参数自己造成的。

    所以这里给兜底超时一个宽松值（60 秒），只验证告别这条路径本身的时序：
    告别后 5 秒内没有打卡就退出；有打卡就继续活着。
    """
    import json
    import socket
    import time
    import urllib.error
    import urllib.request

    bad: list[str] = []
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(base_env)
    env["TIKU_PORT"] = str(port)
    # 见 docstring：不能沿用主验证那个 5 秒的加速值
    env["EXQM_SESSION_STALE_AFTER"] = "60"

    proc = subprocess.Popen([str(py), "-m", "app.main"], cwd=str(pkg),
                            env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            if proc.poll() is not None:
                return ["（告别验证）服务启动即退出"]
            try:
                urllib.request.urlopen(base + "/api/health", timeout=3).read()
                break
            except (urllib.error.URLError, OSError):
                time.sleep(0.3)
        else:
            return ["（告别验证）服务没在 60 秒内就绪"]

        def post(path):
            req = urllib.request.Request(base + path, method="POST", data=b"")
            req.add_header("Origin", base)
            req.add_header("Content-Type", "text/plain;charset=UTF-8")
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read().decode())

        # a) 告别后又打卡（刷新）→ 必须活着
        post("/api/session/ping")
        g = post("/api/session/goodbye")
        if g.get("watched") is not True:
            bad.append("（告别验证）告别端点没被接受")
        time.sleep(1.0)
        post("/api/session/ping")     # 模拟刷新后重新加载的页面
        t0 = time.time()
        while time.time() - t0 < 8:
            if proc.poll() is not None:
                bad.append("（告别验证）刷新之后服务退出了——"
                           "用户每刷新一次页面就会把服务关掉")
                break
            time.sleep(0.5)

        if proc.poll() is None:
            # b) 告别后不再打卡（关闭）→ 必须退出
            post("/api/session/goodbye")
            t0 = time.time()
            while time.time() - t0 < 30 and proc.poll() is None:
                time.sleep(0.3)
            rc = proc.poll()
            if rc is None:
                bad.append("（告别验证）告别后 30 秒仍未退出，快速通道没生效")
            elif rc != 0:
                bad.append(f"（告别验证）退出码是 {rc}，应为 0")
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    return bad


def _free_port() -> int:
    """找一个空闲端口。不写死 8100：CI 上可能还跑着别的服务。"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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

            # 启动入口能跑通只说明「起得来」。这里再验一次
            # 「页面关掉之后退得掉」——那个功能静默失效时不会有任何报错。
            _c("  验证随页面退出（起服务 → 心跳 → 停心跳 → 应自行退出）")
            errs = check_session_exit(pkg)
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
