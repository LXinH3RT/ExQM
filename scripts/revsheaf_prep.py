"""用本机已装的 RevSheaf 做拆解前处理（可选，没有则跳过）。

## 为什么需要前处理

ExQM 自己读 Word 的方式有两条已知短板，都不是 bug，是能力边界：

- `.doc`（Word 97-2003）靠自写 CFB 解析，切题与公式质量都低于 `.docx` 链路；
- MathType 的 OLE 公式只能反推 MTEF，个别结构会解错（见 `mtef.py` 的说明）。

RevSheaf 自带完整的 LibreOffice 引擎，能把这三件事做得更稳：

1. `.doc` → `.docx`（之后走成熟的 docx 链路）；
2. 所有 OLE 公式 → Word 原生 OMML（之后由 `omml2latex` 转，结构比 MTEF 稳）；
3. `.docx` → PDF（这是 ExQM 自己完全做不到的一步，见下）。

第 3 步还有一层价值：产出 PDF 之后可以接 `pdf_split_pages.py` 出整页图，
让「待审核」页能对照原卷——此前 `.docx` 来源没有原卷图。

## 这里只调用，不集成

RevSheaf 是独立的桌面程序（约 200 MB，含引擎与 Python 运行时）。
本项目**不随包分发、不复制、不修改**它，只做到：

    找到它 → 用它的解释器跑它的 backend/main.py → 拿走产物

没装就完全不介入，原有流程一行不改。找不到时提醒用户「装了能更好」，
但不把它做成硬依赖：题库的核心功能与它无关。

## 探测顺序

1. 环境变量 `REVSHEAF_HOME`（用户可手动指定，最先采纳）；
2. 各平台的常见安装位置；
3. 就绪判据是**同时存在** `runtime` 里的 Python 与 `engine` 里的 `dsoffice`——
   只看到目录不算数，装到一半或残留目录都会让后续调用以奇怪的方式失败。

## 调用安全性

所有调用都带超时、失败即放弃。前处理是**增益步骤**：
它失败时继续走原流程，绝不因为「转换没成功」而让整份卷子拆不出来。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

DEFAULT_TIMEOUT = 200

PDF_EXPORT_TIMEOUT = 200

BINARY_WINDOWS = ("dsoffice.exe",)
BINARY_MACOS = ("dsoffice",)


class RevSheaf:
    """一个可用的 RevSheaf 安装。

    [home] 是安装根目录；[python] 是它自带的解释器；[backend] 是它的后端入口；
    [engine] 是 LibreOffice 引擎目录。
    """

    def __init__(self, home: Path, python: Path, backend: Path, engine: Path):
        self.home = home
        self.python = python
        self.backend = backend
        self.engine = engine

    def __repr__(self) -> str:
        return "RevSheaf(%s)" % self.home

    def call(self, command: str, payload: dict,
             timeout: int = DEFAULT_TIMEOUT) -> dict:
        """执行一条命令，返回它的 `data`。

        失败统一抛 [RevSheafError]——调用方只关心「成没成」，
        具体的 stderr 细节塞进异常消息里，便于用户排查。

        **工作目录设为源文件所在目录。** RevSheaf 内部用
        `tempfile.mkdtemp()` 建中间目录，而 `%TEMP%` 不可写时它会静默
        回退到**当前工作目录**——那样中间产物会撒进本项目根目录
        （实测撒出过 `revsheaf-layout-xxx/` 空目录）。把 cwd 挪到源文件
        旁边，回退就落在用户自己的素材目录里，不影响代码库。
        """
        entry = self.backend / "main.py"
        if not entry.is_file():
            raise RevSheafError("后端入口不存在：%s" % entry)

        workdir = Path(payload.get("_cwd") or Path.cwd())
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["REVSHEAF_ENGINE"] = str(self.engine)
        clean = {k: v for k, v in payload.items() if not k.startswith("_")}
        done = _run_in_group(
            [str(self.python), str(entry), command,
             json.dumps(clean, ensure_ascii=False)],
            timeout=timeout, env=env, cwd=str(workdir), command=command,
        )

        for line in (done.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "ok" not in event:
                continue
            if event["ok"]:
                return event.get("data") or {}
            error = event.get("error") or {}
            raise RevSheafError(
                "%s 失败：%s" % (command, error.get("message") or "未知原因")
            )
        stderr = (done.stderr or "").strip().splitlines()
        raise RevSheafError(
            "%s 没有返回结果（退出码 %s）%s"
            % (command, done.returncode,
               ("：" + stderr[-1]) if stderr else "")
        )


class RevSheafError(RuntimeError):
    """RevSheaf 调用失败。调用方应当降级到原流程，而不是中止拆解。"""


def _run_in_group(argv: list[str], timeout: int, env: dict, cwd: str,
                  command: str) -> subprocess.CompletedProcess:
    r"""在**独立进程组**里跑子进程，超时时杀掉整棵进程树。

    ## 为什么必须这样

    RevSheaf 后端（`main.py`）自己会再拉起引擎 `dsoffice`，形成三层：

        ExQM  →  python.exe（后端）  →  dsoffice.exe（引擎）

    `subprocess.run(timeout=...)` 超时时只会 kill **直接子进程**，也就是
    中间那层 python.exe。孙进程 dsoffice 不在同一个进程组里，于是变成
    孤儿继续空转，占着内存和文件句柄。

    RevSheaf 自己有一段 `_terminate()`，用 `taskkill /F /T /PID` 连整棵树
    一起收，写得很对——但它的前提是**它能被执行到**。它的引擎超时是
    `TIMEOUT_FLOOR_SECONDS = 180` 秒起（按文件体积最多到 900 秒），而外层
    只等 100 秒。外层先超时、先杀掉后端进程，`_terminate()` 永远等不到
    那个 180 秒，孤儿就成了必然结果。

    **外层超时必须短于内层**这条约束反过来用：既然外层先超时，外层就得
    自己负责把整棵树收干净，不能指望内层。

    ## 做法

    两个平台各用原生机制把子进程放进**独立进程组**，超时后按组杀：

    - Windows：`CREATE_NEW_PROCESS_GROUP` + `taskkill /F /T /PID`；
    - POSIX：`start_new_session=True` + `os.killpg`。

    与「按进程名杀 dsoffice」相比，按组杀是安全的：组里只有这一棵树的
    进程，不会碰到用户自己开着的 Word、LibreOffice 或别的程序。
    """
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": env,
        "cwd": cwd,
        "encoding": "utf-8",
        "errors": "replace",
        "text": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    else:
        kwargs["start_new_session"] = True

    try:
        process = subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        raise RevSheafError("启动失败：%s" % exc) from None

    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        raise RevSheafError(
            "%s 超时（%d 秒）" % (command, timeout)) from None
    except BaseException:
        _kill_tree(process)
        raise

    return subprocess.CompletedProcess(
        argv, process.returncode, stdout, stderr)


def _kill_tree(process: "subprocess.Popen") -> None:
    r"""杀掉子进程所在**整个进程组**，不只直接子进程。

    先按组杀，再兜底杀一次自己这个句柄——组杀偶尔会因为进程已经退出而
    报错，那时 `kill()` 是个无副作用的保险。
    """
    pid = process.pid
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
        )
    else:
        try:
            os.killpg(os.getpgid(pid), 15)
            time.sleep(0.3)
            os.killpg(os.getpgid(pid), 9)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.communicate(timeout=10)
    except Exception:
        pass


def _python_of(home: Path) -> Path | None:
    """安装目录里解释器的位置，两个平台不同。"""
    candidates = [
        home / "runtime" / "python.exe",
        home / "runtime" / "bin" / "python3",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def _engine_of(home: Path) -> Path | None:
    """引擎目录：里面必须有 dsoffice，光有目录不算。"""
    engine = home / "engine"
    for name in BINARY_WINDOWS + BINARY_MACOS:
        candidate = engine / "bin" / name
        if candidate.is_file():
            return engine
    for name in BINARY_MACOS:
        candidate = engine / "program" / name
        if candidate.is_file():
            return engine
    return None


def _candidate_homes() -> list[Path]:
    """按优先级列出可能的安装目录。

    `REVSHEAF_HOME` 一旦设置就**只认它**，不再去扫其他位置。
    否则用户想「临时关掉前处理」时把变量指向一个空目录，却仍被别处的
    安装命中，会以为这个开关不起作用。
    """
    override = os.environ.get("REVSHEAF_HOME")
    if override:
        return [Path(override)]

    out: list[Path] = []
    here = Path.home()
    out.extend([
        here / "revsheaf",
        Path("/Applications/RevSheaf.app/Contents/Resources"),
        here / "Applications" / "RevSheaf.app" / "Contents" / "Resources",
    ])

    for letter in ("C", "D", "E"):
        drive = Path("%s:/" % letter)
        if not drive.is_dir():
            continue
        out.append(drive / "revsheaf")
        out.append(drive / "Program Files" / "RevSheaf")
        out.append(drive / "Program Files (x86)" / "RevSheaf")

    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            out.append(Path(local) / "RevSheaf")
            out.append(Path(local) / "Programs" / "RevSheaf")

    return out


def find() -> RevSheaf | None:
    """找一份可用的 RevSheaf；没有就返回 None（正常情况，不报错）。"""
    seen: set[str] = set()
    for home in _candidate_homes():
        key = str(home).lower()
        if key in seen:
            continue
        seen.add(key)
        if not home.is_dir():
            continue
        python = _python_of(home)
        engine = _engine_of(home)
        if python is None or engine is None:
            continue
        backend = home / "runtime" / "backend"
        if not (backend / "main.py").is_file():
            continue
        return RevSheaf(home, python, backend, engine)
    return None


def is_available() -> bool:
    return find() is not None


def describe(sheaf: RevSheaf | None = None) -> str:
    """给用户看的一句话说明，用于在流程开始时提示走的是哪条路。"""
    target = sheaf or find()
    if target is None:
        return "未检测到 RevSheaf，按原有流程处理"
    return "检测到 RevSheaf（%s），先做前处理" % target.home


def _working_copy(source: Path, workdir: Path) -> Path:
    """把源文件复制到 workdir 再返回副本路径。

    **这是必需的一步，不是稳妥起见。** RevSheaf 的 `formula_convert` 会把
    结果**就地写回输入文件**（`output_directory` 参数为兼容旧调用方保留，
    但已不生效；见其 `run()` 文档）。若直接把用户的原件交过去，OLE 公式就
    被换成 OMML 了——原文件不可复原，而用户的素材可能只有这一份。

    另一个理由是 `target="omml"` 分支**不创建任何备份**（只有转 LaTeX 那
    条会留 `.原始.docx`）。所以保护原件只能由调用方负责。

    副本名带 `-work` 后缀，避免与用户的同名文件混淆；多次调用时按编号递增。
    """
    workdir.mkdir(parents=True, exist_ok=True)
    stem = source.stem
    suffix = source.suffix
    candidate = workdir / (stem + "-work" + suffix)
    index = 2
    while candidate.exists():
        candidate = workdir / ("%s-work(%d)%s" % (stem, index, suffix))
        index += 1
    try:
        shutil.copy2(source, candidate)
    except OSError as exc:
        raise RevSheafError("无法创建工作副本：%s" % exc) from exc
    return candidate


def prepare(source: Path, workdir: Path,
            sheaf: RevSheaf | None = None, log=None) -> Path:
    """把一份 Word 文档前处理成可拆解的 `.docx`，并尽量附上 PDF。

    三步按需执行，每一步失败都不影响后续：

    1. 不是 `.docx` 就先转成 `.docx`（`.doc` 走这一步）；
    2. 把 OLE 公式换成原生 OMML（只对 `.docx` 有效，没有 OLE 公式则跳过）；
    3. 转出 PDF，供 `pdf_split_pages.py` 出原卷图。

    [workdir] 用来放中间产物；返回最终应当交给拆解层的文件。
    返回的 Path 与原文件同名同后缀时，说明什么都没做。
    """
    target = sheaf or find()
    if target is None:
        return source

    def note(message: str) -> None:
        if log is not None:
            log(message)

    source = Path(source)
    workdir.mkdir(parents=True, exist_ok=True)
    current = source

    if source.suffix.lower() != ".docx":
        try:
            data = target.call("document_convert", {
                "inputs": [str(source)],
                "target_format": "docx",
                "output_directory": str(workdir),
                "_cwd": str(workdir),
            })
            produced = _first_output(data)
            if produced is not None:
                current = produced
                note("%s → docx" % source.suffix.lower())
        except RevSheafError as exc:
            note("doc → docx 未成功，继续用原文件：%s" % exc)

    if current.suffix.lower() == ".docx":
        working = current
        if current == source:
            working = _working_copy(current, workdir)
        try:
            data = target.call("formula_convert", {
                "inputs": [str(working)],
                "target": "omml",
            })
            produced = _first_output(data)
            if produced is not None:
                damaged = _damaged_count(produced)
                if damaged == 0:
                    current = produced
                    note("OLE 公式 → OMML（%s 处）" % _converted(data))
                else:
                    repaired = _neutralize_damaged(produced)
                    if repaired is not None:
                        current = repaired
                        note(
                            "OLE 公式 → OMML（%s 处，其中 %d 处转换损坏已标为"
                            "〔公式待补〕待人工补全）"
                            % (_converted(data), damaged)
                        )
                    else:
                        note("OLE → OMML 产出有损坏且无法局部修复，改用原文件的公式")
        except RevSheafError as exc:
            note("OLE → OMML 未成功，继续用当前文件：%s" % exc)

    _export_pdf(target, current, workdir, note)
    return current


_LEGIT_ARROW_COMMANDS = ("overrightarrow", "overleftarrow",
                         "longrightarrow", "longleftarrow",
                         "rightarrow", "leftarrow", "Rightarrow",
                         "Leftarrow", "Longrightarrow")

_BREAKAGE = (
    re.compile(r"\\overset\{\s*\}\{\s*\}"),
)


def _repair_bare_commands(latex: str) -> str:
    r"""把被拆散的命令名拼回去，转交 `omml2latex.repair_bare_commands`。

    **实现放在 `omml2latex` 里，不在这里。** 这曾是一个真实漏洞：
    修复逻辑只挂在 `revsheaf_prep._latex_of_block` 上，而那个函数只用于
    「损坏判定」；真正把公式写进 bundle 的是 `docx_to_bundle` 里直接调用
    `omml_to_latex` 的那一行——它绕过了修复，于是库里仍然出现
    `aoverrightarrow` 这种读不出原意的内容，而检测侧却认为一切正常。

    `omml_to_latex` 是公式转换的唯一入口，修复挂在那里才能覆盖所有路径。

    这个薄封装保留下来，是因为 `revsheaf_prep` 内部多处按旧名调用它，
    且测试也按旧名断言。
    """
    from omml2latex import repair_bare_commands  # noqa: PLC0415

    return repair_bare_commands(latex)


def _braces_unbalanced(latex: str) -> bool:
    r"""分组花括号失衡才算坏。

    ## 三类花括号要分开看

    1. `{` `}` 是**分组记号**（`\frac{a}{b}`）。这类必须严格配对，是
       判据唯一关心的东西。
    2. `\{` `\}` 是**转义的字面花括号**，渲染成一个字符，不参与分组。
    3. `\left\{` `\right\}` `\right.` 是**定界符对**：`\left` 与 `\right`
       各自消耗「后面那个定界符字符」，那个字符即使是 `{` 或 `}` 也**不是
       分组**。两侧字符本来就可以不同（`\right.` 表示右侧不显示）。

    第 3 点是关键：`\left\{\right}x\right\}` 是 Word 定界符对象的真实输出，
    其中 `\left\{` 的左括号与 `\right}` 的右括号都属于定界符而非分组。
    若把它们当分组，`\right}` 那个 `}` 会凭空产生一个 -1。

    所以扫描时把 `\left` 与 `\right` **连同后面的一个定界符字符**整体跳过。
    """
    depth = 0
    escaped_open = 0
    escaped_close = 0
    index = 0
    length = len(latex)
    while index < length:
        char = latex[index]
        if char == "\\":
            rest = latex[index + 1:]
            matched = False
            for prefix in ("left", "right"):
                if rest.startswith(prefix):
                    index += 1 + len(prefix)
                    if index < length:
                        if latex[index] == "\\":
                            index += 2
                        else:
                            index += 1
                    matched = True
                    break
            if not matched:
                if rest.startswith("{"):
                    escaped_open += 1
                elif rest.startswith("}"):
                    escaped_close += 1
                index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return True
        index += 1
    if depth != 0:
        return True
    return escaped_open != escaped_close

PLACEHOLDER = "〔公式待补〕"


def _latex_of_block(block: str) -> str:
    r"""把一段 OMML 换成 LaTeX；解析不了就当损坏。

    两处修复都在 `omml_to_latex` 内部完成，这里不做任何加工：

    - `repair_bare_commands`：把被拆散的命令名拼回去（`aoverrightarrow`）；
    - `reorder_coefficient_arrows`：处理「系数 + 箭头 + 操作数」的顺序。

    **为什么都放进去而不是留在这一层**：这是个真实踩过的坑。修复原先只挂在
    这个函数上，而这个函数只用于「损坏判定」；真正把公式写进 bundle 的是
    `docx_to_bundle` 里直接调用 `omml_to_latex` 的那一行——它绕过了修复，
    于是库里照样出现 `aoverrightarrow`，而判定侧却报告一切正常。

    `omml_to_latex` 是公式转换的唯一入口，修复挂在那里才覆盖所有路径。
    """
    try:
        from omml2latex import omml_to_latex  # noqa: PLC0415

        return omml_to_latex(block) or ""
    except ImportError:
        return ""
    except Exception:
        return "__UNPARSABLE__"


def _is_damaged(latex: str) -> bool:
    r"""这条 LaTeX 是不是被转坏了。

    ## `rrow` 不能裸匹配

    上游（RevSheaf 的 OLE→OMML）会把 `\rightarrow` 截成字面 `rrow`，
    所以早期判据是「含 `rrow` 就算坏」。但 `\overrightarrow`、`\leftarrow`
    这些**合法命令名里也含 `rrow`**——`ove-rrow-ightarrow` 正中间就是它。
    于是向量箭头修好之后仍被整批判成损坏，等于白修。

    现在先把合法的箭头命令名从文本里剔掉，再找剩余的 `rrow`。这样
    `|...rrow...|` 这种真正的残骸会被抓到，而 `\overrightarrow` 不会误伤。
    """
    if latex == "__UNPARSABLE__":
        return True
    if any(pattern.search(latex) for pattern in _BREAKAGE):
        return True
    if _braces_unbalanced(latex):
        return True
    stripped = latex
    for name in _LEGIT_ARROW_COMMANDS:
        stripped = stripped.replace("\\" + name, "")
        stripped = stripped.replace(name, "")
    return "rrow" in stripped


def _damaged_count(docx: Path) -> int:
    """数一数转换结果里有几条公式被转坏。

    RevSheaf 的 OLE→OMML 在**带向量箭头**的公式上会产出损坏结构：
    `\\rightarrow` 被截成字面 `rrow`、`\\overset` 变空、花括号失衡。
    实测 164 条里有 2 条如此，其余 162 条正常。

    判据落在**最终 LaTeX**上而不是 OMML 原文上：OMML 里那些结构在各条
    公式里都长得差不多，直接查 XML 会大面积误报（试过数 `m:acc` 与
    `m:e`，162 条正常公式全被误判）。LaTeX 才是真正交付的东西。

    曾经用裸 `\\}` 当判据，这条是错的：`\\left\\{...\\right\\}` 的收尾
    本身就含 `\\}`，合法公式会被判坏。转换器对 Word 的定界符对象
    （`m:d`，括号字符为花括号）确实会产出这种形态，实测可复现。
    现在改为「花括号配对检查」，只看该配的有没有配上。
    """
    xml = _document_xml(docx)
    if xml is None:
        return -1
    return sum(1 for block in re.findall(r"<m:oMath\b.*?</m:oMath>", xml, re.S)
               if _is_damaged(_latex_of_block(block)))


def _document_xml(docx: Path) -> str | None:
    try:
        with zipfile.ZipFile(docx) as archive:
            return archive.read("word/document.xml").decode("utf-8", "replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return None


def _neutralize_damaged(docx: Path) -> Path | None:
    """把损坏的公式就地换成占位文字，其余公式原样保留。

    为什么不是「整份放弃」：一份卷子 164 条公式里坏 2 条，整份回退等于
    把另外 162 条的好处一起丢掉——而那 162 条恰恰是转换的价值所在。
    用户真正的诉求是「别让我拿到错公式」，不是「别做转换」。

    做法：把损坏的 `<m:oMath>` 整块替换成一段纯文本 `〔公式待补〕`。
    这与本项目一贯的约定一致——解析不出的公式就写占位符（见
    `word_common.FORMULA_PLACEHOLDER`），审核页会把带占位符的题标出来，
    用户照着原卷补一条即可。

    只动损坏的那几块，其余字节原样保留，不整包重写 XML：
    往返序列化会把 `mc:Ignorable`、`w14:paraId` 这些扩展命名空间的前缀
    改掉，Word 可能因此报「文件已损坏」。
    """
    xml = _document_xml(docx)
    if xml is None:
        return None

    spans = _omath_spans(xml)
    if not spans:
        return docx

    pieces: list[str] = []
    cursor = 0
    dropped = 0
    for start, end in spans:
        block = xml[start:end]
        pieces.append(xml[cursor:start])
        if _is_damaged(_latex_of_block(block)):
            dropped += 1
            pieces.append(
                "<w:r><w:rPr><w:i/></w:rPr>"
                "<w:t xml:space=\"preserve\">" + PLACEHOLDER + "</w:t></w:r>"
            )
        else:
            pieces.append(block)
        cursor = end
    pieces.append(xml[cursor:])

    if dropped == 0:
        return docx
    patched = "".join(pieces)

    target = docx.with_name(docx.stem + "_修复.docx")
    try:
        with zipfile.ZipFile(docx) as source, \
                zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
            for item in source.infolist():
                if item.filename == "word/document.xml":
                    out.writestr(item, patched.encode("utf-8"))
                else:
                    out.writestr(item, source.read(item.filename))
    except (OSError, zipfile.BadZipFile):
        return None
    return target


_OMATH_OPEN = re.compile(r"<m:oMath(\s[^>]*?)?(/?)>|</m:oMath\s*>")


def _omath_spans(xml: str) -> list[tuple[int, int]]:
    r"""找出每个**最外层** `<m:oMath>` 的 [start, end) 区间。

    ## 为什么不能用正则切

    原先写的是 `re.sub(r"<m:oMath\b.*?</m:oMath>", ...)`。`.*?` 是非贪婪的，
    它遇到**第一个** `</m:oMath>` 就收尾。而公式里可以嵌套 `m:oMath`
    （实测一份试卷 271 个开标签里有 2 个是嵌套的），于是匹配到的是
    「外层开 + 内层闭」，把外层块截断在中间。

    替换之后，被截断的位置就留下悬空的 `</m:r></m:oMath>`：

        ...〔公式待补〕</w:t></w:r></m:r></m:oMath>
                                ↑ 没有对应开标签

    三份试卷因此产出 `mismatched tag`，Word 完全打不开。

    ## 做法

    按标签深度扫描，只输出深度回到 0 时的区间。这样嵌套的 `m:oMath`
    被完整包含在外层区间里，替换是整块替换，结构不会残破。

    同时支持自闭合的 `<m:oMath/>`（空公式）：它既是开也是闭，单独跳过。
    """
    spans: list[tuple[int, int]] = []
    depth = 0
    start = 0
    for match in _OMATH_OPEN.finditer(xml):
        token = match.group(0)
        if token.startswith("</"):
            if depth > 0:
                depth -= 1
                if depth == 0:
                    spans.append((start, match.end()))
            continue
        if match.group(2) == "/":
            continue
        if depth == 0:
            start = match.start()
        depth += 1
    return spans


def _export_pdf(sheaf: RevSheaf, docx: Path, workdir: Path, note) -> Path | None:
    """转出 PDF。产物与 `.docx` 同放在 workdir，供分页图使用。

    **超时 200 秒。** 实测正常试卷转 PDF 约 5–30 秒，200 秒留出充裕余量。

    ## 为什么是 200 而不是全局的 100

    RevSheaf 引擎自己的超时是 `TIMEOUT_FLOOR_SECONDS = 180` 秒起（按体积
    最多 900）。外层若比它短，就会**永远先超时**，于是内层那些真正有用的
    提示（「这份文档可能包含大量高分辨率图片，引擎要逐张解码再缩放；
    可以先压缩文档里的图片，或者拆成几个小文件再转」）一次也拿不到——
    用户只会看到「超时（100 秒）」，不知道自己该做什么。

    200 秒比内层下限长 20 秒：一般文件内层会先触发、给出可操作的原因；
    真正卡死时外层仍有兜底，且超时会连整棵进程树一起收（见 `_run_in_group`）。

    **会重试一次。** 实测同一份文件第一次跑可能返回 `done=0 / failed=0 /
    skipped=0` 且 PDF 目录为空（LibreOffice 那侧没有任何错误信息），紧接着
    再跑一次就正常产出。这类「静默空转」大概率是引擎启动竞争，重试是成本
    最低的处理。两次各限 200 秒，最坏总耗时 400 秒。

    重试只在「命令成功但没产出」时发生；真正的失败（抛 `RevSheafError`，
    含超时）仍按原样放弃——那种情况重试只是把错误重复一遍。
    """
    pdf_dir = workdir / "pdf"
    pdf_dir.mkdir(parents=True, exist_ok=True)

    for attempt in (1, 2):
        try:
            data = sheaf.call("pdf_export", {
                "inputs": [str(docx)],
                "output_directory": str(pdf_dir),
                "_cwd": str(pdf_dir),
            }, timeout=PDF_EXPORT_TIMEOUT)
        except RevSheafError as exc:
            note("转 PDF 未成功（原卷图会缺失）：%s" % exc)
            return None
        produced = _first_output(data)
        if produced is not None:
            if attempt > 1:
                note("docx → PDF（第 %d 次尝试成功）" % attempt)
            else:
                note("docx → PDF")
            return produced
        if attempt == 1:
            note("转 PDF 没有产出，重试一次")

    note("转 PDF 两次都没有产出（原卷图会缺失）")
    return None


def pdf_of(workdir: Path) -> Path | None:
    """取前处理产出的 PDF（可能不存在，例如当时转换失败）。"""
    folder = workdir / "pdf"
    if not folder.is_dir():
        return None
    for item in sorted(folder.glob("*.pdf")):
        return item
    return None


def _first_output(data: dict) -> Path | None:
    """从命令回包里取第一份成功产出的路径。

    跳过 LibreOffice 留下的锁文件（`~lock.xxx#`、`.~lock.xxx#`）：
    它们是转换期间的保护标记，不属于产物，收进来会让下游报「格式不认识」。
    """
    for item in data.get("results") or []:
        raw = item.get("output")
        if not raw:
            continue
        path = Path(raw)
        if not path.is_file():
            continue
        name = path.name
        if name.startswith("~lock.") or name.startswith(".~lock.") or name.endswith("#"):
            continue
        return path
    return None


def _converted(data: dict) -> int:
    for item in data.get("results") or []:
        if isinstance(item.get("converted"), int):
            return item["converted"]
    return 0


def scratch_dir(source: Path) -> Path:
    """前处理用的临时目录，建在源文件旁边，用完由调用方清理。

    不用 `tempfile.mkdtemp()`：本机 `%TEMP%` 不可写时它会**静默回退到当前
    工作目录**，把中间产物撒进项目根目录（实测撒出过 `revsheaf-xxx/`）。
    放在源文件旁边还有个好处：出问题时用户能直接看到中间产物。
    """
    stamp = "%d-%d" % (os.getpid(), int(time.time() * 1000) % 1000000)
    return source.parent / (".revsheaf-" + source.stem[:24] + "-" + stamp)


def cleanup(workdir: Path) -> None:
    """删掉前处理目录。

    LibreOffice 还会留下 `.~lock.xxx#` 锁文件，一并清掉：它们不属于产物，
    留在用户的素材目录里会让下次「按后缀挑文件」的动作挑错东西。
    """
    if workdir.is_dir():
        for lock in workdir.rglob("*lock.*#"):
            try:
                lock.unlink()
            except OSError:
                pass
    shutil.rmtree(workdir, ignore_errors=True)


class Prepared:
    """前处理的结果，交给拆解层。

    [document] 是应当拆解的文件（前处理成功时是产出的 docx，否则是原文件）；
    [pdf] 是顺带转出的 PDF，用于出原卷图，可能为 None；
    [workdir] 非空时说明做了前处理，调用方用完要 `cleanup()`。
    """

    def __init__(self, document: Path, pdf: Path | None, workdir: Path | None):
        self.document = document
        self.pdf = pdf
        self.workdir = workdir

    def release(self) -> None:
        if self.workdir is not None:
            cleanup(self.workdir)
            self.workdir = None

    def attach_pages(self, bundle_path: Path) -> str:
        """把 PDF 的整页图接进刚写好的 bundle，返回一句给人看的说明。

        这一步让 `.docx` 来源也能在「待审核」页对照原卷——此前只有
        PDF 来源才有原卷图。失败只是少一层便利，不能让整个拆解失败，
        所以异常在这里吃掉。
        """
        if self.pdf is None or not self.pdf.is_file():
            return "无原卷 PDF，跳过整页图"
        try:
            import attach_pages  # noqa: PLC0415

            result = attach_pages.attach(bundle_path, self.pdf)
        except Exception as exc:
            return "原卷图未生成：%s" % exc
        return "原卷图 %d 页" % result.get("pages", 0)


def may_prepare(source: Path) -> Prepared:
    """拆解前调用：有条件就前处理，没条件就原样返回。

    这个函数是给 `docx_to_bundle.py` / `doc_to_bundle.py` 的入口用的。
    它保证三件事：

    - 没装 RevSheaf 时**完全不动**原文件，返回的对象里 workdir 为 None，
      调用方不需要清理任何东西；
    - 前处理中途失败时退回原文件，不抛异常——拆解本身不该因为
      「锦上添花的转换没成」而失败；
    - 成功时产出落在源文件旁边的隐藏目录，用完即删。
    """
    sheaf = find()
    if sheaf is None:
        return Prepared(source, None, None)

    workdir = scratch_dir(source)
    try:
        document = prepare(source, workdir, sheaf, log=lambda m: print("  " + m))
    except Exception as exc:
        cleanup(workdir)
        print("  前处理失败，按原有流程处理：%s" % exc)
        return Prepared(source, None, None)

    pdf = pdf_of(workdir)
    if document == source and pdf is None:
        cleanup(workdir)
        return Prepared(source, None, None)
    return Prepared(document, pdf, workdir)


def main(argv: list[str]) -> int:
    """手工检查本机能否用上 RevSheaf。

        python scripts/revsheaf_prep.py           看探测结果
        python scripts/revsheaf_prep.py 卷子.docx  实跑一次前处理
    """
    sheaf = find()
    print(describe(sheaf))
    if sheaf is None:
        print("装了 RevSheaf 后，doc→docx、OLE→OMML、docx→PDF 会自动生效。")
        print("也可以用环境变量 REVSHEAF_HOME 指定安装目录。")
        return 1

    print("  解释器：%s" % sheaf.python)
    print("  后端：  %s" % sheaf.backend)
    print("  引擎：  %s" % sheaf.engine)

    if len(argv) < 2:
        return 0

    source = Path(argv[1])
    if not source.is_file():
        print("找不到文件：%s" % source)
        return 2

    workdir = scratch_dir(source)
    try:
        print("开始前处理 %s" % source)
        result = prepare(source, workdir, sheaf, log=print)
        print("完成：%s" % result)
        for item in sorted(workdir.rglob("*")):
            if item.is_file():
                print("  %s（%d KB）" % (item.relative_to(workdir),
                                        item.stat().st_size // 1024))
    finally:
        cleanup(workdir)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
