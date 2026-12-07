"""MTEF（MathType 公式格式）→ LaTeX。纯 Python，跨平台。

## 为什么要有这个模块

老版 MathType 把公式存成 OLE 对象。Word 会在每个对象旁存一张 WMF 预览图，
那是**渲染结果**，用它可以出图，但需要 Windows GDI；macOS 上没有任何可用的
WMF 渲染器（ImageMagick / Inkscape / libwmf 都没有预装），于是公式在 Mac 上
只能放弃。

MTEF 才是公式本体：纯字节，任何平台都能读，解出来是**语义**（这里一个分数、
这里一个上标），交给 KaTeX 排版。这比图片更好：能缩放、能被搜索、能改字号，
并且与项目里 OMML 那条链路统一（两者最终都产出 LaTeX）。

## 记录布局：v3 与 v5 完全不同（这是我的第一版栽的地方）

| | MTEF v3（Equation Editor 3.x） | MTEF v5（MathType 4.0+） |
|---|---|---|
| 头部 | 5 字节 | 5 字节（+ 可选 app key / options） |
| 记录头 | **1 字节**：低 4 位类型 + 高 4 位选项 | **类型字节 + 独立选项字节** |
| `END` | 1 字节 | 1 字节（无选项字节） |
| `CHAR` | 变长 | **固定 5 字节**：类型+选项+字体+MTCode(2) |

第一版把 v5 的选项字节当成下一个记录的类型字节，于是整条流错位，
30 个公式只有 6 个能解出内容、且全是 `〈〉`、`)` 之类的残缺。
**不是格式没有规范，是我按错了规范。**

## 模板选择器（v5，已与 jure/mathtype 的 tmpl.rb 对齐）

    1 括号   2 花括号   3 方括号   4 绝对值   5 双竖线
    6 下取整 7 上取整   10 根号    11 分数
    15 积分  16 求和    17 连乘    23 极限
    27 下标  28 上标    29 上下标
"""
from __future__ import annotations

import re
import struct

T_END, T_LINE, T_CHAR, T_TMPL, T_PILE, T_MATRIX = 0, 1, 2, 3, 4, 5
T_EMBELL, T_RULER, T_FSTYLE, T_SIZE = 6, 7, 8, 9
T_FULL, T_SUB, T_SUB2, T_SYM, T_SUBSYM, T_COLOR = 10, 11, 12, 13, 14, 15
T_COLOR_DEF, T_FONT_DEF, T_EQN_PREFS, T_ENCODING_DEF = 16, 17, 18, 19

WITH_OPTIONS = frozenset({
    T_LINE, T_CHAR, T_TMPL, T_PILE, T_MATRIX, T_EMBELL,
    T_EQN_PREFS, T_COLOR_DEF,
})

NON_STRUCT = frozenset({
    T_RULER, T_FSTYLE, T_SIZE, T_COLOR, T_FONT_DEF, T_ENCODING_DEF,
})

NO_PAYLOAD = frozenset({T_FULL, T_SUB, T_SUB2, T_SYM, T_SUBSYM, T_END})

OPT_NUDGE = 0x08
OPT_CHAR_EMBELL = 0x01
OPT_CHAR_FUNC_START = 0x02
OPT_CHAR_ENC_CHAR8 = 0x04
OPT_CHAR_ENC_CHAR16 = 0x10
OPT_CHAR_ENC_NO_MTCODE = 0x20
OPT_LINE_NULL = 0x01
OPT_LP_RULER = 0x02
OPT_LINE_LSPACE = 0x04

SELECTOR_NAMES = {
    0: "angle", 1: "paren", 2: "brace", 3: "brack", 4: "bar", 5: "dbar",
    6: "floor", 7: "ceiling", 8: "obrack", 9: "interval", 10: "root",
    11: "fract", 12: "ubar", 13: "obar", 14: "acc", 15: "integ",
    16: "sum", 17: "prod", 18: "coprod", 19: "union", 20: "inter",
    21: "intop", 22: "sumop", 23: "lim", 24: "hbrace", 25: "hbrace",
    26: "ldiv", 27: "sub", 28: "sup", 29: "subsup", 30: "dirac",
    31: "vec",
}

FENCE_L, FENCE_R = 0x01, 0x02

FENCE_SPECS = {
    0: (r"\langle", r"\rangle"),
    1: ("(", ")"),
    2: (r"\{", r"\}"),
    3: ("[", "]"),
    4: ("|", "|"),
    5: (r"\|", r"\|"),
    6: (r"\lfloor", r"\rfloor"),
    7: (r"\lceil", r"\rceil"),
    8: ("(", ")"),
    9: (r"\langle", r"\rangle"),
}

BIG_OPERATORS = {
    15: r"\int", 16: r"\sum", 17: r"\prod", 18: r"\coprod",
    19: r"\bigcup", 20: r"\bigcap", 21: r"\oint", 22: r"\sum",
}

ACCENTS = {
    14: r"\overrightarrow", 31: r"\vec", 12: r"\underline", 13: r"\overline",
}


class MTEFError(ValueError):
    """MTEF 结构不合法。"""


class MTEFTruncated(MTEFError):
    """数据提前结束。真实样本里有字段不全的公式，必须降级而不是中断整批。"""


class Node:
    """公式结构树的一个节点。"""

    __slots__ = ("kind", "text", "children", "selector", "variation",
                 "options", "typeface", "code", "size", "v3")

    def __init__(self, kind: str, v3: bool = False):
        self.kind = kind
        self.text = ""
        self.children: list["Node"] = []
        self.selector = 0
        self.variation = 0
        self.options = 0
        self.typeface: int | None = None
        self.code = 0
        self.size = 0
        self.v3 = v3

    def __repr__(self) -> str:
        if self.kind == "char":
            return f"<char {self.code:#06x}>"
        return f"<{self.kind} sel={self.selector} var={self.variation:#x}>"


class _Reader:
    def __init__(self, data: bytes, start: int):
        self.d = data
        self.i = start

    @property
    def eof(self) -> bool:
        return self.i >= len(self.d)

    @property
    def left(self) -> int:
        return len(self.d) - self.i

    def need(self, n: int) -> None:
        if self.i + n > len(self.d):
            raise MTEFTruncated(f"需要 {n} 字节，只剩 {self.left}")

    def u8(self) -> int:
        self.need(1)
        v = self.d[self.i]
        self.i += 1
        return v

    def peek(self) -> int:
        self.need(1)
        return self.d[self.i]

    def u16(self) -> int:
        self.need(2)
        v = struct.unpack_from("<H", self.d, self.i)[0]
        self.i += 2
        return v

    def s16(self) -> int:
        self.need(2)
        v = struct.unpack_from("<h", self.d, self.i)[0]
        self.i += 2
        return v

    def s8(self) -> int:
        v = self.u8()
        return v - 256 if v >= 128 else v

    def take(self, n: int) -> bytes:
        if n <= 0:
            return b""
        v = self.d[self.i:self.i + n]
        self.i += len(v)
        return v


def _is_v5(data: bytes) -> bool:
    """版本字节判据：5 = MTEF v5，3 = MTEF v3。

    不能靠「试哪种能解析成功」来猜：两种布局在垃圾数据上都能"成功"解出
    一些东西，猜错会安静地产生错公式。
    """
    return bool(data) and data[0] >= 5


def parse(data: bytes) -> Node:
    """MTEF 字节 → 结构树。"""
    if len(data) < 6:
        raise MTEFError("MTEF 太短")
    if _is_v5(data):
        return _parse_v5(data)
    return _parse_v3(data)


def _parse_v5(data: bytes) -> Node:
    """v5：跳过变长头部后解析记录流。

    头部结构（实测字节反推，与 WIRIS 文档一致）：

        [0] version       = 5
        [1] platform      = 1
        [2] product       = 0
        [3] product ver   = 6
        [4] product sub   = 9
        [5..] application key，以 0x00 结尾的 ASCII（如 "DSMT6"）
        [..] 0x00 0x00
        [..] 编码名 / 字体名列表：每条是「1 字节长度 + 字符串」

    最后那个字符串列表最容易看错：`0x13` 看着像记录 tag（19 = FONT_DEF），
    实际上是**后面字符串的字节长度**（`WinAllBasicCodePages` 正好 19 字节）。

    不能按固定偏移切，也不能只按「找 0x00 之后」切——字符串列表里就有
    大量 0x00 分隔。现在的做法是取多个候选起点各解析一遍，按
    **解出字符数**打分选最好的那个（见 `_content_score`）。
    """
    best_node: Node | None = None
    best_score = -1
    fallback: Node | None = None
    fallback_score = -1

    for pos in _v5_candidates(data):
        r = _Reader(data, pos)
        try:
            node = _v5_body(r)
        except MTEFError:
            continue
        score = _content_score(node)
        if not r.eof:
            score -= min(r.left, 200)

        if score > fallback_score:
            fallback_score = score
            fallback = node

        if _renders_empty(node):
            continue
        if score > best_score:
            best_score = score
            best_node = node

    if best_node is not None:
        return best_node
    return fallback if fallback is not None else Node("line")


def _renders_empty(node: Node) -> bool:
    """这个候选解析结果渲染后是否为空。

    单独抽出来是为了把异常也当成「空」：内部渲染可能在畸形树上抛
    `IndexError`/`KeyError`，那些候选本来就不该胜出，但**不能让异常
    冒出去打断整批导入**——实测一次未捕获异常就让整个语料扫描崩溃。

    「渲染后」用的是与最终输出一致的清理流程：清掉开头残留之后还剩什么。
    只看 `_latex_of` 会把 `Ȁ()` 这种「清理后为空」的候选误判成有内容，
    于是它挤掉真正解出字符的候选——实测一批单字符公式（如 `y`）因此被判空。
    """
    try:
        cleaned = _strip_leading_residue(_latex_of(node).strip())
    except (IndexError, KeyError, ValueError, TypeError, RecursionError):
        return True
    return cleaned == ""


def _v5_candidates(data: bytes) -> list[int]:
    """v5 记录流可能的起点。

    头部结构（实测字节反推）：

        [0..4] version, platform, product, prodver, prodsub
        [5..]  application key，"DSMT6" 之类，0x00 结尾
        [..]   0x00
        [..]   编码名 / 字体名列表，每条 = 0x11 + 长度 + 名称
               编码名是普通长度前缀（无 0x11），如 0x13 "WinAllBasicCodePages"
        然后进入记录流（必然以 LINE=0x01 开头）

    `0x11` 是 FONT_DEF 标记，不是长度——`0x11 05 "Times"` 表示
    「字体名长 5」。把它当长度会读成 17 字节，直接越过下一条。

    候选起点取三路：按上面的规则逐条跳过后的位置、全文里的每个
    `LINE` 位置、以及它们的邻近字节。最后按解出的字符数打分挑选
    （见 `_content_score`）。
    """
    out: list[int] = []

    pos = 5
    while pos < len(data) and data[pos] != 0x00:
        pos += 1
    while pos < len(data) and data[pos] == 0x00:
        pos += 1

    walk = pos
    for _ in range(200):
        if walk >= len(data):
            break
        out.append(walk)
        if data[walk] == 0x11 and walk + 1 < len(data):
            size = data[walk + 1]
            walk += 2 + size
        else:
            size = data[walk]
            if size == 0 or walk + 1 + size >= len(data):
                break
            walk += 1 + size
        while walk < len(data) and data[walk] == 0x00:
            walk += 1
    out.append(walk)

    for i in range(5, len(data) - 1):
        if data[i] == T_LINE:
            out.append(i)
            out.append(i + 1)

    for i in range(5, len(data) - 2):
        if data[i] == T_FULL and data[i + 1] in (T_LINE, T_END):
            out.append(i)

    return out


def _content_score(node: Node) -> int:
    """结构树的「像不像公式」打分。

    三条判据，都是从真实错位样本反推出来的：

    1. **按字符计分，不按记录计分。** 错位起点常解出一堆空 LINE，
       记录数很多但没有任何字符。
    2. **可疑码位扣分，不只是不加分。** 错位常把两个字节凑成一个
       Latin-1 扩展区或私用区码位（如 `0xEC08`）。如果只给 0 分，
       一段「1 个真字符 + 3 个假字符」的错位结果反而会赢过
       「1 个真字符」的正确结果。
    3. **空模板不加分。** 头部末尾常残留空围栏模板，加成会误导。
    """
    score = 0
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.kind == "char":
            code = cur.code
            if 0x20 <= code < 0x2500:
                score += 3
            elif 0x2500 <= code <= 0x2FFF:
                score += 1
        elif cur.kind == "tmpl":
            score += 2
        stack.extend(cur.children)
    return score



def _skip_v5_embell(r: "_Reader") -> None:
    """跳过 embellishment 列表（上划线、波浪线等装饰）。

    结构：count(1) + count × (tag(1) + options(1))。不跳过会让后续记录错位。
    """
    if r.eof:
        return
    count = r.u8()
    for _ in range(count):
        if r.eof:
            return
        r.u8()
        r.u8()

def _skip_non_struct(r: "_Reader", tag: int) -> None:
    """跳过与公式结构无关的记录（字体表、颜色、尺规、编码表）。

    这些记录**没有 options 字节**——把 `RULER`/`SIZE`/`COLOR`/`FONT_DEF`
    当成带 options 的记录去读，会多吞一个字节，后面整条流全部错位。

    实测 `oleObject110.bin`（297 字节）就卡在 `COLOR(15)`：它在
    `WITH_OPTIONS` 与 `NO_PAYLOAD` 之外，旧代码直接 `break`，
    于是这条公式解出空串。同类「解出空树」的有 201 个。
    """
    if tag == T_RULER:
        if not r.eof:
            count = r.u8()
            r.take(max(0, count) * 2)
        return
    if tag == T_FSTYLE:
        r.take(8)
        return
    if tag == T_SIZE:
        if not r.eof:
            r.u8()
        return
    if tag == T_COLOR:
        if not r.eof:
            r.u8()
        return
    if tag == T_FONT_DEF:
        if not r.eof:
            size = r.u8()
            r.take(size)
        return
    if tag == T_ENCODING_DEF:
        if not r.eof:
            size = r.u8()
            r.take(size)


def _v5_body(r: _Reader) -> Node:
    """解析记录流，返回根 LINE。"""
    root = Node("line")
    stack: list[Node] = [root]

    while not r.eof:
        tag = r.u8()

        if tag >= 100:
            length = tag - 100
            r.take(length)
            continue

        if tag in NO_PAYLOAD:
            if tag == T_END:
                if len(stack) > 1:
                    stack.pop()
                if len(stack) == 1 and r.eof:
                    break
            continue

        if tag not in WITH_OPTIONS:
            if tag in NON_STRUCT:
                _skip_non_struct(r, tag)
                continue
            break

        opts = r.u8()

        if tag == T_LINE:
            node = Node("line")
            node.options = opts
            if opts & OPT_NUDGE:
                r.s16()
                r.s16()
            if opts & OPT_LINE_LSPACE:
                r.u8()
            stack[-1].children.append(node)
            stack.append(node)
            continue

        if tag == T_CHAR:
            node = Node("char")
            node.options = opts
            if opts & OPT_NUDGE:
                r.s16()
                r.s16()
            node.typeface = r.u8()
            if not (opts & OPT_CHAR_ENC_NO_MTCODE):
                node.code = r.u16()
            if opts & OPT_CHAR_ENC_CHAR16:
                r.u16()
            elif opts & OPT_CHAR_ENC_CHAR8:
                r.u8()
            if opts & OPT_CHAR_EMBELL:
                _skip_v5_embell(r)
            stack[-1].children.append(node)
            continue

        if tag == T_TMPL:
            node = Node("tmpl")
            node.selector = r.u8()
            first = r.u8()
            if first & 0x80:
                node.variation = (first & 0x7F) | (r.u8() << 8)
            else:
                node.variation = first
            node.options = r.u8()
            if opts & OPT_NUDGE:
                r.s16()
                r.s16()
            stack[-1].children.append(node)
            stack.append(node)
            continue

        if tag == T_PILE:
            node = Node("pile")
            node.options = opts
            if opts & OPT_NUDGE:
                r.s16()
                r.s16()
            stack[-1].children.append(node)
            stack.append(node)
            continue

        if tag == T_MATRIX:
            node = Node("matrix")
            node.options = opts
            rows = r.u8()
            cols = r.u8()
            node.variation = rows
            node.selector = cols
            stack[-1].children.append(node)
            stack.append(node)
            continue

        if tag == T_EMBELL:
            if opts & OPT_NUDGE:
                r.s16()
                r.s16()
            if not r.eof:
                r.u8()
            continue

        if tag == T_RULER:
            if not r.eof:
                count = r.u8()
                r.take(max(0, count) * 2)
            continue

        if tag == T_EQN_PREFS:
            r.take(4)
            continue

        if tag == T_COLOR_DEF:
            r.take(1)
            if not r.eof:
                count = r.u8()
                r.take(max(0, count) * 4)
            continue

        if tag == T_COLOR:
            if not r.eof:
                r.u8()
            continue

        if tag == T_FONT_DEF:
            if r.eof:
                break
            size = r.u8()
            r.take(size)
            continue

        if tag == T_FSTYLE:
            r.take(8)
            continue

        if tag == T_SIZE:
            if not r.eof:
                r.u8()
            continue

        if tag == T_ENCODING_DEF:
            if r.eof:
                break
            size = r.u8()
            r.take(size)
            continue

        break

    return root


V3_SELECTORS = {
    0: "angle", 1: "paren", 2: "brace", 3: "brack", 4: "bar", 5: "dbar",
    6: "floor", 7: "ceiling",
    8: "interval", 9: "interval", 10: "interval", 11: "interval",
    12: "interval",
    13: "root", 14: "fract",
    15: "script",
    16: "ubar", 17: "obar",
    18: "arrow", 19: "arrow", 20: "arrow",
    21: "integ", 22: "integ", 23: "integ", 24: "integ", 25: "integ", 26: "integ",
    27: "hbrace", 28: "hbrace",
    29: "sum", 30: "sum",
    31: "prod", 32: "prod",
    33: "coprod", 34: "coprod",
    35: "union", 36: "inter",
    37: "intop", 38: "sumop",
    39: "lim",
    40: "ldiv",
    41: "sub", 42: "sup", 43: "subsup",
    44: "dirac", 45: "vec",
}

V3_SCRIPT_VARIANTS = {0: "sub", 1: "sup", 2: "subsup", 3: "subsup"}



def _skip_v3_embell_UNUSED(r: "_Reader") -> None:
    """跳过 v3 的 embellishment 列表（上划线、波浪线等装饰）。

    结构：count(1) + count 个 embell 记录。不跳过会让后续记录全部错位，
    而这在纯字符公式上看不出来——只有带装饰的公式才会突然变乱。
    """
    if r.eof:
        return
    count = r.u8()
    for _ in range(count):
        if r.eof:
            return
        r.u8()
        r.u8()

def _parse_v3(data: bytes) -> Node:
    """MTEF v3：单字节标签，低 4 位类型 + 高 4 位选项。

    与 v5 的差异（这是最容易写错的地方）：

    | | v3 | v5 |
    |---|---|---|
    | 记录头 | 1 字节位打包 | 类型字节 + 独立选项字节 |
    | `CHAR` 字符码 | **16 位 MTCode**（选项位可关） | 固定 16 位 |
    | 模板选择器 | 13=根号 14=分数 15=上下标 | 10=根号 11=分数 27~29=上下标 |
    | 上下标 | `tmSCRIPT` + variation 决定 | 三个独立选择器 |

    语料实测 v3 与 v5 各占约一半（338 / 751），两种都必须支持。
    """
    r = _Reader(data, 5)
    root = Node("line", v3=True)
    stack: list[Node] = [root]

    guard = 0
    while not r.eof:
        guard += 1
        if guard > 200000:
            break
        try:
            tag_byte = r.u8()
        except MTEFError:
            break
        tag = tag_byte & 0x0F
        opts = (tag_byte >> 4) & 0x0F

        if tag == T_END:
            if len(stack) > 1:
                stack.pop()
            continue

        if tag == T_LINE:
            node = Node("line", v3=True)
            node.options = opts
            if opts & 0x08:
                r.s16()
                r.s16()
            if opts & 0x02:
                r.u8()
            stack[-1].children.append(node)
            stack.append(node)
            continue

        if tag in (T_CHAR, T_SYM):
            node = Node("char", v3=True)
            node.options = opts
            if opts & OPT_NUDGE:
                r.s16()
                r.s16()
            node.typeface = r.u8()
            node.code = r.u16()
            stack[-1].children.append(node)
            continue

        if tag == T_TMPL:
            node = Node("tmpl", v3=True)
            node.selector = r.u8()
            node.variation = r.u8()
            node.options = r.u8()
            if opts & 0x08:
                r.s16()
                r.s16()
            stack[-1].children.append(node)
            stack.append(node)
            continue

        if tag == T_PILE:
            node = Node("pile", v3=True)
            node.options = opts
            node.selector = r.u8()
            node.variation = r.u8()
            stack[-1].children.append(node)
            stack.append(node)
            continue

        if tag == T_MATRIX:
            node = Node("matrix", v3=True)
            stack[-1].children.append(node)
            stack.append(node)
            continue

        if tag == T_EMBELL:
            if opts & 0x08:
                r.s16()
                r.s16()
            if not r.eof:
                r.u8()
            continue

        if tag == T_RULER:
            count = r.u8()
            r.take(count * 2)
            continue

        if tag == T_FSTYLE:
            r.take(8)
            continue

        if tag == T_SIZE:
            if not r.eof:
                r.u8()
            continue

        if tag in (T_FULL, T_SUB, T_SUB2):
            continue

        if tag == T_SUBSYM:
            r.u8()
            r.u16()
            continue

        break

    return root


SYMBOL_MAP = {
    0x2212: "-", 0x00B1: r"\pm", 0x00D7: r"\times", 0x00F7: r"\div",
    0x2264: r"\le", 0x2265: r"\ge", 0x2260: r"\ne", 0x2248: r"\approx",
    0x221E: r"\infty", 0x221A: r"\sqrt{}", 0x2208: r"\in", 0x2209: r"\notin",
    0x2229: r"\cap", 0x222A: r"\cup", 0x2282: r"\subset", 0x2283: r"\supset",
    0x2220: r"\angle", 0x22A5: r"\perp", 0x2192: r"\to", 0x2190: r"\leftarrow",
    0x21D2: r"\Rightarrow", 0x21D4: r"\Leftrightarrow", 0x2200: r"\forall",
    0x2203: r"\exists", 0x2211: r"\sum", 0x220F: r"\prod", 0x222B: r"\int",
    0x2245: r"\cong", 0x2234: r"\therefore", 0x2235: r"\because",
    0x211D: r"\mathbb{R}", 0x2115: r"\mathbb{N}", 0x2124: r"\mathbb{Z}",
    0x211A: r"\mathbb{Q}", 0x2102: r"\mathbb{C}", 0x2205: r"\emptyset",
    0x22C5: r"\cdot", 0x2026: r"\ldots", 0x22EF: r"\cdots",
    0x2032: "'", 0x2033: "''", 0x2218: r"\circ", 0x2223: "|",
}

GREEK_LOWER = {
    0x03B1: "alpha", 0x03B2: "beta", 0x03B3: "gamma", 0x03B4: "delta",
    0x03B5: "epsilon", 0x03B6: "zeta", 0x03B7: "eta", 0x03B8: "theta",
    0x03B9: "iota", 0x03BA: "kappa", 0x03BB: "lambda", 0x03BC: "mu",
    0x03BD: "nu", 0x03BE: "xi", 0x03BF: "omicron", 0x03C0: "pi",
    0x03C1: "rho", 0x03C2: "varsigma", 0x03C3: "sigma", 0x03C4: "tau",
    0x03C5: "upsilon", 0x03C6: "varphi", 0x03C7: "chi", 0x03C8: "psi",
    0x03C9: "omega", 0x03D5: "phi", 0x03F5: "epsilon",
}

GREEK_UPPER = {
    0x0391: "Alpha", 0x0392: "Beta", 0x0393: "Gamma", 0x0394: "Delta",
    0x0395: "Epsilon", 0x0396: "Zeta", 0x0397: "Eta", 0x0398: "Theta",
    0x0399: "Iota", 0x039A: "Kappa", 0x039B: "Lambda", 0x039C: "Mu",
    0x039D: "Nu", 0x039E: "Xi", 0x039F: "Omicron", 0x03A0: "Pi",
    0x03A1: "Rho", 0x03A3: "Sigma", 0x03A4: "Tau", 0x03A5: "Upsilon",
    0x03A6: "Phi", 0x03A7: "Chi", 0x03A8: "Psi", 0x03A9: "Omega",
}

_LATEX_SPECIAL = {
    "\\": r"\backslash", "{": r"\{", "}": r"\}", "%": r"\%",
    "$": r"\$", "&": r"\&", "#": r"\#", "_": r"\_", "^": r"\^{}",
    "~": r"\sim", "<": "<", ">": ">",
}


def _char_to_latex(code: int) -> str:
    """MTCode → LaTeX。

    MTCode 是 Unicode 的超集：常见区段（ASCII、希腊字母、数学运算符）
    与 Unicode 同码位，直接映射即可；少数私有码位查表。
    """
    if code in SYMBOL_MAP:
        return SYMBOL_MAP[code]
    if code in GREEK_LOWER:
        return "\\" + GREEK_LOWER[code]
    if code in GREEK_UPPER:
        return "\\" + GREEK_UPPER[code]
    if 0x20 <= code < 0x7F:
        ch = chr(code)
        return _LATEX_SPECIAL.get(ch, ch)
    try:
        ch = chr(code)
    except (ValueError, OverflowError):
        return ""
    if ch.isprintable():
        return ch
    return ""


def _latex_of(node: Node) -> str:
    kind = node.kind

    if kind == "char":
        return _char_to_latex(node.code)

    if kind == "line":
        return _line_latex(node)

    if kind == "pile":
        parts = [_latex_of(c) for c in node.children]
        return "".join(p for p in parts if p)

    if kind == "matrix":
        return _matrix_latex(node)

    if kind in ("embell", "embell_list"):
        return ""

    if kind != "tmpl":
        return "".join(_latex_of(c) for c in node.children)

    return _template_latex(node)


def _template_latex(node: Node) -> str:
    sel = node.selector
    var = node.variation

    slots = [c for c in node.children if c.kind == "line"]

    def slot(i: int) -> str:
        return _latex_of(slots[i]) if i < len(slots) else ""

    if node.v3:
        return _template_latex_v3(node, slots)

    if sel == 11:
        head = r"\frac{%s}{%s}" % _fraction_slots(node)
        tail = "".join(_latex_of(c) for c in _script_tail(node, skip_lines=2))
        return head + tail

    if sel == 10:
        if var & 0x01:
            head = r"\sqrt[%s]{%s}" % (slot(0), slot(1))
            tail = "".join(_latex_of(c)
                           for c in _script_tail(node, skip_lines=2))
            return head + tail
        head = r"\sqrt{%s}" % slot(0)
        tail = "".join(_latex_of(c) for c in _script_tail(node, skip_lines=1))
        return head + tail

    if sel in FENCE_SPECS:
        left, right = FENCE_SPECS[sel]
        content = _fence_content(node, _seal(left), _seal(right))
        inner = "".join(_latex_of(c) for c in content)
        if sel in (4, 5):
            lf = left if (var & FENCE_L or not var) else ""
            rf = right if (var & FENCE_R or not var) else ""
            if not lf and not rf:
                return inner
            return lf + inner + rf
        lf = left if (var & FENCE_L or not var) else ""
        rf = right if (var & FENCE_R or not var) else ""
        if not lf and not rf:
            lf, rf = left, right
        return lf + inner + rf

    if sel in (27, 28, 29):
        if sel == 27:
            return "_{%s}" % slot(0)
        if sel == 28:
            head = "^{%s}" % slot(0)
            tail = "".join(_latex_of(c) for c in _script_tail(node))
            return head + tail
        head = "_{%s}^{%s}" % (slot(0), slot(1))
        tail = "".join(_latex_of(c)
                       for c in _script_tail(node, skip_lines=2))
        return head + tail

    if sel in BIG_OPERATORS:
        op = BIG_OPERATORS[sel]
        if slots:
            body = slot(len(slots) - 1)
            limits = "".join(slot(i) for i in range(len(slots) - 1))
            if limits:
                return "%s_{%s}%s" % (op, limits, body)
            return op + body
        return op

    if sel == 23:
        return r"\lim_{%s}%s" % (slot(0), slot(1))

    if sel in (12, 13):
        cmd = ACCENTS[sel]
        return "%s{%s}" % (cmd, slot(0) if slots else "")

    if sel == 14:
        return r"\overrightarrow{%s}" % (slot(0) if slots else "")

    if sel == 24:
        body = slot(0) if slots else ""
        if var & 0x01:
            return r"\overbrace{%s}" % body
        return r"\underbrace{%s}" % body

    if sel == 30:
        return r"\langle %s \rangle" % (slot(0) if slots else "")

    return "".join(_latex_of(c) for c in node.children)


_SEAL_PLAIN = {
    r"\langle": "<", r"\rangle": ">", r"\lfloor": "[", r"\rfloor": "]",
    r"\lceil": "[", r"\rceil": "]", r"\{": "{", r"\}": "}",
    r"\|": "|",
}


def _seal(latex: str) -> str:
    """把围栏的 LaTeX 写法换回单个字符，用于比对 CHAR 记录的码位。"""
    return _SEAL_PLAIN.get(latex, latex)


_EMPTY_BRACE_PAIR = re.compile(r"\{\s*\}\{\s*\}")
_EMPTY_BRACE_ESCAPED = re.compile(r"\\\{\s*\\\}")
_BEFORE_END = re.compile(r"\\\{\s*(?=\\end\{)")
_AFTER_MATRIX = re.compile(r"(\\end\{matrix\})\\\{")


def _fix_matrix_fences(latex: str) -> str:
    """清理矩阵/分段函数里错位的围栏字符。

    实测 `f(x)=\\begin{matrix}...x\\ge1 & \\{\\end{matrix}` ——
    `\\{` 落在 **`&` 之后、`\\end{matrix}` 之前**，是围栏元数据被当成了
    最后一格的内容。留在里面会让括号不配对，整条公式被判不可信。

    两种位置都要清：`\\end{matrix}` 前面、以及紧随其后的 `\\{`。
    """
    out = _BEFORE_END.sub("", latex)
    out = _AFTER_MATRIX.sub(r"\1", out)
    return out


def _fraction_slots(node: Node) -> tuple[str, str]:
    """取分数的分子与分母。

    **不能简单地取前两个 line。** 实测分数有三种存法：

    一、标准两槽：`line(分子)` + `line(分母)`。

    二、**只有一个 line，里面再套一个 line**：
        `line[ x, ^{2}, line(4) ]`。真值是 `x²/4`——
        外层 line 里除嵌套 line 之外的部分是分子，嵌套 line 是分母。
        这种占多数，实测 `x²/a²+y²/b²=1` 全系列都是这个形态。

    三、第二个槽为空：`line(分子)` + `line(空)`，真分母在模板外面的
        兄弟位置（由 `_needs_extra_slot` 处理）。
    """
    lines = [c for c in node.children if c.kind == "line"]

    if len(lines) == 1:
        outer = lines[0]
        nested = [c for c in outer.children if c.kind == "line"]
        if len(nested) >= 1:
            numer = "".join(_latex_of(c) for c in outer.children
                            if c.kind != "line")
            denom = _latex_of(nested[-1])
            return numer, denom
        return _latex_of(outer), ""

    if len(lines) >= 2:
        return _latex_of(lines[0]), _latex_of(lines[1])

    return "", ""


_LEADING_ESCAPED_BRACE = re.compile(r"^\\\{")
_TRAILING_ESCAPED_BRACE = re.compile(r"\\\{\s*$")


def _matrix_latex(node: Node) -> str:
    """矩阵/分段函数。

    实测分段函数存成 `tmpl(brace)` → `line` → `matrix` → `line`，
    而围栏字符 `{` 会作为 matrix 子树的最后一个字符出现。它是围栏元数据。
    """
    rows: list[str] = []
    for child in node.children:
        text = _latex_of(child)
        if text.strip():
            rows.append(text)
    if not rows:
        return ""
    rows[-1] = _strip_trailing_fence(rows[-1])
    body = " & ".join(r for r in rows if r.strip())
    if not body.strip():
        return ""
    return r"\begin{matrix}" + body + r"\end{matrix}"


def _balance_escaped_braces(latex: str) -> str:
    """补齐被截断的集合括号。

    实测一类公式解出 `\\{n\\in Z|-1` ——开头有 `\\{`，结尾的 `\\}` 丢了。
    原因是记录流末尾的 `END` 记录缺失，最后一个子对象没被收进树里。

    这类「只缺右边」的情况可以安全补齐：`\\{` 的数量比 `\\}` 多一个时，
    在末尾补一个 `\\}`。反过来的情况（多一个 `\\}`）直接删掉末尾那个。

    不做更复杂的推断：缺两个以上的说明结构已乱，交给守卫判不可信。
    """
    opens = latex.count(r"\{")
    closes = latex.count(r"\}")
    if opens == closes + 1 and opens > 0:
        return latex + r"\}"
    if closes == opens + 1 and closes > 0:
        idx = latex.rfind(r"\}")
        return latex[:idx] + latex[idx + 2:]
    return latex
    """矩阵/分段函数。

    实测分段函数存成 `tmpl(brace)` → `line` → `matrix` → `line`，
    而围栏字符 `{` 会作为 matrix 子树的**最后一个字符**出现。
    它是围栏元数据，留在里面会输出
    `\\begin{matrix}...\\{\\end{matrix}`，括号不配对。

    只在「末尾且前面还有内容」时剔除，避免误删正文里的花括号。
    """
    rows: list[str] = []
    for child in node.children:
        text = _latex_of(child)
        if text.strip():
            rows.append(text)
    if not rows:
        return ""
    rows[-1] = _strip_trailing_fence(rows[-1])
    body = " & ".join(r for r in rows if r.strip())
    if not body.strip():
        return ""
    return r"\begin{matrix}" + body + r"\end{matrix}"


def _strip_trailing_fence(text: str) -> str:
    """去掉结尾的孤立围栏字符（`{`、`}`、`(`、`)` 的转义写法）。"""
    for token in (r"\{", r"\}", r"\left\{", r"\right\}"):
        if text.endswith(token) and len(text) > len(token):
            return text[: -len(token)].rstrip()
    return text
    """取分数的分子与分母。

    **不能简单地取前两个 line。** 实测分数有三种存法：

    一、标准两槽：`line(分子)` + `line(分母)`。

    二、**只有一个 line，里面再套一个 line**：
        `line[ x, ^{2}, line(4) ]`。真值是 `x²/4`——
        外层 line 里除嵌套 line 之外的部分是分子，嵌套 line 是分母。
        这种占多数，实测 `x²/a²+y²/b²=1` 全系列都是这个形态。

    三、第二个槽为空：`line(分子)` + `line(空)`，真分母在模板外面的
        兄弟位置（由 `_needs_extra_slot` 处理）。
    """
    lines = [c for c in node.children if c.kind == "line"]

    if len(lines) == 1:
        outer = lines[0]
        nested = [c for c in outer.children if c.kind == "line"]
        if len(nested) >= 1:
            numer = "".join(_latex_of(c) for c in outer.children
                            if c.kind != "line")
            denom = _latex_of(nested[-1])
            return numer, denom
        return _latex_of(outer), ""

    if len(lines) >= 2:
        return _latex_of(lines[0]), _latex_of(lines[1])

    return "", ""


def _line_latex(node: Node) -> str:
    """解析一行里的子节点，处理四类「结构存法与直觉不符」的情况。

    **一、模板槽位被提到兄弟位置。** MathType 有时只给模板一个槽，
    第二个槽（分母、根号内容）作为模板的后继兄弟出现在同一行。
    实测 `P(√3/2, 1/2)` 里的 `√3/2` 存成「根号只含 3」+「紧随一个装着 2 的 line」。

    **二、围栏的左右符号不全。** 集合描述式 `{x | -3<x<3}` 常被存成
    `line[ x, tmpl(bar, 只有左竖线), 3 ]`，末尾再挂一对 `{` `}`。

    **三、末尾的空花括号是结构标记。** 见 `_wrapped_in_braces`。

    **四、空括号对是空模板残留。** `x()` 里的 `()` 来自一个没有任何内容的
    模板占位，不是用户写的括号。实测它让 400 多个公式带上 `()`，
    看起来像缺了函数名，实际只是空壳。判据见 `_is_empty_paren_at`。
    """
    if _wrapped_in_braces(node):
        parts: list[str] = []
        for child in node.children[:-2]:
            if child.kind == "line":
                parts.append(_line_latex(child))
            else:
                parts.append(_latex_of(child))
        return r"\{" + "".join(parts) + r"\}"

    out: list[str] = []
    children = node.children
    i = 0
    while i < len(children):
        if _is_empty_paren_at(children, i):
            i += 2
            continue
        child = children[i]
        if child.kind == "tmpl" and _needs_extra_slot(child):
            following = _next_line(children, i + 1)
            if following is not None:
                out.append(_latex_with_extra(child, following))
                i += 2
                continue
        out.append(_latex_of(child))
        i += 1
    return "".join(out)


def _is_empty_paren_at(children: list[Node], i: int) -> bool:
    """`children[i]` 与 `children[i+1]` 是否构成一个空的 `()`。

    只认同层的相邻 `(` `)` 字符对。它们来自空模板占位：
    实测 `f(x)=...` 会解成 `x()=...`（函数名在更外层丢了），
    而那对括号不是原文里的字符。
    """
    if i + 1 >= len(children):
        return False
    a, b = children[i], children[i + 1]
    return (a.kind == "char" and a.code == 0x28
            and b.kind == "char" and b.code == 0x29)


def _wrapped_in_braces(node: Node) -> bool:
    """这一行末尾是否挂着一对「空花括号」。

    实测形态是 `line[ 正文, '\\{', '\\}' ]` —— 花括号在**末尾**，不是包住
    正文。MathType 用这种方式记录「这一行外面套了集合括号」，而括号字符
    本身被追加在子对象列表尾部。

    照搬会输出 `x|-3<x<|3\\{\\}` 这种畸形结果：竖线跑到内容中间、
    末尾挂一对空花括号。实测 200 个公式因此被判不可信。

    判据：末尾两个子节点分别是 `{` 和 `}`，且前面还有实质内容。
    """
    kids = node.children
    if len(kids) < 3:
        return False
    if kids[-1].kind != "char" or kids[-1].code != 0x7D:
        return False
    if kids[-2].kind != "char" or kids[-2].code != 0x7B:
        return False
    return _has_content(kids[0])


def _script_tail(node: Node, skip_lines: int = 1) -> list[Node]:
    """上标/下标模板里「被误吞进来的后续内容」。

    MathType 的脚本模板只应包含自己的槽位，但实测有公式把紧随的兄弟
    内容（`< 1 . 7`）也放进了脚本的子对象列表。若照搬槽位渲染，
    这些内容会消失——实测 `1.7^{-1/3} < 1.7^{-1/2}` 只剩左半边，
    而且不报任何错。

    判据：前面 `skip_lines` 个 `line` 是脚本槽位，其余子节点属于正文，
    原样接到脚本后面。
    """
    seen = 0
    tail: list[Node] = []
    for child in node.children:
        if child.kind == "line" and seen < skip_lines:
            seen += 1
            continue
        tail.append(child)
    return tail


def _needs_extra_slot(node: Node) -> bool:
    """模板是否缺槽：声明的槽数多于实际的 line 子节点数。

    另一种情况也返回 True：**槽位错位**。实测 `P(√3/2, 1/2)` 里，
    根号被存成「line(3) + line(空)」，真正的分母 2 在后面另一个 line 里。
    这种「第二个槽是空行」的结构同样需要把后面的 line 认作缺失内容。
    """
    if node.v3:
        return False
    lines = [c for c in node.children if c.kind == "line"]
    slots = len(lines)
    if node.selector == 11:
        if slots < 2:
            return True
        return slots == 2 and not _has_content(lines[1])
    if node.selector == 10:
        need = 2 if node.variation & 0x01 else 1
        if slots < need:
            return True
        return slots > 1 and not _has_content(lines[1])
    return False


def _has_content(node: Node) -> bool:
    """这一行有没有实质内容（递归看字符与子模板）。"""
    if node.kind == "char":
        return node.code not in (0x0200,) and node.code >= 0x20
    if node.kind in ("tmpl", "matrix", "pile"):
        return True
    return any(_has_content(c) for c in node.children)


def _next_line(children: list[Node], start: int) -> Node | None:
    for j in range(start, len(children)):
        if children[j].kind == "line":
            return children[j]
        if children[j].kind not in ("char",):
            return None
    return None


_SEAL_PLAIN = {
    r"\langle": "<", r"\rangle": ">", r"\lfloor": "[", r"\rfloor": "]",
    r"\lceil": "[", r"\rceil": "]", r"\{": "{", r"\}": "}",
    r"\|": "|", r"\left(": "(", r"\right)": ")",
}


def _fence_content(node: Node, left: str, right: str) -> list[Node]:
    """取围栏模板的内容，剔除模板自带的围栏字符。

    MathType 在围栏模板的子对象列表末尾，会把左、右围栏字符各存一个
    `CHAR` 记录。它们记录的是「用了哪种括号」，不是正文——
    照搬会输出 `A={-2,-1,0,1,2}` 变成 `A=\\{-2,-1,0,1,2\\{\\}\\}`。

    **比对前必须把 LaTeX 写法还原成单个字符。** 早先直接拿 `\\{`（两个字符）
    去比，长度检查 `len(left) != 1` 立刻返回，于是这条清理从未生效——
    实测 60 个公式带 `\\{\\}`，108 个带 `Ȁ()` 前缀，都因此被判不可信。
    """
    kids = list(node.children)
    lc, rc = _SEAL_PLAIN.get(left, left), _SEAL_PLAIN.get(right, right)
    if len(lc) == 1 and len(rc) == 1:
        if (len(kids) >= 2
                and kids[-1].kind == "char" and kids[-1].code == ord(rc)
                and kids[-2].kind == "char" and kids[-2].code == ord(lc)):
            return kids[:-2]
    return kids


def _latex_with_extra(node: Node, extra: Node) -> str:
    """把缺失的槽补上后渲染模板。"""
    slots = [c for c in node.children if c.kind == "line"]
    filled = slots + [extra]
    if node.selector == 11:
        return r"\frac{%s}{%s}" % (
            _latex_of(filled[0]), _latex_of(filled[1]))
    if node.selector == 10:
        if node.variation & 0x01 and len(filled) >= 2:
            return r"\sqrt[%s]{%s}" % (
                _latex_of(filled[0]), _latex_of(filled[1]))
        return r"\sqrt{%s}" % _latex_of(filled[0])
    return _latex_of(node)
    """取围栏模板的内容，剔除模板自带的围栏字符。

    MathType 在围栏模板的子对象列表末尾，会把左、右围栏字符各存一个
    `CHAR` 记录。它们记录的是「用了哪种括号」，不是正文——
    照搬会输出 `A={x|x=2n+1,n∈Z}` 变成 `...n\\inZ\\{\\}\\}` 这样多一对空花括号。

    判据：末尾成对、且码位等于该模板围栏字符的 `CHAR`。
    只剔末尾，因为正文中间也可能出现同样的括号字符。
    """
    children = list(node.children)
    if len(left) != 1 or len(right) != 1:
        return children
    lc, rc = ord(left), ord(right)
    if (len(children) >= 2
            and children[-1].kind == "char" and children[-1].code == rc
            and children[-2].kind == "char" and children[-2].code == lc):
        return children[:-2]
    return children


def _template_latex_v3(node: Node, slots: list[Node]) -> str:
    """v3 模板。选择器编号与 v5 不同，必须分开处理。

    v3 关键差异：**上下标是同一选择器 15（tmSCRIPT），由 variation 决定**
    是上标、下标还是上下标；而 v5 拆成 27 / 28 / 29 三个。
    把 v3 的 15 当 v5 的 15（积分）处理，就会把上下标变成积分号。

    **v3 的 variation 是 0=上标、1=下标、2/3=上下标**。早先写成
    `{0: "sub", 1: "sup"}`，把 0 与 1 弄反，`cos^{2}x` 解成 `cos_{2}`——
    上标变下标，数学含义完全不同。另一处易错：**只给一个槽时那个槽是上标**
    （下标占位为空时有的写入方直接省略该槽），不能按「第一个槽就是下标」处理。

    **模板槽位之后的内容要接回输出。** MathType 会把紧随模板的兄弟内容
    塞进模板的子对象列表。分式、根号、上下标都会这样，若只渲染槽位就会
    整段静默丢失：
      - 分式 `\\frac{\\sqrt{15}}{3}` 解成 `\\frac{\\sqrt{15}3}`（分母丢失）；
      - 根号 `f(x)=\\sqrt{3}\\sin x+2\\sin^{2}\\frac{x}{2}` 只剩 `f(x)=\\sqrt{3}`；
      - 上下标 `2\\sin^{2}\\frac{x}{2}` 只剩 `2\\sin^{2}`。
    三类都用 `_script_tail()` 把槽位之外的子节点接回末尾。
    """
    sel = node.selector
    var = node.variation
    name = V3_SELECTORS.get(sel, "")

    def slot(i: int) -> str:
        return _latex_of(slots[i]) if i < len(slots) else ""

    if sel == 14:
        if len(slots) >= 2:
            head = r"\frac{%s}{%s}" % (slot(0), slot(1))
            skip = 2
        elif len(slots) == 1:
            head = r"\frac{%s}{%s}" % _fraction_slots(node)
            skip = 1
        else:
            head = r"\frac{}{}"
            skip = 0
        return head + "".join(_latex_of(c) for c in _script_tail(node, skip))

    if sel == 13:
        if var & 0x01:
            head = r"\sqrt[%s]{%s}" % (slot(0), slot(1))
            skip = 2
        else:
            head = r"\sqrt{%s}" % slot(0)
            skip = 1
        return head + "".join(_latex_of(c) for c in _script_tail(node, skip))

    if sel == 15:
        if var & 0x03 == 1:
            head = "_{%s}" % slot(0)
            skip = 1
        elif var & 0x03 == 0:
            if len(slots) > 1:
                head = "_{%s}^{%s}" % (slot(0), slot(1))
                skip = 2
            else:
                head = "^{%s}" % slot(0)
                skip = 1
        else:
            head = "_{%s}^{%s}" % (slot(0), slot(1))
            skip = 2
        return head + "".join(_latex_of(c) for c in _script_tail(node, skip))

    if name in ("angle", "paren", "brace", "brack", "bar", "dbar",
                "floor", "ceiling", "interval"):
        spec = {
            "angle": (r"\langle", r"\rangle"), "paren": ("(", ")"),
            "brace": (r"\{", r"\}"), "brack": ("[", "]"),
            "bar": ("|", "|"), "dbar": (r"\|", r"\|"),
            "floor": (r"\lfloor", r"\rfloor"),
            "ceiling": (r"\lceil", r"\rceil"),
            "interval": (r"\langle", r"\rangle"),
        }[name]
        left, right = spec
        children = _fence_content(node, left, right)
        inner = "".join(_latex_of(c) for c in children)
        return left + inner + right

    if name == "integ":
        return r"\int" + "".join(slot(i) for i in range(len(slots)))
    if name == "sum":
        return r"\sum" + "".join(slot(i) for i in range(len(slots)))
    if name == "prod":
        return r"\prod"
    if name == "coprod":
        return r"\coprod"
    if name == "union":
        return r"\bigcup"
    if name == "inter":
        return r"\bigcap"
    if name == "lim":
        return r"\lim_{%s}" % slot(0)
    if name == "ubar":
        return r"\underline{%s}" % slot(0)
    if name == "obar":
        return r"\overline{%s}" % slot(0)
    if name in ("hbrace",):
        body = slot(0)
        if var & 0x01:
            return r"\overbrace{%s}" % body
        return r"\underbrace{%s}" % body
    if name == "vec":
        return r"\overrightarrow{%s}" % slot(0)
    if name == "dirac":
        return r"\langle %s \rangle" % slot(0)

    return "".join(_latex_of(c) for c in node.children)


_LEADING_JUNK = re.compile(r"^[\u0080-\u024f\u0200-\u02ff\u0300-\u036f]+")
_LEADING_EMPTY = re.compile(r"^(?:\(\s*\)|\[\s*\]|\{\s*\})+")
_EMPTY_BRACE_PAIR = re.compile(r"\{\s*\}\{\s*\}")
_EMPTY_BRACE_ESCAPED = re.compile(r"\\\{\s*\\\}")
_TRAILING_EMPTY = re.compile(r"\{\s*\}\s*$")
_EMPTY_FENCE = re.compile(r"(?:\(\s*\)|\[\s*\])(?=\s*$)")


def _strip_leading_residue(latex: str) -> str:
    """清掉开头由「起点偏移」与「空模板」造成的残留。

    实测两类：

    1. `Ȁ`（U+0200）：记录流起点偏一个字节时，前半个字节被凑成这个码位；
    2. `Ȁ()`：紧跟着一个空括号模板。

    两种都不可能是公式的开头。**必须反复清到稳定**——实测有
    `Ȁ()\\{a_{n}...` 这种，先清掉 `Ȁ` 才露出 `()`，再清才露出正文。
    只清一遍会留下 `()` 让守卫把整条判掉，实测 108 个公式因此丢失。
    """
    prev = None
    cur = latex
    for _ in range(8):
        if cur == prev:
            break
        prev = cur
        cur = _LEADING_JUNK.sub("", cur)
        cur = _LEADING_EMPTY.sub("", cur)
        cur = cur.lstrip()
    return cur


_SUSPICIOUS = [
    re.compile(r"\{(?:\\[A-Za-z]+|[^{}])*\}\{\}"),
    re.compile(r"(?:\\frac|\\sqrt)\{\s*\}"),
    re.compile(r"\\sqrt\[[^\]]*\]\{\s*\}"),
    re.compile(r"\(\)"),
    re.compile(r"\[\]"),
    re.compile(r"\{\}"),
    re.compile(r"\\\{\s*\\\}"),
    re.compile(r"\^\{\s*\}"),
    re.compile(r"_\{\s*\}"),
    re.compile(r"[\ufffd]"),
]

def _known_commands() -> set[str]:
    """全部已知 LaTeX 命令名（不含反斜杠）。

    从本项目所有产出命令表里汇总，而不是靠人再抄一份白名单：
    手写白名单每补一次都会漏下一个，`\\Delta` 就是这么漏掉的
    （`S_{\\DeltaOAB}` 被 KaTeX 当成未定义命令而标红）。
    """
    names: set[str] = set()
    for table in (GREEK_LOWER, GREEK_UPPER):
        names.update(table.values())
    for value in SYMBOL_MAP.values():
        if isinstance(value, str) and value.startswith("\\"):
            names.add(value[1:])
    for value in _LATEX_SPECIAL.values():
        if isinstance(value, str) and value.startswith("\\"):
            names.add(value[1:].rstrip("{}"))
    names.update({
        "alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta",
        "theta", "iota", "kappa", "lambda", "mu", "nu", "xi", "pi",
        "rho", "sigma", "tau", "upsilon", "varphi", "phi", "chi",
        "psi", "omega",
        "Gamma", "Delta", "Theta", "Lambda", "Xi", "Pi", "Sigma",
        "Upsilon", "Phi", "Psi", "Omega", "Alpha", "Beta", "Epsilon",
        "Zeta", "Eta", "Iota", "Kappa", "Mu", "Nu", "Omicron", "Rho",
        "Tau", "Chi",
        "frac", "sqrt", "mathrm", "text", "mathbf", "mathit", "left",
        "right", "begin", "end", "overline", "underline", "vec", "hat",
        "bar", "dot", "ddot", "quad", "qquad", "limits", "binom",
        "forall", "exists", "in", "notin", "subset", "supset",
        "subseteq", "supseteq", "cap", "cup", "emptyset", "varnothing",
        "le", "leq", "ge", "geq", "ne", "neq", "approx", "equiv",
        "sim", "cong", "pm", "mp", "times", "div", "cdot", "to",
        "rightarrow", "leftarrow", "Rightarrow", "Leftarrow",
        "Leftrightarrow", "leftrightarrow", "mapsto", "angle", "perp",
        "parallel", "triangle", "degree", "circ", "therefore",
        "because", "ldots", "cdots", "prime", "infty", "partial",
        "sum", "prod", "int", "mho", "lbrace", "rbrace",
    })
    return {n for n in names if n and n.isalpha()}


_KNOWN_COMMANDS = _known_commands()


def _space_commands(latex: str) -> str:
    """给紧跟字母的 LaTeX 命令补空格。

    实测样本里 `\\forall x\\in R` 会解成 `\\forallx\\inR`——命令名与后面的
    变量粘在一起，KaTeX 会当成未定义的 `\\forallx` 报错。这类结果结构上
    「合法」，守卫拦不住，只能在这里补。

    判据是「已知命令名 + 紧跟字母」，而不是逐个枚举要补的命令：
    枚举法漏掉了 `\\Delta`，导致 `S_{\\DeltaOAB}` 在界面上标红。
    这里按命令全集反查，新增符号自动被覆盖。

    **不能只靠「长度倒序 + 前瞻」一次匹配完成。** 那样会把完整命令拆坏：
    `\\infty` 里 `infty` 分支要求后面跟字母，末尾没有字母于是前瞻失败，
    正则回退到 `in` 分支、把 `fty` 当成后续变量，产出 `\\in fty`——
    KaTeX 里 `fty` 未定义，整条公式标红。`\\int` 同理会变成 `\\in t`。

    做法改成：先按长度从长到短挑选「真正在开头出现的已知命令」，
    选中的命令只要不是另一个更长命令的前缀候选，就补空格，然后跳过它继续。
    这样 `\\infty` 整体被当作一个命令，不会被 `in` 截断。
    """
    if not latex:
        return latex
    ordered = sorted(_KNOWN_COMMANDS, key=len, reverse=True)
    out: list[str] = []
    i = 0
    n = len(latex)
    while i < n:
        if latex[i] != "\\":
            out.append(latex[i])
            i += 1
            continue
        match = ""
        for name in ordered:
            if latex.startswith(name, i + 1):
                match = name
                break
        if not match:
            out.append("\\")
            i += 1
            continue
        end = i + 1 + len(match)
        out.append("\\" + match)
        i = end
        if i < n and latex[i].isascii() and latex[i].isalpha():
            out.append(" ")
    return "".join(out)


def _looks_valid(latex: str) -> bool:
    """LaTeX 结果是否可信。

    **这一层是为了防止「看起来对、其实是错」**。实测有一类公式，
    记录流起点偏移一个字节就能解出结构完整、毫无报错的结果，
    实际含义却完全不同（例如 `P(√3/2, 1/2)` 解成 `P(\\frac{\\sqrt{3}2}{}())`）。

    对考试题来说，错公式比缺公式危险得多：用户扫一眼看到有内容就过了，
    组卷印出来才发现错。所以宁可标记「公式待补」让人补，也不放行可疑结果。

    判据（任一命中即判不可信）：
    - 空的分母/根号内容（`\\frac{}{}`、`\\sqrt{}`）：MathType 不会存这种；
    - 空括号组 `()` `[]` `{}`：同上；
    - 空上下标；
    - 替换字符。

    另外要求括号配对——错位常导致多一个或少一个 `}`。
    """
    if not latex:
        return False
    for pat in _SUSPICIOUS:
        if pat.search(latex):
            return False
    if latex.count(r"\left") != latex.count(r"\right"):
        return False
    if re.search(r"\\right\s*$", latex) or re.search(r"\\left\s*(?=[^(\[{|.]|$)", latex):
        return False
    depth = 0
    for ch in latex:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
    if depth != 0:
        return False
    return True


def to_latex(data: bytes) -> str:
    """MTEF → LaTeX。判不准则返回空串，由调用方放占位符。

    会清掉两类残留，都来自 MathType 的「空模板」与「围栏模板自带的括号字符」：

    1. 开头无效码位（Latin-1 扩展区、`0x0200` 这类）与紧随的空括号组；
    2. 结尾的 `{}` / `()`——围栏模板用它记录括号种类，不是正文。

    清理之后还要过 `_looks_valid`：结构可疑的一律返回空串，不返回
    「看着像公式」的结果。理由见该函数的说明。
    """
    try:
        tree = parse(data)
    except MTEFError:
        return ""
    try:
        latex = _latex_of(tree).strip()
    except MTEFError:
        return ""
    except (IndexError, KeyError, ValueError, TypeError, RecursionError):
        return ""
    latex = _EMPTY_BRACE_PAIR.sub("", latex)
    latex = _EMPTY_BRACE_ESCAPED.sub("", latex)
    latex = _strip_leading_residue(latex)
    latex = _fix_matrix_fences(latex)
    latex = _balance_escaped_braces(latex)
    latex = _EMPTY_FENCE.sub("", latex)
    latex = _TRAILING_EMPTY.sub("", latex)
    latex = _space_commands(latex)
    latex = re.sub(r"\s{2,}", " ", latex)
    if not _looks_valid(latex):
        return ""
    return latex


def describe(node: Node, depth: int = 0) -> list[str]:
    """结构树 → 可读文本，用于排障。"""
    pad = "  " * depth
    if node.kind == "char":
        return [f"{pad}char {node.code:#06x} -> {_char_to_latex(node.code)!r}"]
    if node.kind == "tmpl":
        name = SELECTOR_NAMES.get(node.selector, str(node.selector))
        head = f"{pad}tmpl {name} var={node.variation:#06x}"
    elif node.kind == "pile":
        head = f"{pad}pile"
    elif node.kind == "matrix":
        head = f"{pad}matrix {node.variation}x{node.selector}"
    else:
        head = f"{pad}{node.kind}"
    out = [head]
    for child in node.children:
        out.extend(describe(child, depth + 1))
    return out
