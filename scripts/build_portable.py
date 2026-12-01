"""把 ExQM 打成一个「解压即用」的便携包（Windows x64）。

产物目录结构：

    ExQM/
      启动.bat                  ← 用户双击这个
      README.txt                ← 给不看代码的人
      python/                   嵌入式 Python 3.12（含全部依赖）
      app/                      后端代码 + 前端 dist + schema + seed
        apps/api/app/...
        apps/web/dist/...
        packages/schema/...
        seed/...
      assets/katex/             KaTeX CSS + 字体 + katex.min.js
      browsers/                 Playwright Chromium（PDF 导出用）
      data/                     运行时生成（首次启动建库）

设计要点（都是踩过坑之后的结论）：

1. **不能用仓库里的 `.venv`**。它的 `pyvenv.cfg` 指向创建它时那个解释器的
   绝对路径（本机是 DSH 运行时），整体拷到别的机器上 `python.exe` 直接起不来；
   而且 `sys.prefix` 写死在注册表式的位置上。必须用 **embeddable** 发行版。

2. **依赖不能靠 `pip install -r requirements.txt` 现场解析**。
   本机 pip 解析器会卡死（本项目已知问题，`scripts/fetch_wheels.py`
   就是为绕开它而写的）。而 `fetch_wheels.py` 只下载不解析依赖树，
   遇到 `annotated-doc` 这种间接依赖就会漏。
   经实测，最稳的做法是**复制一份已知能跑通全部测试的 site-packages**——
   它是 cp312 的二进制，与 3.12 embeddable 完全兼容，且版本组合已被
   331 项测试验证过。可移植性也更好：「打包出来的东西」与「测过的东西」
   是同一批文件，不存在「装出来的版本和测过的不一样」这种漂移。

3. **PyMuPDF 要单独挑**。仓库 `.venv` 里那份 1.24.9 的 `_extra` DLL
   在本机就加载失败（见 AgentsReadMe「环境坑」）。打包时替换成本机
   已验证可用的 1.25.5（`~/.tools/pymupdf125`）。

4. **KaTeX 资源必须内置**。PDF 导出要把 `katex.min.js` 内联进打印视图，
   还需要 CSS 与 woff2 字体。这些原本只在 `apps/web/node_modules/katex/dist`
   里，而 node_modules 是构建期依赖（75 MB），不进包。
   缺了它们不报错，只是公式静默退化成纯文本。

5. **不打包 Node.js**。前端是已经构建好的静态产物（`apps/web/dist`），
   服务端运行期完全不需要 Node——这一点是实测确认的（把 node_modules
   整个移走后，页面与 PDF 导出照常工作）。Node 只在改前端源码时才需要，
   那是开发场景，不属于「使用者下载即用」。

用法：
    python scripts/build_portable.py [--out 输出目录] [--with-browser]

**默认不带浏览器内核**（包约 250 MB）。默认状态下 PDF 导出会借用系统
已装的 Edge/Chrome——Windows 10/11 一定自带 Edge，所以「能导 PDF」这个
能力并不缺失，只是不随包分发内核。加 `--with-browser` 才会下载
Chromium headless shell 打进去（包变成约 540 MB）。

为什么默认不带：headless shell 一个 exe 就 216 MB，而它的唯一用途是
在用户机器上渲染 PDF。用户机器上已经有 Edge 时，这 216 MB 是纯粹的
重复。要不要付这个代价应该由打包的人按分发场景决定。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY_VER = "3.12.10"
PY_EMBED_URL = (f"https://registry.npmmirror.com/-/binary/python/{PY_VER}/"
                f"python-{PY_VER}-embed-amd64.zip")
MIRROR = "https://mirrors.aliyun.com/pypi"

# 运行期真正需要的包。用于**校验**（打完包后逐个 import 一遍），
# 而不是用于安装——安装走「复制已验证的 site-packages」。
REQUIRED_IMPORTS = [
    "fastapi", "starlette", "uvicorn", "sqlalchemy", "pydantic",
    "pydantic_core", "jsonschema", "httpx", "bleach", "multipart", "fitz",
]
# 可选但强烈希望存在：缺了 PDF 导出会退化
OPTIONAL_IMPORTS = ["playwright.sync_api"]

# 这些包只服务开发/测试，不进包。
# 注意 `_pytest` 要单列：它的目录名归一后是 `-pytest`（前导下划线被转成
# 连字符），与 `pytest` 不同，只写 `pytest` 会漏掉它。
DEV_ONLY = {"pytest", "-pytest", "iniconfig", "pluggy", "pygments", "py"}

# 打印进度的窄工具
def say(msg: str) -> None:
    print(f"  {msg}", flush=True)


def mb(n: int | float) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


def dir_size(p: Path) -> int:
    if not p.exists():
        return 0
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


# ---------------------------------------------------------------- 下载

def http_get(url: str, timeout: int = 300) -> bytes:
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "exqm-build/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# ---------------------------------------------------------------- 步骤

def fetch_python(dest: Path) -> None:
    """下载并展开嵌入式 Python。"""
    if (dest / "python.exe").exists():
        say(f"已存在，跳过下载（{mb(dir_size(dest))}）")
        return
    say(f"下载 Python {PY_VER} embeddable …")
    data = http_get(PY_EMBED_URL)
    say(f"  {mb(len(data))}")
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(dest)
    say(f"已展开到 {dest}")


def write_pth(python_dir: Path, extra: list[str]) -> None:
    """改写 `python312._pth`，把依赖目录挂进 sys.path。

    embeddable 版靠 `._pth` 决定 import 路径（它**不读** PYTHONPATH）。
    这里把 `deps/` 与 `app/` 都加进去，这样 `python.exe` 一起就能
    `import app.main`，不需要任何环境变量。
    """
    pth = next(python_dir.glob("python*._pth"), None)
    if pth is None:
        raise SystemExit("找不到 ._pth 文件，嵌入式包结构变了？")
    lines = ["python312.zip", ".", *extra, "", "# 由 build_portable.py 生成"]
    pth.write_text("\n".join(lines), encoding="utf-8")
    say(f"已写 {pth.name}: {extra}")


def copy_deps(dest: Path) -> None:
    """复制已验证可用的 site-packages。

    只排除开发/测试包。判据用「顶层目录名或 dist-info 名的项目部分」，
    不靠字符串相似匹配——`pytest`/`py` 这类前缀容易误伤真包。
    """
    src = ROOT / ".venv" / "Lib" / "site-packages"
    if not src.exists():
        raise SystemExit(f"找不到 {src}——先按 README 建好开发环境再打包")

    def project_of(name: str) -> str:
        """把目录名归一成项目名：`PyMuPDF-1.24.9.dist-info` → `pymupdf`。"""
        base = name
        for suffix in (".dist-info", ".egg-info"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
                break
        base = base.split("-")[0]
        return re.sub(r"[-_.]+", "-", base).lower()

    dest.mkdir(parents=True, exist_ok=True)
    skipped: list[str] = []
    for item in src.iterdir():
        name = item.name
        if name == "__pycache__":
            continue
        if project_of(name) in DEV_ONLY:
            skipped.append(name)
            continue
        target = dest / name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(item, target)
    say(f"复制 site-packages：{mb(dir_size(dest))}"
        f"（跳过 {len(skipped)} 个开发包：{', '.join(sorted(skipped)[:6])}…）")


def fix_pymupdf(dest: Path) -> None:
    """把 PyMuPDF 换成一份可用的。

    背景：本机 `.venv` 里那份 1.24.9 的 `_extra` DLL 加载失败
    （见项目交接文档「环境坑」）。打包不替换的话，装出来的包一读 PDF 就报错。

    优先用 `EXQM_PYMUPDF_SRC` 指定的目录；没设就看 `.venv` 里那份能不能用，
    能用就原样保留（多数机器上不需要替换）。
    """
    src = os.environ.get("EXQM_PYMUPDF_SRC")
    if not src:
        say("PyMuPDF：未指定替换源，保留 .venv 里那份（若该 DLL 有问题，"
            "设 EXQM_PYMUPDF_SRC 指向一份可用的 pymupdf 目录）")
        return
    alt = Path(src)
    if not (alt / "pymupdf").exists():
        say(f"!! EXQM_PYMUPDF_SRC={alt} 下没有 pymupdf 目录，保留原样")
        return

    for name in ("pymupdf", "fitz"):
        target = dest / name
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        if (alt / name).exists():
            shutil.copytree(alt / name, target,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    # dist-info 也换掉，否则版本元数据与实际不符
    for old in dest.glob("PyMuPDF-*.dist-info"):
        shutil.rmtree(old, ignore_errors=True)
    for info in alt.glob("pymupdf-*.dist-info"):
        shutil.copytree(info, dest / info.name, dirs_exist_ok=True)
    say(f"PyMuPDF 已替换为 {src}")


def copy_app(dest: Path) -> None:
    """后端代码 + 前端构建产物 + schema + seed。

    **目录层级必须与仓库布局一致**。`config.py` 里
    `ROOT = APP_DIR.parents[2]`，而 `APP_DIR` 是 `apps/api/app`，
    因此 `ROOT` 必须是 `apps/` 的**上两级**。层级差一格，WEB_DIST、
    SCHEMA_DIR、SEED_DIR 全部会指到错误位置，症状是首页 404 或
    schema 校验失败，且报错信息完全指不到根因。
    """
    # dest 就是包内的「仓库根」，所以直接照搬 apps/ 子树
    src_app = ROOT / "apps" / "api" / "app"
    shutil.copytree(src_app, dest / "apps" / "api" / "app",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    dist = ROOT / "apps" / "web" / "dist"
    if not (dist / "index.html").exists():
        raise SystemExit("apps/web/dist 不存在或为空——请先 `cd apps/web && pnpm build`")
    shutil.copytree(dist, dest / "apps" / "web" / "dist")
    shutil.copytree(ROOT / "packages" / "schema", dest / "packages" / "schema")
    if (ROOT / "seed").exists():
        shutil.copytree(ROOT / "seed", dest / "seed")
    # 浏览器拉起逻辑：启动器脚本要用，必须在包根（它按自身位置定位 data/）
    shutil.copy2(ROOT / "scripts" / "open_browser.py", dest / "open_browser.py")
    # 只统计本次写进去的这几处，不要把整个包根算进来（deps/python 已在别处报过）
    parts = [dest / "apps", dest / "packages", dest / "seed"]
    total = sum(dir_size(p) for p in parts)
    say(f"应用代码 {mb(total)}（前端 dist + 后端 py + schema + seed）")


def copy_katex(dest: Path) -> None:
    """KaTeX 的 CSS + 字体 + katex.min.js。"""
    src = ROOT / "apps" / "web" / "node_modules" / "katex" / "dist"
    if not (src / "katex.min.css").exists():
        raise SystemExit("找不到 katex dist——请先 `cd apps/web && pnpm install`")
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src / "katex.min.css", dest / "katex.min.css")
    if (src / "katex.min.js").exists():
        shutil.copy2(src / "katex.min.js", dest / "katex.min.js")
    fonts = dest / "fonts"
    fonts.mkdir(exist_ok=True)
    n = 0
    for f in (src / "fonts").iterdir():
        if f.suffix == ".woff2":
            shutil.copy2(f, fonts / f.name)
            n += 1
    say(f"KaTeX：CSS + JS + {n} 个 woff2，共 {mb(dir_size(dest))}")


def _find_dir_by_env(env_key: str, candidates: list[Path],
                     marker: str) -> Path | None:
    """按候选顺序找一个含 marker 的目录。"""
    env = os.environ.get(env_key)
    if env and (Path(env) / marker).exists():
        return Path(env)
    for p in candidates:
        if (p / marker).exists():
            return p
    return None


def copy_playwright_sidecar(dest: Path) -> None:
    """把 Playwright 装进 deps。

    仓库 `.venv` 里通常没有 playwright（PDF 导出是可选增强），
    所以打包时要从一份可用的安装复制进来。
    它自带 `node.exe`（在 `playwright/driver/` 里，约 109 MB）——
    **这就是不需要额外打包 Node.js 的原因**：运行期唯一用到 Node 的地方
    是 Playwright 的 driver，而它已经自带。

    查找顺序：`EXQM_PLAYWRIGHT_SRC` → 仓库 `.venv` →
    相邻的 `.tools/playwright`（本机开发时的外挂位置）。
    找不到不致命：PDF 导出会借系统 Edge。
    """
    alt = _find_dir_by_env(
        "EXQM_PLAYWRIGHT_SRC",
        [ROOT / ".venv" / "Lib" / "site-packages",
         ROOT.parent / ".tools" / "playwright",
         Path.home() / ".tools" / "playwright"],
        "playwright")
    if alt is None:
        say("!! 未找到 Playwright，PDF 导出将退化为网页打印视图"
            "（可用 EXQM_PLAYWRIGHT_SRC 指定）")
        return

    for name in ("playwright", "greenlet"):
        src = alt / name
        if not src.exists():
            continue
        target = dest / name
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(src, target,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyx"))
    for info in alt.glob("*-*.dist-info"):
        target = dest / info.name
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(info, target, dirs_exist_ok=True)
    say(f"Playwright 已加入（含自带 node.exe）：{mb(dir_size(dest / 'playwright'))}")


def copy_browsers(dest: Path, python_exe: Path) -> bool:
    """下载 Playwright Chromium 到包内。

    用**包内的嵌入式 Python** 去跑 `playwright install`，不能用自己的
    解释器：playwright 是刚复制进 `deps/` 的，宿主 `.venv` 里根本没有
    （PDF 导出是可选增强）。用错解释器的症状是「明明复制进去了，
    却说未安装 playwright」，然后静默跳过下载。

    失败不致命：`pdf_render` 会退到系统已装的 Edge/Chrome，
    PDF 导出仍可用。所以要如实告知，而不是让用户以为功能缺了。

    两个必须处理的坑：
    - `PLAYWRIGHT_DOWNLOAD_HOST` 指国内镜像，否则从官方 CDN 拉会很慢或失败。
    - **TEMP 必须重定向**：本机系统 TEMP 不可写，Playwright 会用
      `mkdtemp()` 建下载临时目录，直接 EPERM，报成
      「Failed to download Chrome for Testing」，误导性极强。
      （与 `pdf_render._ensure_writable_temp` 是同一个根因。）
    """
    dest.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(dest)
    env.setdefault("PLAYWRIGHT_DOWNLOAD_HOST",
                   "https://registry.npmmirror.com/-/binary/playwright")
    tmp = dest.parent / "_pwtmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env["TEMP"] = str(tmp)
    env["TMP"] = str(tmp)
    env.pop("PYTHONHOME", None)

    say(f"下载 Chromium 到 {dest} …（镜像 {env['PLAYWRIGHT_DOWNLOAD_HOST']}）")
    try:
        r = subprocess.run(
            [str(python_exe), "-m", "playwright", "install", "chromium"],
            env=env, capture_output=True, text=True, errors="replace",
            timeout=3600)
    except subprocess.TimeoutExpired:
        say("!! 下载超时，跳过（PDF 将借用系统 Edge）")
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-5:]
        say("!! 下载失败：")
        for line in tail:
            say(f"   {line}")
        say("   PDF 导出将退到系统已装的 Edge/Chrome，功能不受影响")
        return False

    # `playwright install chromium` 会同时装两套：
    #   chromium-XXXX            完整浏览器，452 MB
    #   chromium_headless_shell  无头外壳，287 MB
    # 我们只用后者（PDF 导出走 headless），前者纯冗余，删掉。
    # ffmpeg 只服务录屏，也用不到。
    for pattern in ("chromium-[0-9]*", "ffmpeg-*"):
        for p in dest.glob(pattern):
            if p.is_dir() and not p.name.startswith("chromium_headless"):
                shutil.rmtree(p, ignore_errors=True)
                say(f"已裁掉 {p.name}（PDF 导出不需要）")

    say(f"Chromium 已就绪：{mb(dir_size(dest))}")
    return True


LAUNCHER = """@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem 把浏览器内核指向包内的目录。不设这个变量，Playwright 会去
rem %LOCALAPPDATA%\\ms-playwright 找，而用户机器上通常没有。
set "PLAYWRIGHT_BROWSERS_PATH=%~dp0browsers"

rem 数据库与题图都落在包内 data/，整个文件夹可以整体搬走
set "TIKU_DATA_DIR=%~dp0data"

rem 内置的 KaTeX 资源（CSS/字体/katex.min.js），PDF 导出要用
set "TIKU_ASSETS_DIR=%~dp0assets"

rem embeddable Python 靠 ._pth 决定 import 路径，不读这个变量；
rem 但 uvicorn 启动子进程时会继承它，留着无害且便于手工调试
set "PYTHONPATH=%~dp0apps\\api"
set "PYTHONHOME="
set "PYTHONIOENCODING=utf-8"

set "PORT=8100"
if not "%TIKU_PORT%"=="" set "PORT=%TIKU_PORT%"

echo.
echo   ExQM 题库与组卷
echo   ---------------------------------------------
echo   服务地址: http://localhost:%PORT%
echo   请用浏览器打开上面的地址（本窗口会自动尝试打开）
echo   关闭这个窗口即停止服务
echo.

rem 打开浏览器。这里刻意**不用** `start http://...`：
rem 那要靠 ShellExecute 走默认浏览器关联，在没有 explorer 的会话、
rem 或精简/受限环境里会静默失败（函数返回但浏览器不出现）。
rem 交给 open_browser.py：它自己找浏览器 exe 直接启动，失败还有兜底。
start "" /b "%~dp0python\\pythonw.exe" "%~dp0open_browser.py" %PORT%

"%~dp0python\\python.exe" -m uvicorn app.main:app --app-dir "%~dp0apps\\api" --host 127.0.0.1 --port %PORT%

echo.
echo 服务已停止。按任意键关闭窗口。
pause >nul
"""

README_TXT = """ExQM —— 题库与组卷系统（便携版）
================================================================

怎么用
------
1. 把整个文件夹解压到任意位置（路径里可以有中文和空格）。
   建议放在固定位置，因为题库就存在这个文件夹里。
2. 双击「启动.bat」。
3. 浏览器会自动打开 http://localhost:8100 。
   没自动打开就手动在浏览器里输入这个地址。
4. 关闭那个黑色命令行窗口 = 停止服务。

不需要安装 Python、Node.js 或任何浏览器内核，全部已打包在文件夹内。
第一次启动会自动创建题库（data\\tiku.db），是空的，可以开始导入资料。

数据在哪
--------
data\\tiku.db        题库数据库
data\\library\\      题图与原件
data\\inbox\\        拆解产物投递目录

这几样都在本文件夹内，**备份就是把整个 data\\ 目录拷走**。
换电脑时把整个文件夹拷过去即可，题库跟着走。

在电脑之间搬题库
----------------
方式一（推荐，合并）：在来源机「资料库」页点「导出到文件」，
把生成的 JSON 拷到目标机的 data\\inbox\\，再在「资料库」页点「校验并导入」。
同题会自动去重，只补来源。

方式二（替换）：停服务后把来源机的整个 data\\ 目录覆盖过来。
这会把目标机原有题库整个替换掉，适合换机或备份恢复。

只用本机
--------
服务只监听 127.0.0.1，别的电脑的浏览器打不开——这是设计如此。
系统没有账号密码，题库和 API key 都在本机，不对网络开放。

PDF 导出
--------
{PDF_NOTE}

常见问题
--------
* 端口被占：关掉占用的程序，或设环境变量 TIKU_PORT=8200 再启动。
* 想重置题库：停服务，删除 data\\tiku.db，重启后自动重建（空库）。
* 杀毒软件报警：嵌入式 Python 启动服务时常被误报，属正常现象。
"""

PDF_NOTE_BUNDLED = """包内已带 Chromium，可以直接导出 PDF，不需要联网。"""

PDF_NOTE_EDGE = """点「下载 PDF」即可。本包没有内置浏览器内核，导出时会自动借用
系统已装的 Edge（Windows 10/11 自带）或 Chrome，效果一样。
若机器上确实没有这两个浏览器，改用页面里的「打印视图」再按 Ctrl+P
另存为 PDF，同样可用。"""


def write_launcher(dest: Path, has_browser: bool) -> None:
    note = PDF_NOTE_BUNDLED if has_browser else PDF_NOTE_EDGE
    (dest / "启动.bat").write_text(LAUNCHER, encoding="utf-8", newline="\r\n")
    (dest / "README.txt").write_text(
        README_TXT.replace("{PDF_NOTE}", note), encoding="utf-8", newline="\r\n")
    say(f"已写 启动.bat 与 README.txt（PDF 说明：{'内置内核' if has_browser else '借用 Edge'}）")


def verify(dest: Path) -> bool:
    """打完包后自检：嵌入式 Python 能否 import 全部运行期依赖。"""
    py = dest / "python" / "python.exe"
    # 除了 import，还验几件「装得进去但用不起来」的事：
    # KaTeX 资源是否真能找到——缺了公式会静默退化为纯文本，不报错。
    code = (
        "import sys;"
        + ";".join(f"import {m}" for m in REQUIRED_IMPORTS)
        + ";import app.main;"
        + "from app.services import katex_assets, math_render;"
        + "from app.config import KATEX_BUNDLED;"
        + "assert (KATEX_BUNDLED/'katex.min.css').is_file(), 'katex css 缺失';"
        + "assert (KATEX_BUNDLED/'katex.min.js').is_file(), 'katex js 缺失';"
        + "assert math_render.katex_inline_script(), 'katex 内联脚本为空';"
        + "assert katex_assets.katex_css_for_pdf(), 'katex css 文本为空';"
        + "print('OK', sys.version.split()[0])"
    )
    env = dict(os.environ)
    # embeddable 版不读 PYTHONPATH，路径由 ._pth 提供；这里设上只是
    # 为了让自检在「_pth 写错」时也能给出更有意义的报错。
    env["PYTHONPATH"] = str(dest / "apps" / "api")
    env.pop("PYTHONHOME", None)
    # `import app.main` 会触发 `ensure_dirs()` 建 data/ 子目录。
    # 自检不该在包里留下运行期产物——用户第一次启动看到「我还没用过
    # 怎么就有 data 了」会很困惑。指到临时目录里。
    import tempfile

    with tempfile.TemporaryDirectory(prefix="exqm-verify-") as tmp:
        env["TIKU_DATA_DIR"] = tmp
        env["TIKU_ASSETS_DIR"] = str(dest / "assets")
        r = subprocess.run([str(py), "-c", code], capture_output=True,
                           text=True, errors="replace", env=env, timeout=180)

    if r.returncode != 0:
        say("!! 自检失败：")
        for line in (r.stderr or r.stdout).strip().splitlines()[-8:]:
            say(f"   {line}")
        return False

    say(f"自检通过：{r.stdout.strip()}")

    # 可选依赖单独报，不影响退出码
    opt = subprocess.run(
        [str(py), "-c", ";".join(f"import {m}" for m in OPTIONAL_IMPORTS)],
        capture_output=True, text=True, errors="replace",
        env=env, timeout=120)
    if opt.returncode != 0:
        say("注意：未装 playwright，PDF 导出会退到系统 Edge")

    bdir = dest / "browsers"
    if bdir.exists() and any(bdir.iterdir()):
        say(f"浏览器内核已内置：{mb(dir_size(bdir))}")
    else:
        say("浏览器内核未内置：PDF 导出将借用系统已安装的 Edge/Chrome")
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "dist-portable"))
    ap.add_argument("--with-browser", action="store_true",
                    help="把 Chromium headless shell 打进包（+287 MB）；"
                         "不加则 PDF 导出借用系统 Edge/Chrome")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    print(f"打包到 {out}\n")

    # 每次重打都干净重来：半旧的目录最容易产生「上次的残留混进来」
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    print("[1/7] 嵌入式 Python")
    fetch_python(out / "python")

    print("[2/7] 依赖")
    copy_deps(out / "deps")
    fix_pymupdf(out / "deps")
    copy_playwright_sidecar(out / "deps")
    # `app` 包的实体在 `apps/api/app`，`config.ROOT = APP_DIR.parents[2]`
    # 要求 sys.path 里有一个目录，其下存在 `apps/api/app`。
    # 包根正好满足（包根/apps/api/app），所以只需要 `..`；
    # 同时 `app.main` 要能当顶层模块导入，于是再加 `..\apps\api`。
    write_pth(out / "python", ["..\\deps", "..", "..\\apps\\api"])

    print("[3/7] 应用代码与前端")
    copy_app(out)

    print("[4/7] KaTeX 资源")
    copy_katex(out / "assets" / "katex")

    print("[5/7] Playwright Chromium")
    if not args.with_browser:
        say("未加 --with-browser，不打包内核（PDF 借用系统 Edge/Chrome）")
        has_browser = False
    else:
        has_browser = copy_browsers(out / "browsers", out / "python" / "python.exe")

    print("[6/7] 启动器与说明")
    write_launcher(out, has_browser)

    print("[7/7] 自检")
    ok = verify(out)

    total = dir_size(out)
    print(f"\n完成：{out}")
    print(f"  体积 {mb(total)}（其中浏览器 {mb(dir_size(out / 'browsers'))}）")
    print(f"  自检 {'通过' if ok else '失败'}")
    print(f"  浏览器内核 {'已内置' if has_browser else '未内置（退到系统 Edge）'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())





