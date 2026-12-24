"""打出免安装 zip 包（Windows / macOS），用户解压即可运行。

## 包的结构

    ExQM/
      启动.bat            Windows 双击这个（start.bat 的副本）
      start.command       macOS 双击这个
      launcher.py         启服务 + 等健康检查 + 开浏览器
      启动说明.txt        给不看代码的人
      README.md  LICENSE
      VERSION             构建元数据（版本、平台、运行时指纹）
      python/             可重定位的 CPython 3.12 + 全部第三方依赖
      apps/api/app/       后端
      apps/web/dist/      前端构建产物（纯静态）
      packages/schema/    两套拆解产物 schema
      agent/              Agent 拆解手册与提示词（方式一要用）
      docs/               使用文档与设计文档
      scripts/            用户侧脚本（import_bundle.py 等）
      assets/katex/       KaTeX 的 CSS / 字体 / katex.min.js
      seed/               空目录，只有一份说明（**不再含教材纲**）
      data/               空目录，首次启动自动建库

## 为什么不带教材内容

1.1.0 起包里**不含任何教材纲或题目**。早先带过若干册课本的目录级拆解，
那批内容是受版权保护的课本内容，随包分发等于把教学内容连同分发渠道
一起送出去。现在纲要用户用自己的课本建（见 `agent/AGENTS.md`）。

依赖装在解释器自带的 `site-packages` 里，**不单独放 `deps/`**：启动链是
`start.bat → pythonw launcher.py → python -m uvicorn`，中间任何一环丢了
`PYTHONPATH`，服务就会以 `No module named uvicorn` 退出，而且因为
pythonw 没有控制台，**用户什么都看不到**，只看到浏览器没打开。放进
site-packages 就没有这个失效模式。

## 目录层级不能改

`config.py` 里 `ROOT = APP_DIR.parents[2]`，而 `APP_DIR` 是
`apps/api/app`。所以包根必须**正好**是 `apps/` 的上两级，
`apps/api/app`、`apps/web/dist`、`packages/schema` 必须原样摆放。
差一级全盘失效，症状是首页 404 或 schema 校验失败，报错完全指不到根因。

## 为什么自带 Python 而不是让用户装

用户机器上可能有 3.9（macOS 自带就是），而代码用了 PEP 604 的
`int | None` 写法，3.9 上**导入即报错**，报的是
`TypeError: unsupported operand type(s) for |`，看不出是版本问题。
自带解释器把这一类问题彻底消掉。

## 为什么 macOS 用 python-build-standalone

python.org 的 pkg 装出来的解释器**不能搬走**：`sys.prefix` 与
动态库路径指向安装位置，整个文件夹拷到别处就跑不起来。
python-build-standalone 的 `install_only` 包是可重定位的，解压即用。

## 哪些文件进包

`CODE_ROOTS` 是随包分发的代码根。`CHANGELOG.md` **刻意不在这里**：它的
内容靠 Release 正文分发（界面「检查更新」读的就是 `release.body`），
不需要随包多下一份。更新器已改成例外清单，它若进包也不会阻断升级，
所以这条纯属「少下一份」的取舍，不是硬约束。

## 平台与构建机

Windows 包必须在 Windows 上构建（嵌入式解释器是 Windows 二进制）；
macOS 包必须在 macOS 上构建。但**依赖抓取可以跨平台**：wheel 是
按目标平台标签挑的（见 `scripts/fetch_deps.py`），所以在 Windows 上
也能给 macOS 抓出全套依赖。CI 里因此可以用两个 runner 分别打包。

用法：
    python scripts/build_release.py --target win-amd64
    python scripts/build_release.py --target macos-arm64 --skip-deps
    python scripts/build_release.py --target win-amd64 --no-zip   # 只出目录

产出（`dist/` 下）：
    ExQM-1.0.1-windows-x64/              目录形态（--no-zip 时保留）
    ExQM-1.0.1-windows-x64.zip           完整包
    ExQM-1.0.1-windows-x64-code.zip      只含代码层（增量更新用）
    ExQM-1.0.1-windows-x64.manifest.json 逐文件 sha256
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
BUILD_CACHE = ROOT / "data" / "tmp" / "build-cache"

PBS_VERSION = "20261124"
PBS_PY = "3.12.16"
PBS_BASE = ("https://registry.npmmirror.com/-/binary/"
            f"python-build-standalone/{PBS_VERSION}")

TARGETS = {
    "win-amd64": {
        "asset": f"cpython-{PBS_PY}+{PBS_VERSION}-x86_64-pc-windows-msvc-install_only.tar.gz",
        "os": "windows",
        "python_rel": "python",
        "exe_rel": ("python/python.exe", "python/pythonw.exe"),
        "zip_tag": "windows-x64",
    },
    "win-arm64": {
        "asset": f"cpython-{PBS_PY}+{PBS_VERSION}-aarch64-pc-windows-msvc-install_only.tar.gz",
        "os": "windows",
        "python_rel": "python",
        "exe_rel": ("python/python.exe", "python/pythonw.exe"),
        "zip_tag": "windows-arm64",
    },
    "macos-arm64": {
        "asset": f"cpython-{PBS_PY}+{PBS_VERSION}-aarch64-apple-darwin-install_only.tar.gz",
        "os": "macos",
        "python_rel": "python",
        "exe_rel": ("python/bin/python3", "python/bin/python3.12"),
        "zip_tag": "macos-arm64",
    },
    "macos-x64": {
        "asset": f"cpython-{PBS_PY}+{PBS_VERSION}-x86_64-apple-darwin-install_only.tar.gz",
        "os": "macos",
        "python_rel": "python",
        "exe_rel": ("python/bin/python3", "python/bin/python3.12"),
        "zip_tag": "macos-x64",
    },
}

CODE_ROOTS = ("apps", "packages", "seed", "agent", "docs", "scripts")
CODE_FILES = ("launcher.py", "start.bat", "启动.bat", "start.command", "ExQM.app",
              "README.md", "LICENSE", "THIRD-PARTY-LICENSES.md", "VERSION",
              "启动说明.txt", "exqm.ico")

_SCRIPTS_FOR_USERS = (
    "import_bundle.py",
    "docx_to_bundle.py",
    "doc_to_bundle.py",
    "annotate_bundle.py",
    "word_common.py",
    "word_numbering.py",
    "omml2latex.py",
    "ole_formula.py",
    "mtef.py",
    "wmf_render.py",
    "pdf_split_pages.py",
    "attach_pages.py",
    "revsheaf_prep.py",
)

_DEV_ONLY_SCRIPTS = (
    "build_release.py", "fetch_deps.py", "fetch_wheels.py",
    "verify_package.py", "verify_updater.py", "probe_token.py",
    "pe_imports.py", "check_library.py", "check_workflow.py",
    "pdf_native_pages.py", "pdf_to_pages.py", "make_sample_paper.py",
    "seed_demo.py", "gen_katex_samples.js",
    "omml2latex_selftest.mjs", "requirements-pack.txt",
)
RUNTIME_ROOTS = ("python", "assets")

_DATA_NOTICE = "把题库数据放在这个文件夹里.txt"


def rmtree_retry(path: Path, tries: int = 6) -> None:
    """删目录，遇到占用就重试。

    Windows 上刚被浏览器/服务用过的目录（例如
    `data/tmp/browser-profile/Default/.../LOCK`）在进程退出后还会被
    句柄短暂占住，`shutil.rmtree` 直接抛 `WinError 32`。打包脚本每次
    重打都要清掉旧目录，硬删会随机失败——而失败信息完全看不出是
    「有个残留进程」，容易误以为脚本有 bug。
    """
    if not path.exists():
        return
    for i in range(tries):
        try:
            shutil.rmtree(path)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.4 * (i + 1))


def assert_manifest_updatable(files: dict) -> None:
    """清单里的每个路径都必须是更新器允许写的。

    **这是构建期的交叉校验，不能省。** 更新器的 `_safe_rel` 用否定清单
    判断可写位置；清单里出现禁区路径时 `plan()` 会把它记为「跳过」而不是
    中止，但禁区路径本就不该进清单——那说明打包把用户数据装进了包。

    判据与更新器必须来自同一处（`FORBIDDEN_ROOTS`），否则两边口径会漂。

    历史：这里原先是「白名单 + 精确文件名全集」的交叉校验，用来兜
    `exqm.ico`、`启动说明.txt` 漏加白名单的事故。改成否定清单之后，
    那类事故不可能再发生（不认识的路径不再中止更新），这条检查的职责
    收缩为「别把禁区打进包」。
    """
    sys.path.insert(0, str(ROOT / "apps" / "api"))
    from app.services.updater import FORBIDDEN_ROOTS  # noqa: PLC0415

    bad = [rel for rel in files
           if rel.split("/")[0] in FORBIDDEN_ROOTS]
    if bad:
        raise SystemExit(
            "清单里有禁止更新的路径，打包中止：\n"
            + "\n".join(f"    {b}" for b in bad[:10])
            + "\n  data/ 是用户的数据目录，任何情况下都不该进发布清单。")


def assert_code_zip_covers_manifest(manifest: Path, code_zip: Path) -> None:
    """清单里每个**代码层**文件都必须在这份代码包里。

    更新器的工作方式是：读清单 → 算出要更新的文件 → 从代码包逐个解出并
    校验 sha256。所以「清单要它、代码包没有它」等于更新必然失败，而且
    失败发生在用户机器上、报一句「安装包里缺少 X，清单与产物不一致，
    已放弃更新」——用户完全不知道该怎么办。

    这条检查对应一次真实的线上故障：`exqm.ico`、`启动.bat`、`启动说明.txt`
    由 `write_launchers()` / `copy_icon()` 生成在包内，清单把它们算成
    code 层（因为它们不在 `RUNTIME_ROOTS` 里），但 `CODE_FILES` 白名单
    没有它们，代码包只挑了白名单里的路径。三处都对，凑在一起就是断的。

    判据必须按**清单实际内容**校验，不能靠人工核对白名单——白名单是
    手写的，而清单是从磁盘扫出来的，两者只有交叉比对才能发现漏项。
    """
    data = json.loads(manifest.read_text(encoding="utf-8"))
    code_layer = [p for p, v in data["files"].items() if v.get("layer") == "code"]
    with zipfile.ZipFile(code_zip) as z:
        members = {n.split("/", 1)[1] if "/" in n else n for n in z.namelist()}
    missing = sorted(p for p in code_layer if p not in members)
    if missing:
        raise SystemExit(
            "清单里有代码层文件不在代码包里，更新会因「清单与产物不一致」失败：\n"
            + "\n".join(f"    {p}" for p in missing[:12])
            + f"\n共 {len(missing)} 项。把它们加进 CODE_FILES，或改成运行时层。")

    legacy_blocking = sorted(p for p in data["files"]
                             if p.split("/")[0] == "ExQM.app")
    if legacy_blocking:
        raise SystemExit(
            "清单里出现了 ExQM.app 子树，1.1.4 及更早的更新器会拒绝整份清单、"
            "中止升级（它的白名单没有这一项，而在线更新由用户机器上的旧代码"
            "执行）：\n"
            + "\n".join(f"    {p}" for p in legacy_blocking[:6])
            + "\n修法：write_manifest 必须跳过 ExQM.app，让它只留在完整包里。")


def assert_no_runtime_leftovers(pkg: Path) -> None:
    """确认 `data/` 里只有那个说明文件。

    这是**必须坚持的检查**，不是洁癖：开发时我用这个包跑过一次真实启动，
    服务在包里生成了 `tiku.db`、`service.log`，浏览器还在
    `data/tmp/browser-profile/` 写了一个完整的 Edge 用户配置。下次打包
    若把这些一起打进去，就等于把一个**带真实 Edge 配置文件的包**发给用户
    ——里面有 `Login Data`、`History`、`Vpn Tokens`。这个坑在源码版上
    真踩过（`git add -A` 把 9.5 MB 的 profile 加进了暂存区），所以这里
    用硬检查而不是「记得清理」。
    """
    data = pkg / "data"
    if not data.exists():
        return
    stray = [p for p in data.rglob("*")
             if p.is_file() and p.name != _DATA_NOTICE]
    if stray:
        names = ", ".join(str(p.relative_to(pkg)) for p in stray[:5])
        raise SystemExit(
            f"包内 data/ 里有残留文件，已中止打包：{names}\n"
            f"    这通常意味着用这个包跑过真实启动。清掉后重试：\n"
            f"    rmdir /s /q \"{data}\"")


def _fix_stdout_encoding() -> None:
    """让脚本在任何控制台编码下都能打印中文。

    Windows 的系统默认编码是 **cp1252**（英文版 Windows）或 cp936，
    而不是 UTF-8。此时 `print("构建…")` 直接抛

        UnicodeEncodeError: 'charmap' codec can't encode characters

    整个打包流程连第一步都走不到。开发机是 UTF-8 所以完全没暴露，
    第一次在 GitHub Actions 的 windows-latest 上跑就炸了——报错还在
    第 862 行的 `print`，看起来像脚本有 bug，实际是环境编码。

    修法：把 stdout/stderr 重新包成 UTF-8 且 `errors="replace"`。
    不能只设 `PYTHONIOENCODING`，那是外部环境的事，脚本得自己兜住。
    """
    for stream in (sys.stdout, sys.stderr):
        enc = (getattr(stream, "encoding", "") or "").lower()
        if enc in ("utf-8", "utf8"):
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass


def say(msg: str) -> None:
    print(f"  {msg}", flush=True)


def mb(n: float) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


def dir_size(p: Path) -> int:
    if not p.exists():
        return 0
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def read_version() -> str:
    """从 `apps/api/app/version.py` 读版本号。

    不在本脚本里再写一份版本号——两处版本迟早会不一致，而「包上的版本
    与代码里的版本不同」会让更新检查彻底失效。
    """
    sys.path.insert(0, str(ROOT / "apps" / "api"))
    from app.version import __version__          # noqa: PLC0415
    return __version__


def _http_get(url: str, dest: Path, timeout: int = 600) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "exqm-build/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 16)


def fetch_python(target: str, cfg: dict) -> Path:
    """下载并解开可重定位的 CPython。返回解出来的 `python/` 目录。

    缓存放在 `data/tmp/build-cache/`（gitignored）：重复构建时不必再下
    24~45 MB。缓存以资产名为键，换版本号自然失效。
    """
    cache = BUILD_CACHE / cfg["asset"].replace(".tar.gz", "")
    marker = cache / "python" / ("python.exe" if cfg["os"] == "windows" else "bin/python3")
    if marker.exists():
        say(f"Python 已在缓存里：{cache.relative_to(ROOT)}")
        return cache / "python"

    url = f"{PBS_BASE}/{urllib.parse.quote(cfg['asset'])}"
    tar = BUILD_CACHE / cfg["asset"]
    if not tar.exists():
        say(f"下载 {cfg['asset']} …")
        _http_get(url, tar)
        say(f"  {mb(tar.stat().st_size)}")
    say("解包 …")
    cache.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar) as t:
        t.extractall(cache, filter="data")
    if not marker.exists():
        raise SystemExit(f"解包后没找到 {marker}，发行版结构变了？")
    if cfg["os"] == "macos":
        for exe in ("bin/python3", "bin/python3.12", "bin/pip3"):
            p = cache / "python" / exe
            if p.exists():
                p.chmod(0o755)
    return cache / "python"


def copy_python(src: Path, pkg: Path) -> None:
    """把解释器放进包里，并裁掉运行期用不到的部分。

    体积是关键：不裁的话 Windows 包 226 MB（解释器占 142 MB），裁完约
    34 MB。裁掉的每一类都确认过运行期不需要：

    | 裁掉 | 体积 | 为什么不需要 |
    |---|---|---|
    | `*.pdb` | 82.7 MB | 调试符号，只有调试解释器自身才用 |
    | `tcl/` + tk/tcl 的 dll/dylib | 6.6 MB | 图形界面库，本项目是 Web 界面 |
    | `Lib/venv/` | 8.4 MB | 包内不再创建虚拟环境 |
    | `Lib/ensurepip/` | 1.9 MB | 包内不需要装东西 |
    | `Lib/idlelib/` | 1.1 MB | IDE |
    | `Lib/test/` | 大 | CPython 自身测试套件 |
    | `include/` `libs/*.lib` | — | 只有编译 C 扩展时用 |

    **不动 DLL/pyd**：pylopdf、pydantic-core、greenlet 之类依赖同目录的
    `.pyd`/DLL，漏拷一个就是导入即崩。所以这里只按上面几类精确删，
    不做通配兜底。

    macOS 有几项是它独有的，Windows 上不存在：

    - `bin/python`、`bin/python3`、`bin/python3.12` 在发行版里是**硬链接**
      到同一个 17.8 MB 二进制。zip 不支持硬链接，三个都会变成独立副本
      ——平白多出 36 MB。只留 `bin/python3`（launcher 认的就是它）。
    - `lib/libpython3.12.dylib` 是给嵌入场景用的共享库，可执行文件自带
      解释器主体，删掉不影响 `import`。
    - `lib/tcl*`、`lib/tk*`、`lib/itcl*`、`lib/thread*` 与 `share/` 全是
      GUI 相关。
    """
    dest = pkg / "python"
    shutil.copytree(src, dest)
    cfg_os = "windows" if (dest / "python.exe").exists() else "macos"

    for p in dest.rglob("*.pdb"):
        p.unlink(missing_ok=True)

    for name in ("include", "libs", "tcl", "Doc", "Tools", "share"):
        shutil.rmtree(dest / name, ignore_errors=True)

    if cfg_os == "windows":
        lib = dest / "Lib"
        for name in ("test", "tests", "__phello__", "idlelib", "turtledemo",
                     "tkinter", "venv", "ensurepip", "pydoc_data",
                     "lib2to3", "distutils", "site-packages"):
            shutil.rmtree(lib / name, ignore_errors=True)
        for pattern in ("DLLs/_tkinter*", "DLLs/tk*.dll", "DLLs/tcl*.dll",
                        "DLLs/*tcl*", "Lib/tkinter"):
            for p in dest.glob(pattern):
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
        for pattern in ("Lib/__phello__.py", "Lib/cgi.py", "Lib/cgitb.py",
                        "Lib/sndhdr.py", "Lib/imghdr.py", "Lib/mailcap.py",
                        "Lib/nntplib.py", "Lib/telnetlib.py", "Lib/uu.py",
                        "Lib/xdrlib.py", "Lib/sunau.py", "Lib/aifc.py",
                        "Lib/audioop.py", "Lib/crypt.py", "Lib/pipes.py",
                        "Lib/ossaudiodev.py", "Lib/nis.py", "Lib/spwd.py"):
            (dest / pattern).unlink(missing_ok=True)
    else:
        libdir = dest / "lib"
        for name in ("python", "python3.12", "python3.12-config"):
            (dest / "bin" / name).unlink(missing_ok=True)
        for name in ("2to3", "2to3-3.12", "idle3", "idle3.12",
                     "pip", "pip3", "pip3.12", "pydoc3", "pydoc3.12"):
            (dest / "bin" / name).unlink(missing_ok=True)
        (libdir / "libpython3.12.dylib").unlink(missing_ok=True)
        for p in list(libdir.glob("libtcl*")) + list(libdir.glob("libtk*")):
            p.unlink(missing_ok=True)
        for name in ("tcl9", "tcl9.0", "tk9.0", "itcl4.3.8", "thread3.0.6",
                     "pkgconfig"):
            shutil.rmtree(libdir / name, ignore_errors=True)

        pydir = libdir / "python3.12"
        for name in ("test", "tests", "__phello__", "idlelib", "turtledemo",
                     "tkinter", "ensurepip", "pydoc_data", "lib2to3",
                     "distutils", "venv"):
            shutil.rmtree(pydir / name, ignore_errors=True)
        for name in ("__phello__.py", "cgi.py", "cgitb.py", "sndhdr.py",
                     "imghdr.py", "mailcap.py", "nntplib.py", "telnetlib.py",
                     "uu.py", "xdrlib.py", "sunau.py", "aifc.py",
                     "audioop.py", "crypt.py", "pipes.py", "ossaudiodev.py",
                     "nis.py", "spwd.py"):
            (pydir / name).unlink(missing_ok=True)

    say(f"解释器 {mb(dir_size(dest))}（已裁掉调试符号与 GUI 用不到的部分）")


def _site_packages_dir(python_dir: Path, os_kind: str) -> Path:
    """解释器自带的 site-packages 在哪。

    两个平台的布局不同，**不能用一套猜**：

        Windows(python-build-standalone)  python/Lib/site-packages
        macOS(python-build-standalone)    python/lib/python3.12/site-packages

    依赖装进这里而不是单放 `deps/` 再靠 PYTHONPATH 指过去，是因为
    `start.bat` 用 pythonw 拉起 launcher、launcher 再起 uvicorn 子进程，
    中间任何一环丢了环境变量，服务就会以 `No module named uvicorn`
    退出——**而且没有任何窗口显示这个错误**，用户只看到浏览器没打开。
    放进 site-packages 就没有这个失效模式。
    """
    if os_kind == "windows":
        return python_dir / "Lib" / "site-packages"
    cands = sorted(python_dir.glob("lib/python3.*/site-packages"))
    if not cands:
        raise SystemExit(
            f"在 {python_dir} 下找不到 site-packages，发行版结构变了？")
    return cands[0]


def copy_deps(target: str, pkg: Path, skip: bool) -> None:
    """第三方依赖。用 `scripts/fetch_deps.py` 按目标平台抓 wheel。"""
    cfg = TARGETS[target]
    dest = _site_packages_dir(pkg / "python", cfg["os"])
    if skip:
        cand = ROOT / "data" / "tmp" / f"deps-{_deps_slug(target)}"
        if not cand.exists():
            raise SystemExit(
                f"--skip-deps 但本地没有依赖缓存：{cand}\n"
                f"    先不带 --skip-deps 跑一次，或手工执行：\n"
                f"    python scripts/fetch_deps.py --target {target} "
                f"--dest {cand}")
        shutil.copytree(cand, dest, dirs_exist_ok=True)
        say(f"依赖复用缓存 {cand.name}：{mb(dir_size(cand))}")
        return

    say(f"抓取 {target} 依赖（阿里云镜像）…")
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "fetch_deps.py"),
         "--target", target, "--dest", str(dest)],
        capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        for line in (r.stderr or r.stdout).strip().splitlines()[-12:]:
            say(f"  {line}")
        raise SystemExit("依赖抓取失败")
    say(f"依赖 {mb(dir_size(dest))}")


def _deps_slug(target: str) -> str:
    return {"win-amd64": "win", "win-arm64": "winarm",
            "macos-arm64": "mac", "macos-x64": "macx"}.get(target, "x")


def copy_app(pkg: Path) -> None:
    """后端代码 + 前端 dist + schema + seed + Agent 手册/文档/用户脚本。

    **层级不能改**，原因见模块文档。

    这里是一条**逐项白名单**，不是 `copytree(仓库根)`。白名单的代价是
    「新增目录时容易忘记加」，1.0.x 就漏了 `agent/`、`docs/`、`scripts/`：
    包能正常起服务，界面上的「方式一：本地 Agent 拆解」却指向一个不存在的
    文件。所以 `verify_layout()` 里对这几项各有一条存在性检查，漏了会在
    打包时就失败。
    """
    ign = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")
    shutil.copytree(ROOT / "apps" / "api" / "app", pkg / "apps" / "api" / "app", ignore=ign)
    dist = ROOT / "apps" / "web" / "dist"
    if not (dist / "index.html").exists():
        raise SystemExit(
            "apps/web/dist 不存在或为空。先构建前端：\n"
            "    cd apps/web && pnpm install && pnpm build")
    shutil.copytree(dist, pkg / "apps" / "web" / "dist")
    shutil.copytree(ROOT / "packages" / "schema", pkg / "packages" / "schema")

    if (ROOT / "seed").exists():
        shutil.copytree(ROOT / "seed", pkg / "seed")

    agent_src = ROOT / "agent"
    if not (agent_src / "AGENTS.md").is_file():
        raise SystemExit(
            f"缺少 {agent_src / 'AGENTS.md'}。包内「方式一：本地 Agent 拆解」"
            f"要读这份手册，缺了它就是一条走不通的路。")
    shutil.copytree(agent_src, pkg / "agent", ignore=ign)

    docs_src = ROOT / "docs"
    if docs_src.is_dir():
        shutil.copytree(docs_src, pkg / "docs")

    scripts_dest = pkg / "scripts"
    scripts_dest.mkdir(parents=True, exist_ok=True)
    for name in _SCRIPTS_FOR_USERS:
        src = ROOT / "scripts" / name
        if not src.is_file():
            raise SystemExit(f"缺少用户侧脚本 {src}，包内工作流会断")
        shutil.copy2(src, scripts_dest / name)
    assert_script_deps_complete(pkg)

    total = sum(dir_size(pkg / d) for d in
                ("apps", "packages", "seed", "agent", "docs", "scripts"))
    say(f"应用代码 {mb(total)}")


def _script_local_imports(path: Path) -> set[str]:
    """扫出一个脚本 import 的**同目录模块**名（不含第三方与标准库）。"""
    text = path.read_text(encoding="utf-8", errors="replace")
    found: set[str] = set()
    for m in re.finditer(r"^\s*(?:from\s+([A-Za-z_]\w*)\s+import|import\s+([A-Za-z_]\w*))",
                         text, re.M):
        name = m.group(1) or m.group(2)
        if (path.parent / f"{name}.py").is_file():
            found.add(f"{name}.py")
    return found


def assert_script_deps_complete(pkg: Path) -> None:
    """校验包内用户脚本的**同目录依赖闭包**完整。

    白名单是手写的，漏一个模块时打包与自检都会「通过」，但用户在包里跑
    `scripts/docx_to_bundle.py` 会当场 `ModuleNotFoundError`——而这正是
    手册让他跑的第一步。这类坏法在开发机上永远暴露不出来，因为开发机上
    所有模块都在。

    所以这里按 import 关系求传递闭包，缺任何一个就让构建失败。
    """
    scripts = pkg / "scripts"
    missing: list[str] = []
    seen: set[str] = set()
    stack = [n for n in _SCRIPTS_FOR_USERS if n.endswith(".py")]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        target = scripts / name
        if not target.is_file():
            missing.append(name)
            continue
        stack.extend(_script_local_imports(target))
    if missing:
        raise SystemExit(
            "包内脚本依赖不完整，用户按手册跑第一步就会报 ModuleNotFoundError：\n"
            + "\n".join(f"  缺 scripts/{m}" for m in sorted(set(missing)))
            + "\n把缺失的模块加进 _SCRIPTS_FOR_USERS。")


def copy_katex(pkg: Path) -> None:
    """KaTeX 的 CSS + 字体 + katex.min.js。

    PDF 导出要把 `katex.min.js` 内联进打印视图，还需要 CSS 与 woff2 字体。
    这些原本只在 `apps/web/node_modules/katex/dist`（75 MB 的 node_modules），
    运行期不该带上整个 node_modules，所以只挑这几样。

    **缺了不报错**：公式会静默退化成 `$x^2$` 纯文本，最难发现的那种坏法。
    所以下面逐项校验，缺一个就让构建失败。
    """
    src = ROOT / "apps" / "web" / "node_modules" / "katex" / "dist"
    if not (src / "katex.min.css").exists():
        raise SystemExit("找不到 katex dist，先 `cd apps/web && pnpm install`")
    dest = pkg / "assets" / "katex"
    (dest / "fonts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(src / "katex.min.css", dest / "katex.min.css")
    js = src / "katex.min.js"
    if not js.exists():
        raise SystemExit(f"缺少 {js}，打印视图公式会退化为纯文本")
    shutil.copy2(js, dest / "katex.min.js")
    n = 0
    for f in (src / "fonts").iterdir():
        if f.suffix == ".woff2":
            shutil.copy2(f, dest / "fonts" / f.name)
            n += 1
    if n == 0:
        raise SystemExit("KaTeX 字体一个都没找到，PDF 里公式会缺字")
    say(f"KaTeX：CSS + JS + {n} 个 woff2，共 {mb(dir_size(dest))}")


START_TXT = """ExQM —— 题库与组卷系统
============================================================

怎么用
------
1. 把整个文件夹解压到任意位置（路径里可以有中文和空格）。
   建议放在固定位置，因为题库就存在这个文件夹里。
2. {launch}
3. 浏览器会自动打开 http://localhost:8100 。
   没自动打开就手动在浏览器里输入这个地址。

不需要安装 Python、Node.js 或任何浏览器。全部已打包在这个文件夹内。
第一次启动会自动创建空题库（data/{db}），可以开始导入资料。

数据在哪
--------
data/{db}      题库数据库
data/library/    题图与原件
data/inbox/      拆解产物投递目录

这几样都在本文件夹内，**备份就是把整个 data/ 目录拷走**。
换电脑时把整个文件夹拷过去即可，题库跟着走。

在电脑之间搬题库
----------------
方式一（推荐，合并）：在来源机「资料库」页点「导出到文件」，
把生成的 JSON 拷到目标机的 data/inbox/，再在目标机「资料库」页
点「校验并导入」。同题会自动去重，只补来源。

方式二（替换）：停服务后把来源机的整个 data/ 目录覆盖过来。
这会把目标机原有题库整个替换掉，适合换机或备份恢复。

更新
----
打开界面 → 设置 → 版本与更新 → 检查更新。
只替换变化的文件（一次通常几百 KB 到 1 MB），不会动 data/ 里的题库。
装好新文件后需要**关闭程序再重新双击启动**才生效。

只用本机
--------
服务只监听 127.0.0.1，别的电脑的浏览器打不开——这是设计如此。
系统没有账号密码，题库和 API Key 都在本机，不对网络开放。

PDF 导出
--------
点「下载 PDF」即可。本包没有内置浏览器内核，导出时会自动借用系统
已装的 Edge（Windows 10/11 自带）或 Chrome，效果一样。若机器上确实
没有这两个浏览器，改用页面里的「打印视图」再按 Ctrl+P 另存为 PDF。

常见问题
--------
* 端口被占：关掉占用的程序，或设环境变量 TIKU_PORT=8200 再启动。
* 想重置题库：停服务，删除 data/{db}，重启后自动重建空库。
* 杀毒软件报警：自带 Python 启动服务时常被误报，属正常现象。
* 启动日志：data/service.log，浏览器没自动打开时先看这里。

**分享这个文件夹之前请注意**
----------------------------
正常情况下浏览器会用你自己的配置打开界面，不会在包里写东西。
但如果启动时走了兜底路径（日志里出现「已用独立配置打开」），
包里会出现 data/tmp/browser-profile/ —— 那是**一份完整的浏览器
用户目录**，含浏览记录、Cookie、保存的密码。

把自己的文件夹发给别人之前，确认没有这个目录：

    Windows:  dir /s data\\tmp\\browser-profile
    macOS:    ls -la data/tmp/browser-profile

有就先删掉。只分享 data/ 里的题库与 data/library/ 的题图更稳妥。
"""


def write_launchers(pkg: Path, target: str, version: str) -> None:
    """写启动脚本与说明。

    两个平台的脚本都只拉起 `launcher.py` 就返回，**不做任何轮询**。
    早期版本在 .bat 里循环探测端口，每轮都要调一次 powershell.exe，
    屏幕上一连闪几十个窗口；现在等待、健康检查、开浏览器全在
    launcher.py 里做。

    **启动脚本必须用 `scripts/pack/<平台>/` 里的那份，不能复用仓库根目录
    的**：源码版的 `start.bat` 指向 `.venv\\Scripts\\pythonw.exe`，
    而包里没有 `.venv`——照搬的直接后果是双击后弹一句「找不到 Python
    运行环境」然后停在 pause 上，服务永远起不来。这个坑真踩过。
    """
    cfg = TARGETS[target]
    shutil.copy2(ROOT / "launcher.py", pkg / "launcher.py")

    if cfg["os"] == "windows":
        src = ROOT / "scripts" / "pack" / "windows" / "start.bat"
        if not src.exists():
            raise SystemExit(f"缺少 {src}")
        text = src.read_text(encoding="utf-8").replace("\r\n", "\n")
        (pkg / "start.bat").write_text(text, encoding="utf-8", newline="\r\n")
        (pkg / "启动.bat").write_text(text, encoding="utf-8", newline="\r\n")
        (pkg / "启动说明.txt").write_text(
            START_TXT.format(launch="双击「启动.bat」。", db="tiku.db"),
            encoding="utf-8", newline="\r\n")
    else:
        src = ROOT / "scripts" / "pack" / "macos" / "start.command"
        if not src.exists():
            raise SystemExit(f"缺少 {src}")
        text = src.read_text(encoding="utf-8").replace("\r\n", "\n")
        cmd = pkg / "start.command"
        cmd.write_text(text, encoding="utf-8", newline="\n")
        cmd.chmod(0o755)
        write_macos_bundle(pkg, text, version)
        (pkg / "启动说明.txt").write_text(
            START_TXT.format(launch="双击「ExQM.app」。"
                                    "首次若提示「无法验证开发者」，"
                                    "右键 → 打开 一次即可。",
                             db="tiku.db"),
            encoding="utf-8", newline="\n")
    say("启动脚本与说明已写入")


_APP_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" \
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key><string>ExQM</string>
    <key>CFBundleIdentifier</key><string>local.exqm.launcher</string>
    <key>CFBundleName</key><string>ExQM</string>
    <key>CFBundleDisplayName</key><string>ExQM</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>{version}</string>
    <key>CFBundleVersion</key><string>{version}</string>
    <key>LSMinimumSystemVersion</key><string>11.0</string>
    <key>LSUIElement</key><true/>
    <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
"""


def write_macos_bundle(pkg: Path, script: str, version: str) -> None:
    """生成 `ExQM.app`，作为 macOS 的双击入口。

    为什么不能直接双击 `start.command`：那会在 Terminal 里开一个窗口，
    而且**窗口不会自己关**。Terminal 的「shell 退出时关闭」设置对
    `.command` 不可靠——实测把 `shellExitAction` 设成 1 后窗口依旧留着，
    而用 AppleScript 去关窗口需要用户在「隐私与安全性 → 自动化」里授权，
    没授权时静默失败，用户看到的是「双击了几次就有几个终端」。

    `.app` 里的可执行文件是 `LSUIElement` 的哑进程：由
    LaunchServices 直接启动，**不经过 Terminal，因此不产生任何窗口**。
    它只做一件事——`exec` 真正的 `start.command`。实测同样一份脚本，
    从 `.app` 启动时 Terminal 窗口数为 0，从 `.command` 启动时为 1。

    `LSUIElement=true` 让它在 Dock 里不出现图标：这个入口只负责把服务
    拉起来，拉起后自己就退出了，留一个 Dock 图标反而让人以为程序还开着。

    脚本内容不是复制而是 `exec` 调用：`start.command` 仍保留在包内，
    是**唯一的一份逻辑**。两份各写一遍必然漂移，而排障时用户被要求
    手动跑 `start.command` 的那条路必须与双击完全等价。
    """
    app = pkg / "ExQM.app"
    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True, exist_ok=True)
    (app / "Contents" / "Info.plist").write_text(
        _APP_PLIST.format(version=_plist_version(version)),
        encoding="utf-8", newline="\n")
    stub = macos / "ExQM"
    stub.write_text(
        "#!/bin/bash\n"
        'HERE=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/../../.." && pwd -P)\n'
        'exec "$HERE/start.command" "$@"\n',
        encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    say("已生成 ExQM.app（双击入口，不产生终端窗口）")


def _plist_version(version: str) -> str:
    """把版本号转成 Info.plist 能接受的点分数字。

    `CFBundleShortVersionString` 只接受数字与点，写成 `1.1.4-beta` 这类
    带后缀的值会让 LaunchServices 拒绝加载整个 .app——表现是双击毫无反应，
    而且不报任何错。这里只留前三段数字，其余丢弃。
    """
    parts = [p for p in str(version).split(".") if p.isdigit()][:3]
    return ".".join(parts) if parts else "1.0.0"


def _build_stamp() -> tuple[str, str]:
    """确定性的 `(build_id, built_at)`，避免同一份源码两次构建产物不同。

    原实现用 `time.strftime("%Y%m%d%H%M%S")` 当 build_id，`built_at` 也是
    当前时间——它们进入 VERSION 与 manifest，同一份源码在不同时刻打出的包
    字节必然不同，无法核对「发布包就是从这份提交构建的」。

    取值顺序：
    1. 设了 `SOURCE_DATE_EPOCH` 就用它（可复现构建的标准约定）；
    2. 否则用 git HEAD 的提交时刻；build_id 取提交短哈希（工作区脏则加
       `-dirty`，提示构建并非来自干净提交）；
    3. 都不存在时回退到 Unix epoch 的固定时间，仍然确定。
    """
    epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    stamp = time.gmtime(int(epoch)) if epoch.isdigit() else None
    if stamp is None:
        try:
            out = subprocess.check_output(
                ["git", "-C", str(ROOT), "show", "-s", "--format=%ct", "HEAD"],
                text=True, stderr=subprocess.DEVNULL).strip()
            if out.isdigit():
                stamp = time.gmtime(int(out))
        except (OSError, subprocess.SubprocessError):
            pass
    if stamp is None:
        stamp = time.gmtime(0)
    built_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", stamp)

    build_id = ""
    try:
        build_id = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD"],
            text=True, stderr=subprocess.DEVNULL).strip()
        status = subprocess.check_output(
            ["git", "-C", str(ROOT), "status", "--porcelain"],
            text=True, stderr=subprocess.DEVNULL).strip()
        if build_id and status:
            build_id += "-dirty"
    except (OSError, subprocess.SubprocessError):
        build_id = ""
    return build_id or time.strftime("%Y%m%d%H%M%S", stamp), built_at


def write_meta(pkg: Path, target: str, version: str, build_id: str,
               built_at: str) -> None:
    """写 VERSION（构建元数据）与空的 data/。

    VERSION 里的 `runtime` 是**运行时指纹**：解释器与依赖层的整体 hash。
    在线更新靠它判断「这次更新要不要下完整包」——指纹相同就只下代码包。
    它必须只覆盖 python/ deps/ assets/ 三处，否则改一行代码就会让指纹
    变化，增量更新立刻退化成全量。
    """
    runtime_hash = hashlib.sha256()
    for root in RUNTIME_ROOTS:
        d = pkg / root
        if not d.exists():
            continue
        for f in sorted(d.rglob("*")):
            if f.is_file():
                runtime_hash.update(f.relative_to(pkg).as_posix().encode())
                runtime_hash.update(str(f.stat().st_size).encode())

    meta = {
        "version": version,
        "platform": TARGETS[target]["zip_tag"],
        "python": PBS_PY,
        "built_at": built_at,
        "build_id": build_id,
        "runtime": runtime_hash.hexdigest()[:16],
    }
    (pkg / "VERSION").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    data = pkg / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / _DATA_NOTICE).write_text(
        "这个文件夹存放你的题库与题图，第一次启动时会自动初始化。\n"
        "备份题库 = 把整个 data 文件夹拷走。\n"
        "升级程序时不会动这里的任何内容。\n",
        encoding="utf-8")

    for name in ("README.md", "LICENSE", "THIRD-PARTY-LICENSES.md"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, pkg / name)
    say(f"VERSION 已写入（runtime={meta['runtime']}）")


def copy_icon(pkg: Path) -> None:
    ico = ROOT / "exqm.ico"
    if ico.exists():
        shutil.copy2(ico, pkg / "exqm.ico")


def _verify_files_present(pkg: Path, target: str) -> bool:
    """跨平台构建时的替代自检：确认依赖文件按目标平台的形态落地了。

    不能执行，但能查「抓的是不是正确平台的二进制」，这对 catch
    「把 win_amd64 的 wheel 装进了 macOS 包」这类错误是有效的：

    - Windows：`*.pyd` / `*.dll`
    - macOS：`*.so` / `*.dylib`，且**不能有** `*.pyd`（那是 Windows 的）
    """
    cfg = TARGETS[target]
    sp = _site_packages_dir(pkg / "python", cfg["os"])
    need = ["fastapi", "uvicorn", "sqlalchemy", "pydantic", "jsonschema",
            "httpx", "bleach", "multipart", "pylopdf"]
    missing = [n for n in need if not (sp / n).exists() and not
               list(sp.glob(f"{n}*"))]
    if missing:
        say(f"!! 依赖缺失：{', '.join(missing)}")
        return False

    if cfg["os"] == "windows":
        pyd = list(sp.rglob("*.pyd"))
        if not pyd:
            say("!! 没找到任何 .pyd，依赖可能抓成了错误的平台")
            return False
        say(f"依赖形态检查通过（{len(pyd)} 个 .pyd）")
    else:
        so = list(sp.rglob("*.so")) + list(sp.rglob("*.dylib"))
        pyd = list(sp.rglob("*.pyd"))
        if not so:
            say("!! 没找到任何 .so/.dylib，依赖可能抓成了错误的平台")
            return False
        if pyd:
            say(f"!! 发现 {len(pyd)} 个 .pyd（Windows 扩展），平台混了："
                f"{pyd[0].name}")
            return False
        say(f"依赖形态检查通过（{len(so)} 个 .so/.dylib，无 .pyd）")
    return True


def verify(pkg: Path, target: str) -> bool:
    """打完包后自检：用**包内解释器**导入全部运行期依赖。

    这是唯一能发现「装进去了但用不起来」的检查——例如 DLL 没拷全、
    wheel 抓了错误平台的版本。只看文件存不存在完全不够。

    **只能在目标平台上执行。** macOS 的 Mach-O 二进制在 Windows 上是
    `WinError 193: 不是有效的 Win32 应用程序`，反之亦然。所以跨平台构建
    （在 Windows 上打 macOS 包）时这一步会跳过并明确报告——不静默通过，
    否则「自检通过」会变成一句假话。CI 里每个平台各跑一次完整自检。
    """
    cfg = TARGETS[target]
    py = pkg / cfg["exe_rel"][0]
    if not py.exists():
        say(f"!! 包里没有解释器：{py}")
        return False

    host_os = "windows" if os.name == "nt" else (
        "macos" if sys.platform == "darwin" else "linux")
    if host_os != cfg["os"]:
        say(f"跳过运行期自检：目标平台是 {cfg['os']}，构建机是 {host_os}。"
            f"跨平台无法执行目标平台的二进制。")
        say("  （依赖 wheel 的平台标签已由 fetch_deps.py 按目标平台校验；"
            "完整自检由 CI 在目标平台的 runner 上执行。）")
        return _verify_files_present(pkg, target)

    code = (
        "import sys;"
        "import fastapi, starlette, uvicorn, sqlalchemy, pydantic,"
        "jsonschema, httpx, bleach, multipart;"
        "import pylopdf;"
        "import app.main;"
        "from app.config import BUNDLED_KATEX;"
        "from app.services import katex_assets, math_render, pdf_engine;"
        "from app.version import __version__, platform_tag;"
        "assert (BUNDLED_KATEX/'katex.min.css').is_file(), 'katex css 缺失';"
        "assert (BUNDLED_KATEX/'katex.min.js').is_file(), 'katex js 缺失';"
        "assert math_render.katex_inline_script(), 'katex 内联脚本为空';"
        "assert katex_assets.katex_css_for_pdf(), 'katex css 文本为空';"
        "assert pdf_engine.engine_name() == 'pylopdf', 'PDF 引擎不是 pylopdf';"
        "assert pdf_engine.is_available(), 'pylopdf 导入失败';"
        "print('OK', __version__, platform_tag(), sys.version.split()[0])"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(pkg), str(pkg / "apps" / "api")])
    env["TIKU_DATA_DIR"] = str(BUILD_CACHE / "_verify-data")
    env["TIKU_ASSETS_DIR"] = str(pkg / "assets")
    env.pop("PYTHONHOME", None)
    env["PYTHONIOENCODING"] = "utf-8"
    shutil.rmtree(env["TIKU_DATA_DIR"], ignore_errors=True)

    r = subprocess.run([str(py), "-c", code], capture_output=True,
                       text=True, errors="replace", env=env, timeout=100,
                       cwd=str(pkg))
    shutil.rmtree(env["TIKU_DATA_DIR"], ignore_errors=True)
    if r.returncode != 0:
        say("!! 自检失败：")
        for line in (r.stderr or r.stdout).strip().splitlines()[-12:]:
            say(f"   {line}")
        return False
    say(f"自检通过：{r.stdout.strip()}")
    return True


def verify_layout(pkg: Path) -> bool:
    """目录层级检查。

    `config.ROOT = APP_DIR.parents[2]` 一旦算错，症状是首页 404 或
    schema 校验失败，报错完全指不到根因。所以这里把四个关键位置逐个查。
    """
    need = [
        "apps/api/app/config.py",
        "apps/web/dist/index.html",
        "packages/schema/question-bundle.schema.json",
        "assets/katex/katex.min.css",
        "launcher.py",
        "VERSION",
        "agent/AGENTS.md",
        "agent/prompts",
        "docs",
        "scripts/import_bundle.py",
    ]
    missing = [p for p in need if not (pkg / p).exists()]
    if missing:
        say(f"!! 包结构不完整，缺少：{', '.join(missing)}")
        return False

    leaked = [n for n in _DEV_ONLY_SCRIPTS if (pkg / "scripts" / n).exists()]
    if leaked:
        say(f"!! 包里混进了开发工具：{', '.join(leaked)}")
        return False

    manual = pkg / "agent" / "AGENTS.md"
    if manual.is_file():
        text = manual.read_text(encoding="utf-8")
        start = text.find("### 免安装包")
        end = text.find("### 源码仓库")
        if start < 0:
            say("!! agent/AGENTS.md 缺少「免安装包」一节：包内用户会照着错的命令做")
            return False
        section = text[start:end if end > start else len(text)]
        if ".venv" in section:
            say("!! agent/AGENTS.md 的「免安装包」一节里出现了 .venv，"
                "而包内不存在该虚拟环境")
            return False

    say("包结构检查通过")
    return True


_ZIP_EXEC = ("start.command", "python/bin/python3", "python/bin/python3.12",
             "bin/python3", "ExQM.app/Contents/MacOS/ExQM")


def _zip_mode(rel: str) -> int:
    """这个成员在 zip 里应记的 unix 权限位。"""
    if rel in _ZIP_EXEC or rel.endswith("/bin/python3"):
        return 0o100755
    return 0o100644


def make_zip(pkg: Path, out: Path, only: tuple[str, ...] | None = None) -> None:
    """打 zip。`only` 给定时只打这些顶层路径（用于代码包）。

    zip 内保留一层 `ExQM/` 顶层目录：用户解压时不会把几千个文件
    散到自己选的目录里，而是得到一个自包含的文件夹。

    `__pycache__` / `*.pyc` 一律跳过：它们是本机构建时产生的缓存，
    进包只会让包变大、并让「同一个版本的包」在两台机器上内容不同。

    权限位用 `_zip_mode()` 显式写，**不继承构建机上的文件属性**：
    构建机是 Windows 时 python3 根本没有 unix 权限位可继承，打出来的
    包在 macOS 上解压就是 0644，双击直接失败。
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        roots = [pkg / name for name in only] if only else [pkg]
        for root in roots:
            if root.is_file():
                _add_file(z, root, f"{pkg.name}/{root.name}")
                continue
            if not root.exists():
                continue
            for f in sorted(root.rglob("*")):
                if not f.is_file():
                    continue
                rel = f.relative_to(pkg).as_posix()
                if "__pycache__" in rel or rel.endswith(".pyc"):
                    continue
                _add_file(z, f, f"{pkg.name}/{rel}")
    if out.exists():
        out.unlink()
    tmp.replace(out)


def _add_file(z: zipfile.ZipFile, path: Path, arcname: str) -> None:
    """写入一个成员，并强制指定 unix 权限位（create_system=3）。

    用流式写入而不是 `writestr(info, path.read_bytes())`：包里最大的
    单个文件是 18 MB 的解释器，一次性读进内存没有必要。
    """
    info = zipfile.ZipInfo.from_file(path, arcname)
    info.create_system = 3
    info.external_attr = _zip_mode(arcname.split("/", 1)[-1]) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    with open(path, "rb") as src, z.open(info, "w") as dst:
        shutil.copyfileobj(src, dst, 1 << 20)


REMOVED_FILES = (
    "seed/catalog-人教版数学七年级上册2024.json",
    "seed/catalog-人教版数学七年级下册2025.json",
    "seed/catalog-人教版数学九年级上册2026.json",
    "seed/catalog-人教版数学八年级上册2025.json",
    "seed/catalog-人教版数学八年级下册2026.json",
)


def write_manifest(pkg: Path, target: str, version: str,
                   zip_path: Path, code_zip: Path) -> Path:
    """逐文件 sha256 清单。更新器靠它决定下哪个包、替换哪些文件。

    `layer` 字段必须与 `apps/api/app/services/updater.py` 的
    `RUNTIME_ROOTS` 一致，否则更新器算出的「要不要下完整包」会与
    清单的划分脱节。

    ## 为什么 `.app` 子树不进清单

    `ExQM.app` 是 1.1.5 新加的 macOS 双击入口，但 **1.1.4 及更早版本的
    更新器白名单里没有它**。而在线更新是由**用户机器上已安装的那份旧代码**
    执行的——`plan()` 会对清单里每个文件调 `_safe_rel()`，一遇到
    `ExQM.app/Contents/Info.plist` 就抛
    「清单试图改动不允许更新的位置」并**中止整个升级**。

    这不是「少更新两个文件」，而是 macOS 用户完全升不上来：连可以替换的
    代码层也不会被处理。实测 1.1.4 → 1.1.5 的 macOS 清单被拒 2 项，
    正是这两条。

    所以 `.app` 只放进完整包，不进清单与代码包：
    - **已装 1.1.4 的用户**照旧双击 `start.command` 启动，更新后一切正常
      （实测 1.1.4 的 macOS 包里根本没有 `ExQM.app`，不存在「旧入口被删」);
    - 想要不弹终端窗口的新入口，重新下载一次完整包即可。

    代价是 `.app` 的后续修改（例如改 stub）不会走增量更新，只能靠整包。
    这个取舍是有意的：可升级 > 入口形式统一。等所有用户都装上 1.1.5
    之后再考虑把它纳入清单。
    """
    files = {}
    for f in sorted(pkg.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(pkg).as_posix()
        if rel.startswith("data/"):
            continue
        if "__pycache__" in rel or rel.endswith(".pyc"):
            continue
        if rel.split("/")[0] == "ExQM.app":
            continue
        first = rel.split("/")[0]
        layer = "runtime" if first in RUNTIME_ROOTS else "code"
        h = hashlib.sha256()
        with open(f, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                h.update(chunk)
        files[rel] = {"sha256": h.hexdigest(), "size": f.stat().st_size,
                      "layer": layer}

    assert_manifest_updatable(files)

    meta = json.loads((pkg / "VERSION").read_text(encoding="utf-8"))

    removed = [p for p in REMOVED_FILES if p not in files]
    for rel in removed:
        parts = rel.replace("\\", "/").split("/")
        if len(parts) < 2 or parts[0] in ("data", "python", "assets"):
            raise SystemExit(
                f"REMOVED_FILES 里有不该删的路径：{rel}。"
                f"只允许删除代码层目录（apps/packages/agent/docs/scripts/seed）"
                f"内的文件，绝不碰 data/ 与运行时层。")

    manifest = {
        "version": version,
        "platform": meta["platform"],
        "runtime": meta["runtime"],
        "built_at": meta["built_at"],
        "files": files,
        "removed": sorted(removed),
        "zip": zip_path.name,
        "zip_size": zip_path.stat().st_size,
        "code_zip": code_zip.name,
        "code_zip_size": code_zip.stat().st_size,
    }
    out = pkg.parent / f"{pkg.name}.manifest.json"
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    return out


def build(target: str, *, skip_deps: bool, keep_dir: bool,
          no_zip: bool = False) -> int:
    cfg = TARGETS[target]
    version = read_version()
    build_id, built_at = _build_stamp()
    bag_name = f"ExQM-{version}-{cfg['zip_tag']}"
    pkg = DIST / bag_name

    print(f"构建 {bag_name}\n  目标 {target} · Python {PBS_PY}\n")
    rmtree_retry(pkg)
    pkg.mkdir(parents=True)
    DIST.mkdir(parents=True, exist_ok=True)

    print("[1/7] 解释器")
    copy_python(fetch_python(target, cfg), pkg)

    print("[2/7] 依赖")
    copy_deps(target, pkg, skip_deps)

    print("[3/7] 应用代码与前端")
    copy_app(pkg)

    print("[4/7] KaTeX 资源")
    copy_katex(pkg)

    print("[5/7] 启动脚本与元数据")
    write_launchers(pkg, target, version)
    copy_icon(pkg)
    write_meta(pkg, target, version, build_id, built_at)

    print("[6/7] 自检")
    assert_no_runtime_leftovers(pkg)
    ok = verify_layout(pkg) and verify(pkg, target)

    if no_zip:
        print(f"\n目录：{pkg}")
        say(f"自检 {'通过' if ok else '失败'}")
        return 0 if ok else 1

    print("[7/7] 打包")
    zip_path = DIST / f"{bag_name}.zip"
    code_zip = DIST / f"{bag_name}-code.zip"
    make_zip(pkg, zip_path)
    make_zip(pkg, code_zip, only=CODE_ROOTS + CODE_FILES)
    manifest = write_manifest(pkg, target, version, zip_path, code_zip)
    assert_code_zip_covers_manifest(manifest, code_zip)
    if not keep_dir:
        rmtree_retry(pkg)

    total = zip_path.stat().st_size
    print(f"\n完成：{zip_path.name}")
    say(f"完整包   {mb(total)}")
    say(f"代码包   {mb(code_zip.stat().st_size)}（增量更新用）")
    say(f"清单     {manifest.name}")
    if not keep_dir:
        say("中间目录已清理（加 --keep-dir 可保留）")
    say(f"自检 {'通过' if ok else '失败'}")
    return 0 if ok else 1


def main() -> int:
    _fix_stdout_encoding()
    ap = argparse.ArgumentParser(description="打 ExQM 免安装包")
    ap.add_argument("--target", required=True, choices=sorted(TARGETS))
    ap.add_argument("--skip-deps", action="store_true",
                    help="复用本地依赖缓存（慢网络时用）")
    ap.add_argument("--no-zip", action="store_true",
                    help="只生成目录，不打 zip（调试用）")
    ap.add_argument("--keep-dir", action="store_true",
                    help="打完保留中间目录")
    args = ap.parse_args()
    return build(args.target, skip_deps=args.skip_deps,
                 keep_dir=args.keep_dir or args.no_zip, no_zip=args.no_zip)


if __name__ == "__main__":
    sys.exit(main())
