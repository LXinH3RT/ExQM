"""`.doc` 与 `.docx` 共用的切题层。

## 为什么要有这一层

两种格式的差别只在**读取层**：`.docx` 是 ZIP + XML，`.doc` 是 CFB +
Piece Table + PAPX。读出来之后要做的事完全相同——按题号切段、拆选项、
判题型、收集图片、落盘。实测 667 份 `.doc` 与 516 份试卷类 `.docx`
来自同一批学校与年份，卷面结构同源，切题逻辑没有理由分叉。

两份实现并行维护的代价不是「多写一遍」，而是**判据会漂**：某一处
修了「`numId=0` 不是编号组」，另一处没修，两边就开始产出不同结果，
且不会有任何报错。所以读取器只负责产出 `Para` 流，其余全部在这里。

## 契约

读取器实现 `Reader` 协议：先以文件路径构造，再调用 `read(sink)` 产出 `Para` 列表。
`Para.prefix` 是读取器还原出的编号前缀（如 `12．`），切题层只读它，
不关心它是从 `numPr` 还是 `ilfo` 来的。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

QNO_DOT = re.compile(r"^\s*(\d{1,3})\s*[.．、]\s*(?!\d)")
QNO_CN = re.compile(r"^\s*第\s*(\d{1,3})\s*题\s*[.．、:：]?\s*")
QNO_PAREN = re.compile(r"^\s*[（(]\s*(\d{1,3})\s*[)）]\s*(?!\s*[)）])")

_OPT_LETTERS = "ABCDEFGH"

_OPT_MARK = re.compile(r"[A-H][.．、]")

BLANK_LINE = re.compile(r"_{2,}|＿{2,}|\(\s*\)|（\s*）")
BLANK_TAIL = re.compile(r"(\s{4,}|＝|=)\s*[.．。]?\s*$")

PROOF_HINT = re.compile(r"求证|证明|探究|说明理由")
DRAW_HINT = re.compile(r"画出|作出|尺规作图|保留作图痕迹")
CALC_HINT = re.compile(r"计算|化简|求值|解方程|因式分解")
SOLVE_HINT = re.compile(r"求\s*\S*的")
SUB_ITEM = re.compile(r"^\s*[（(]\s*\d{1,2}\s*[)）]", re.M)

_IMAGE_TAG = "[图]"

FORMULA_PLACEHOLDER = "〔公式待补〕"


def _escape_html(text: str) -> str:
    """把纯文本转成可安全放进 HTML 的形式。

    只转 `& < >`：引号在文本节点里无需转义，多转会让人读库里的原文时
    看到一堆 `&quot;`，排查时反而碍事。
    """
    return (str(text).replace("&", "&amp;")
            .replace("<", "&lt;").replace(">", "&gt;"))

_ASSIGN_TAIL = re.compile(r"[=＝]\s*\$?\s*$", re.M)

_SECTION_HEAD = re.compile(
    r"^\s*[一二三四五六七八九十\d]{0,3}\s*[.．、,，]?\s*"
    r"(?:多项选择题|单项选择题|选择题|填空题|解答题|计算题|判断题|多选题|单选题"
    r"|作图题|应用题|实验题|阅读题|作文题|综合题)"
)
_SECTION_HINT = re.compile(
    r"本大题|共\s*\d+\s*小题|每小题|本题共|满分\s*\d+|共\s*\d+\s*分")
_SECTION_MAX_LEN = 80


@dataclass
class Para:
    """一个段落的内容流。

    `runs` 里每一项是 `(kind, value)`：`text` 是文字、`math` 是 LaTeX、
    `image` 是已落盘图片的相对路径（空串表示图拿不到、只剩占位）、
    `table` 是已渲染成 HTML 的表格。
    `prefix` 是自动编号还原出的题号前缀，由读取器写入。
    """

    runs: list[tuple[str, str]] = field(default_factory=list)
    has_math: bool = False
    has_image: bool = False
    prefix: str = ""

    def plain(self) -> str:
        out = [self.prefix]
        for kind, value in self.runs:
            if kind == "text":
                out.append(value)
            elif kind == "math":
                out.append(f"${value}$")
            elif kind == "table":
                continue
            else:
                out.append(_IMAGE_TAG)
        return "".join(out).strip()

    def images(self) -> list[str]:
        return [v for k, v in self.runs if k == "image" and v]

    def tables(self) -> list[str]:
        return [v for k, v in self.runs if k == "table" and v]

    def html(self) -> str:
        """带结构的 HTML：表格原样保留，公式包成 `$...$`。

        `plain()` 丢掉表格，因为它只该给切题判据用；而入库与预览需要看到
        表格本身——统计题的列联表、临界值表丢了，题目根本没法作答。
        """
        parts: list[str] = []
        if self.prefix:
            parts.append(_escape_html(self.prefix))
        for kind, value in self.runs:
            if kind == "text":
                parts.append(_escape_html(value))
            elif kind == "math":
                parts.append(f"${_escape_html(value)}$")
            elif kind == "table":
                parts.append(value)
            else:
                parts.append(_escape_html(_IMAGE_TAG))
        return "".join(parts).strip()


@runtime_checkable
class Reader(Protocol):
    """读取层契约：已构造的读取器把内容读成 `Para` 流。

    `.doc` 的 `DocReader(path).read(sink)` 与 `.docx` 读取器都遵循这一
    形状。早先这里写成 `read(path, sink)`，与两份实现都不一致，等于
    一条从未被满足、也无法被 mypy 之外的工具检查的约束。
    """

    def read(self, sink: AssetSink) -> list[Para]:
        ...


def match_qno(text: str) -> str | None:
    for rx in (QNO_DOT, QNO_CN):
        m = rx.match(text)
        if m:
            return m.group(1)
    return None


_PAREN_OPT_HEAD = re.compile(r"^\s*[（(]\s*[A-H]\s*[)）]")
_PAREN_OPT_ANY = re.compile(r"[（(]\s*[A-H]\s*[)）]")
_OPT_MARK_ANY = re.compile(r"(?<![A-Za-z])[A-H][.．、]")


class Style:
    """一份文档的编号风格。

    `（1）` 既可能是题号，也可能是大题下的小问，单看一个段落无法分辨。
    实测可用的判据是**同一份卷子的编号风格一致**：

    - 选项一律写 `（A）` 的卷子，题号就是 `（1）`（2016/2017 宁德质检，
      22/20 个 `（A）` 选项，0 个 `A．`）；
    - 选项写 `A．` 的卷子，`（1）` 是小问（2018 宁德质检，11 个 `A．`，
      0 个 `（A）`；另有 472 份 `.docx` 属此类）。

    所以 `（N）` 只有在「该文档里 `（A）` 选项足量、且 `A．` 选项为零」时才
    当作题号。默认关闭，宁可漏切也不错切——错切会让整卷题号系统性错位。
    """

    def __init__(self, paren_numbering: bool = False):
        self.paren_numbering = paren_numbering

    @classmethod
    def detect(cls, texts: list[str], min_options: int = 4) -> "Style":
        """按整份文档的选项写法判定编号风格。

        `（A）` 的计数用 `findall` 而不是「行首匹配」：实测选项经常在同一行内
        连写成 `（A）甲（B）乙（C）丙（D）丁`，只看行首会数出 2 个而不是 4 个，
        从而把这类卷子误判成非括号编号。
        """
        paren_opt = 0
        dot_opt = 0
        for text in texts:
            paren_opt += len(_PAREN_OPT_ANY.findall(text))
            dot_opt += len(_OPT_MARK_ANY.findall(text))
        return cls(paren_numbering=paren_opt >= min_options and dot_opt == 0)

    def qno(self, text: str) -> str | None:
        found = match_qno(text)
        if found is not None:
            return found
        if self.paren_numbering:
            m = QNO_PAREN.match(text)
            if m:
                return m.group(1)
        return None


def paragraph_starts_question(para: Para, style: Style | None = None) -> bool:
    """一段是否开启一道新题。

    自动编号还原出的题号进 `para.prefix`，所以判据必须看 `plain()`
    （含前缀）而不是原始文字——否则 `.docx` 主流形态（题号在 `numPr` 里）
    会被判成「没有题号」，整卷切出 0 题。
    """
    text = para.plain()
    if not text:
        return False
    if is_section_heading(text):
        return False
    if style is None:
        return match_qno(text) is not None
    return style.qno(text) is not None


_OPT_MARK_PAREN = re.compile(r"[（(]\s*([A-H])\s*[)）]")


_OPT_PRECEDERS = " \t\u3000）)、，,：:；;。！？"


def _options_inline_ok(text: str, chain: list[tuple[str, int, int]]) -> bool:
    """选项标记不在行首时，是否仍可认定为「题干与选项写在同一段」。

    ## 为什么需要这条通道

    原判据要求第一个选项标记必须在行首。这防住了「题干里提到 `A．B．`」，
    但对「整题写在一段」的卷面过严：

        下列说法正确的是（  ）A．1 B．2 C．3 D．4

    整段被当成题干、`options` 为空，随后判成解答题——题目报废。

    ## 三道护栏（缺一不可）

    放宽不能变成「只要出现 A．B． 就切」，否则「已知 A．B． 都是点，求距离」
    会被切成两个空选项。

    1. **标记前的字符必须是分隔符**：空白、括号、顿号、逗号、冒号、句号等。
       `A．` 前直接是汉字时（「已知A．」）不算。
    2. **选项链至少要 3 个**（A、B、C）：一段话里偶尔出现 `A．` 与 `B．`
       更可能是行文，三个连续字母严格递增才是选项结构。
    3. **链必须延伸到段落末尾附近**：最后一项之后剩下的内容不能太长，
       否则说明这是题干中间的引用而不是选项区。
    """
    if len(chain) < 3:
        return False

    first = chain[0][1]
    if first > 0 and text[first - 1] not in _OPT_PRECEDERS:
        return False

    tail = text[chain[-1][2]:].strip()
    return len(tail) <= 12


def split_options(text: str, style: Style | None = None) -> tuple[str, list[str]]:
    """把「题干 + A．… B．… C．… D．…」拆成 (题干, 选项列表)。

    三道护栏，避免误切：
    1. 选项链必须以 A 开头并严格递增（`A．3B．5C．9D．15` 这类短选项也成立）；
    2. 第一个选项必须落在行首（前面是换行或整段开头）——题干里的
       「记作 A．B．」不是选项；
    3. 至少两个选项，否则保持整段题干。

    选项写成 `（A）` 的卷子（宁德质检那类）用同一套护栏，只换标记正则。
    两种形态**不混用**：混判会把「（A）由题意得」这类叙述当成选项。
    """
    if style is not None and style.paren_numbering:
        marks = [(m.group(1), m.start(), m.end())
                 for m in _OPT_MARK_PAREN.finditer(text)]
    else:
        marks = [(m.group(0)[0], m.start(), m.end())
                 for m in _OPT_MARK.finditer(text)]
    if not marks:
        return text, []

    order = _OPT_LETTERS
    best: list[tuple[str, int, int]] = []
    for i, first in enumerate(marks):
        if first[0] != "A":
            continue
        chain = [first]
        nxt = 1
        for m in marks[i + 1:]:
            if nxt < len(order) and m[0] == order[nxt]:
                chain.append(m)
                nxt += 1
        if len(chain) > len(best):
            best = chain

    if len(best) < 2:
        return text, []

    start = best[0][1]
    if start > 0 and text[start - 1] not in "\n\r":
        if not _options_inline_ok(text, best):
            return text, []

    head = text[:start].rstrip()
    options: list[str] = []
    for k, (_, _, end) in enumerate(best):
        stop = best[k + 1][1] if k + 1 < len(best) else len(text)
        options.append(text[end:stop].strip())
    if not any(options):
        return text, []
    return head, options


def strip_qno(text: str, qno: str, style: Style | None = None) -> str:
    """去掉题干开头的题号前缀，题号单独存在 question_no 字段里。"""
    patterns = [QNO_DOT, QNO_CN]
    if style is not None and style.paren_numbering:
        patterns.insert(0, QNO_PAREN)
    for rx in patterns:
        m = rx.match(text)
        if m and m.group(1) == qno:
            return text[m.end():].strip()
    return text


def is_section_heading(text: str) -> bool:
    """判断一段是不是「一、选择题：本大题共 8 小题，每小题 5 分」这类大题标题。

    这类段落没有题号，切题循环会把它当成上一题的续行，于是**每节最后一题**
    的题干末尾多出一句「解答题：本大题共 6 小题」。实测 516 份试卷里
    687 道题（4.9%）、457 份文档受此影响，且它发生在正文本身就有的段落上，
    与编号无关。

    判据要求**同时**满足三条，避免把真正的题干误判成标题丢掉：
    以题型词开头、含「本大题 / 共 N 小题 / 每小题 / 满分 / 共 N 分」这类
    数量说明、且长度不超过 80 字。题干里出现「选择题」通常是「下列说法
    正确的是」这类句子，不会带数量说明，也不会短到 80 字以内。

    ## 「共 N 分」必须计入（实测漏判）

    大量试卷写作「一、选择题（每题3分，共30分）」「三、解答题（共58分）」，
    这类标题原先判 False，于是被当成上一题的续行——正是本函数要防的缺陷。

    ## 有题号的段落不算标题

    放宽数量说明后，`6．选择题：下列说法正确的是，共5分` 这类**带题号的
    题干**会因命中「共5分」而被误判。先查题号：能匹配到题号的一律不是标题。
    这比依赖 `_SECTION_HEAD` 的宽松前缀更可靠。
    """
    if not text:
        return False
    body = text.strip()
    if len(body) > _SECTION_MAX_LEN:
        return False
    if match_qno(body) is not None:
        return False
    return bool(_SECTION_HEAD.match(body) and _SECTION_HINT.search(body))


_SECTION_MULTI = re.compile(
    r"多项选择|多选题|有多个选项符合|有多项符合|多项符合|"
    r"全部选对|部分选对|不止一个|少选得部分分")

_SECTION_SINGLE = re.compile(
    r"单项选择|单选题|只有一个.{0,4}符合|只有一项.{0,4}符合|"
    r"有且只有一个|仅有一个.{0,4}符合")

_STEM_MULTI = re.compile(
    r"下列.{0,8}(?:正确|成立|符合).{0,6}的(?:是|有)|正确的有")


def section_kind(heading: str) -> str | None:
    """判断一个大题标题属于哪种题型。判不出返回 None。

    **必须扫整行，不能只看开头**：这批卷子的多选大题写作
    「选择题：本大题共3小题……有多项符合题目要求」——开头是「选择题」，
    决定性信息在句中。按开头判会把它归成单选，这正是历史上
    「全库 0 道多选题」的直接原因。

    判据用完整短语而不是裸的「多项」：数学正文里「多项式因式分解」
    「二项展开」都含这两个字，按子串匹配会把因式分解的正文误判成
    多选大题。实测 767 份样本里含「多项」的段落 351 处，其中 43 处
    是「多项式」这类术语。
    """
    if not heading:
        return None
    if _SECTION_MULTI.search(heading):
        return "多选题"
    if _SECTION_SINGLE.search(heading):
        return "单选题"
    return None


def guess_type(stem: str, options: list[str],
               section: str | None = None) -> str:
    """题型粗判，**只产出四类名**（单选/多选/填空/解答）。

    `section` 是该题所属大题的类型（`section_kind()` 的结果）。有这个上下文
    时优先用它：多选与单选的题干问法、选项个数都可能完全相同
    （「则（  ）」「正确的是」两者都常见），只有大题标题能区分。

    没有大题上下文时退回看选项数：**默认判单选**。这个默认是刻意的——
    猜成多选会让学生按单选作答却按多选判分，比标错题型更糟；
    而多选标成单选，至少选项是齐的，人工复核时能一眼看出来。

    也**不按题干措辞兜底**（「下列正确的是」之类）：那句话在单选里到处都是，
    实测靠它判多选会把大量单选题错标成多选（本项目的测试用例就抓到过）。

    这里不再输出 `计算题`/`其他` 这类旧名：别名表虽然接得住它们，
    但新产物应当直接写四类，否则「库里只能有四类值」靠的是下游兜底
    而不是上游自律，日后去掉别名表就会立刻出问题。
    """
    if len(options) >= 2:
        if section == "多选题":
            return "多选题"
        if section == "单选题":
            return "单选题"
        return "单选题"
    if PROOF_HINT.search(stem):
        return "解答题"
    if CALC_HINT.search(stem):
        return "填空题"
    body = stem.replace(_IMAGE_TAG, "")
    subs = SUB_ITEM.findall(body)
    if len(subs) >= 2:
        assigns = len(_ASSIGN_TAIL.findall(body))
        return "填空题" if assigns * 2 >= len(subs) else "解答题"
    if BLANK_LINE.search(body) or BLANK_TAIL.search(body):
        return "填空题"
    if DRAW_HINT.search(body) or SOLVE_HINT.search(body):
        return "解答题"
    return "解答题"


class AssetSink:
    """把图片按内容哈希写盘，返回 bundle 内的相对路径。

    两种格式共用同一套命名与相对路径规则：同一张图在文中出现多次时
    只落一份盘，bundle 里引用同一路径。`.docx` 从 zip 里读，
    `.doc` 从 Blip 记录里取，所以**取字节的动作留给调用方**，
    这里只接收入参已取好的字节。
    """

    def __init__(self, out_dir: Path | None, bundle_path: Path | None):
        self.out_dir = out_dir
        self.bundle_path = bundle_path
        self._saved: dict[str, str] = {}

    def save_bytes(self, raw: bytes, ext: str = "png") -> str:
        if self.out_dir is None or not raw:
            return ""
        digest = hashlib.sha256(raw).hexdigest()[:16]
        self.out_dir.mkdir(parents=True, exist_ok=True)
        target = self.out_dir / f"{digest}.{ext}"
        if not target.exists():
            target.write_bytes(raw)
        return self._relative(target)

    def save_keyed(self, key: str, raw: bytes, ext: str = "png") -> str:
        """按业务键去重保存：同一 key 只读一次、只落一份盘。"""
        if key in self._saved:
            return self._saved[key]
        self._saved[key] = self.save_bytes(raw, ext)
        return self._saved[key]

    def _relative(self, target: Path) -> str:
        base = self.bundle_path.parent if self.bundle_path else Path(".")
        try:
            rel = target.resolve().relative_to(base.resolve())
        except ValueError:
            rel = target
        return str(rel).replace("\\", "/")


def _stem_html_with_tables(current: list[Para], stem: str,
                           tables: list[str]) -> str:
    """把题干与表格按**原始段落顺序**拼成 HTML。

    顺序是关键：统计题常写成「观察下面的列联表……（表在这里）…请回答」，
    表格若被挪到开头或末尾，题意就变了。所以按段落流逐段输出，
    表格留在它原本出现的位置。

    只用 `stem` 会丢掉表格位置信息，所以这里遍历 `current`：
    有表格的段落输出其表格，其余段落输出文字（跳过选项行）。
    """
    parts: list[str] = []
    for p in current:
        if p.tables():
            for t in p.tables():
                parts.append(t)
            text = p.plain()
            if text:
                parts.append(f"<div>{_escape_html(text)}</div>")
            continue
        text = p.plain()
        if not text:
            continue
        parts.append(f"<div>{_escape_html(text)}</div>")
    if not parts:
        return ""
    return "".join(parts)


def build_bundle(
    paragraphs: list[Para],
    *,
    book: dict,
    sink: AssetSink,
    knowledge_points: list[str] | None = None,
) -> dict:
    """把 `Para` 流切成题目并组装成 bundle。

    这是两种格式唯一的切题入口。判据与 `.doc`/`.docx` 无关，
    所以同一份卷面无论以哪种格式保存，产出都应当一致。

    编号风格在这里**由整份文档判定一次**（`Style.detect`），不逐段猜：
    `（1）` 是题号还是小问取决于整卷的选项写法，单段无法判断。

    **前言截断要回退吞掉紧邻的大题标题**：标题常排在第一个题号之前
    （卷头紧接「选择题：本大题共 8 小题…」），按 `first_q` 直截会把它
    一起丢掉，于是第一题的 `section` 永远是 `None`——单选/多选从此只能
    靠猜。这是实测过的形态，几乎每份卷子都是这样开头。
    """
    style = Style.detect([p.plain() for p in paragraphs])

    first_q = next((i for i, p in enumerate(paragraphs)
                    if paragraph_starts_question(p, style)), None)
    preamble = len(paragraphs) if first_q is None else first_q

    while preamble > 0 and is_section_heading(paragraphs[preamble - 1].plain()):
        preamble -= 1

    questions: list[dict] = []
    current: list[Para] = []
    current_no: str | None = None
    state = {"section": None}

    def flush():
        nonlocal current, current_no
        if not current:
            return
        lines = [p.plain() for p in current if p.plain()]
        text = "\n".join(lines)
        if not text.strip():
            current, current_no = [], None
            return
        has_math = any(p.has_math for p in current)
        images: list[dict] = []
        for p in current:
            for rel_path in p.images():
                if rel_path:
                    images.append({"path": rel_path})
        head, options = split_options(text, style)
        if current_no:
            head = strip_qno(head, current_no, style)
        stem = head or text
        q = {
            "stem": stem,
            "q_type": guess_type(stem, options, state["section"]),
            "difficulty": 3,
            "knowledge_points": list(knowledge_points or ["待标注"]),
            "content_format": "omml" if has_math else "text",
        }
        if options:
            q["options"] = options
        if current_no:
            q["question_no"] = current_no
        if images:
            q["images"] = images
        tables = [t for p in current for t in p.tables()]
        if tables:
            q["stem_html"] = _stem_html_with_tables(current, stem, tables)
        questions.append(q)
        current, current_no = [], None

    for i, p in enumerate(paragraphs):
        text = p.plain()
        if i < preamble:
            continue
        if not text and not p.tables():
            continue
        if text and is_section_heading(text):
            flush()
            state["section"] = section_kind(text)
            continue
        no = style.qno(text) if text else None
        if no and current:
            flush()
        if no:
            current_no = no
        current.append(p)
    flush()

    return {
        "schema_version": 1,
        "book": book,
        "questions": questions,
    }
