"""OMML -> LaTeX 原型转换器（可行性验证用，验证通过后移植为 TypeScript）。

只依赖标准库 xml.etree。设计目标：
1. 结构元素精确映射，不做启发式猜测；
2. 任何无法映射的元素返回 None，由调用方 fallback 视觉识别，绝不产出错误 LaTeX。

## 向量箭头有两个码位，都要认

Word 把向量存成 `m:acc`（重音元素），其 `m:chr` 有两种写法：

- `U+20D7` 组合用右箭头（COMBINING RIGHT ARROW ABOVE），Word 自己插入的
  向量几乎都是这个；
- `U+20D1` 组合用右鱼叉（COMBINING RIGHT HARPOON ABOVE），部分模板与
  旧文档用它，视觉上同为上方箭头。

只认 `→`（U+2192）不够——那是普通箭头符号，不是组合记号，Word 不会用它
表示向量。漏了这两个码位时 `acc` 分支会抛 `Unsupported`，整条公式退回视觉
识别，而这条公式本来是完全可解的。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

NS_M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

M = "{%s}" % NS_M
W = "{%s}" % NS_W


def _tag(el) -> str:
    t = el.tag
    return t.split("}", 1)[1] if "}" in t else t


def _find(el, name):
    return el.find(M + name)


def _findall(el, name):
    return el.findall(M + name)


class Unsupported(Exception):
    pass


CHAR_MAP = {
    "⋅": r"\cdot ", "×": r"\times ", "÷": r"\div ", "±": r"\pm ", "∓": r"\mp ",
    "≤": r"\le ", "≥": r"\ge ", "≠": r"\ne ", "≈": r"\approx ", "≡": r"\equiv ",
    "∞": r"\infty ", "∠": r"\angle ", "△": r"\triangle ", "⊥": r"\perp ",
    "∥": r"\parallel ", "°": r"^{\circ}", "∘": r"^{\circ}", "→": r"\to ",
    "⇒": r"\Rightarrow ", "⇔": r"\Leftrightarrow ", "∈": r"\in ", "∉": r"\notin ",
    "∪": r"\cup ", "∩": r"\cap ", "⊆": r"\subseteq ", "⊂": r"\subset ",
    "∅": r"\varnothing ", "∀": r"\forall ", "∃": r"\exists ", "∵": r"\because ",
    "∴": r"\therefore ", "≌": r"\cong ", "≅": r"\cong ", "∽": r"\sim ",
    "※": r"\text{※}", "−": "-", "–": "-", "—": "-", "∶": ":", "＝": "=",
    "＋": "+", "－": "-", "＊": "*", "／": "/", "（": "(", "）": ")",
    "，": ",", "。": ".", "；": ";", "！": "!", "？": "?", "．": ".",
    "＜": "<", "＞": ">", "｜": "|", "′": "'", "″": "''", "√": r"\sqrt ",
    "π": r"\pi ", "α": r"\alpha ", "β": r"\beta ", "γ": r"\gamma ",
    "θ": r"\theta ", "λ": r"\lambda ", "μ": r"\mu ", "φ": r"\varphi ",
    "ω": r"\omega ", "Δ": r"\Delta ", "Σ": r"\Sigma ", "Ω": r"\Omega ",
}

FUNC_NAMES = {
    "sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan",
    "sinh", "cosh", "tanh", "log", "ln", "lg", "exp", "lim", "max", "min",
    "sup", "inf", "det", "gcd", "deg", "dim", "ker", "arg", "Pr",
}


def escape_text(s: str) -> str:
    """数学文本转义。字母/数字直出，特殊字符走 CHAR_MAP 或转义。"""
    out = []
    for ch in s:
        if ch in CHAR_MAP:
            out.append(CHAR_MAP[ch])
        elif ch in "{}%$#&_":
            out.append("\\" + ch)
        elif ch == "\\":
            out.append(r"\backslash ")
        elif ch == "~":
            out.append(r"\sim ")
        elif ch == "^":
            out.append(r"\hat{}")
        else:
            out.append(ch)
    return "".join(out)


def _rpr_is_bold(r) -> bool:
    rpr = r.find(W + "rPr")
    if rpr is None:
        return False
    b = rpr.find(W + "b")
    return b is not None and b.get(W + "val") not in ("0", "false")


def _rpr_is_italic(r) -> bool:
    rpr = r.find(W + "rPr")
    if rpr is None:
        return True
    i = rpr.find(W + "i")
    if i is None:
        return True
    return i.get(W + "val") not in ("0", "false")


def conv_run(r) -> str:
    """转换一个 `m:r`（run）。

    ## run 里可以再嵌一个公式

    上游转出来的结构里存在这种畸形写法：`m:r` 里没有 `m:t`，而是直接
    嵌了一个完整的 `m:oMath`：

        <m:r><m:rPr><m:sty m:val="p"/></m:rPr><w:rPr>…</w:rPr>
          <m:oMath><m:r><m:t>-</m:t></m:r><m:r>…<m:t>1</m:t></m:r></m:oMath>
        </m:r>

    早期只找 `m:t`，取不到就返回空串，于是整个外层公式变成空、抛
    `Unsupported("empty")` 被判为损坏——实测一份试卷里有 2 处这种写法
    （`-1` 被包在 run 里面）。

    现在：run 里没有 `m:t` 但有 `m:oMath` 时，转去处理内层公式。
    这是能保住原意的读法（`-1` 就是 `-1`），比整条公式标成待补好。
    """
    t = _find(r, "t")
    if t is None or t.text is None:
        inner = _find(r, "oMath")
        if inner is not None:
            return conv_element(inner)
        return ""
    text = t.text
    if _rpr_is_bold(r):
        return r"\mathbf{" + escape_text(text) + "}"
    return escape_text(text)


def conv_child(el) -> str:
    """转换 m:e / m:num / m:den / m:sup / m:sub 等容器下的内容。

    容器缺失时返回空串而不抛异常：OMML 里上下标可省略（如只有下标、
    没有上标），缺一个不该让整条公式变成占位符。
    """
    if el is None:
        return ""
    parts = []
    for child in el:
        name = _tag(child)
        if name in ("ctrlPr", "rPr", "argPr"):
            continue
        parts.append(conv_element(child))
    return "".join(p for p in parts if p)


def conv_element(el) -> str:
    name = _tag(el)
    if name in ("rPr", "ctrlPr", "oMathParaPr"):
        return ""
    if name == "r":
        return conv_run(el)
    if name == "t":
        return escape_text(el.text or "")
    if name in ("e", "num", "den", "sup", "sub", "deg", "fName", "lim", "box"):
        return conv_child(el)
    if name.endswith("Pr"):
        return ""

    if name == "sSup":
        base = conv_child(_find(el, "e"))
        sup = conv_child(_find(el, "sup"))
        return f"{{{base}}}^{{{sup}}}"
    if name == "sSub":
        base = conv_child(_find(el, "e"))
        sub = conv_child(_find(el, "sub"))
        return f"{{{base}}}_{{{sub}}}"
    if name == "sSubSup":
        base = conv_child(_find(el, "e"))
        sub = conv_child(_find(el, "sub"))
        sup = conv_child(_find(el, "sup"))
        return f"{{{base}}}_{{{sub}}}^{{{sup}}}"
    if name == "sPre":
        base = conv_child(_find(el, "e"))
        sub = conv_child(_find(el, "sub"))
        sup = conv_child(_find(el, "sup"))
        return f"_{{{sub}}}^{{{sup}}}{{{base}}}"
    if name == "f":
        num = conv_child(_find(el, "num"))
        den = conv_child(_find(el, "den"))
        return f"\\frac{{{num}}}{{{den}}}"
    if name == "d":
        return conv_delimiter(el)
    if name == "rad":
        deg = _find(el, "deg")
        e = _find(el, "e")
        body = conv_child(e)
        rad_pr = _find(el, "radPr")
        hide_deg = False
        if rad_pr is not None:
            hd = _find(rad_pr, "degHide")
            hide_deg = hd is not None and hd.get(M + "val") in ("1", "on", "true")
        deg_text = conv_child(deg) if deg is not None else ""
        if deg_text.strip() and not hide_deg:
            return f"\\sqrt[{deg_text}]{{{body}}}"
        return f"\\sqrt{{{body}}}"
    if name == "nary":
        return conv_nary(el)
    if name == "func":
        fname = conv_child(_find(el, "fName"))
        e = conv_child(_find(el, "e"))
        fname_s = fname.strip().replace("\\", "")
        if fname_s in FUNC_NAMES:
            return f"\\{fname_s}{{{e}}}"
        return f"{fname}{e}"
    if name == "bar":
        e = conv_child(_find(el, "e"))
        bar_pr = _find(el, "barPr")
        pos = "top"
        if bar_pr is not None:
            p = _find(bar_pr, "pos")
            if p is not None:
                pos = p.get(M + "val", "top")
        return f"\\overline{{{e}}}" if pos == "top" else f"\\underline{{{e}}}"
    if name == "acc":
        e = conv_child(_find(el, "e"))
        acc_pr = _find(el, "accPr")
        chr_ = "^"
        if acc_pr is not None:
            c = _find(acc_pr, "chr")
            if c is not None:
                chr_ = c.get(M + "val", "^")
        cmd = {
            "^": r"\hat", "~": r"\tilde", "¯": r"\bar", "→": r"\vec",
            "\u20d7": r"\vec",
            "\u20d1": r"\vec",
            "˙": r"\dot", "¨": r"\ddot", "ˇ": r"\check", "˘": r"\breve",
            "´": r"\acute", "`": r"\grave",
        }.get(chr_)
        if cmd is None:
            raise Unsupported(f"acc chr {chr_!r}")
        return f"{cmd}{{{e}}}"
    if name == "groupChr":
        e = conv_child(_find(el, "e"))
        return e
    if name in ("limLow", "limUpp"):
        e = conv_child(_find(el, "e"))
        lim = conv_child(_find(el, "lim"))
        return f"\\underset{{{lim}}}{{{e}}}" if name == "limLow" else f"\\overset{{{lim}}}{{{e}}}"
    if name == "m":
        return conv_matrix(el)
    if name == "eqArr":
        rows = [conv_child(e) for e in _findall(el, "e")]
        return r"\begin{aligned}" + r" \\ ".join(rows) + r"\end{aligned}"
    if name == "box":
        return conv_child(el)
    if name == "borderBox":
        return conv_child(_find(el, "e"))
    if name == "phant":
        return conv_child(_find(el, "e"))
    if name == "oMath":
        return conv_child(el)
    raise Unsupported(f"element <{name}>")


def _braces_balanced(latex: str) -> bool:
    r"""分组花括号是否配对。

    只数 `{` `}`，遇到 `\` 就整对跳过（`\{` `\}` 是字面括号，不参与分组）。
    与 `revsheaf_prep._braces_unbalanced` 是同一套判据的轻量版——这里只需要
    「能不能安全地删掉一个尾部字符」这一个判断。
    """
    depth = 0
    index = 0
    length = len(latex)
    while index < length:
        char = latex[index]
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return False
        index += 1
    return depth == 0


def _trim_trailing_closer(body: str, closer: str) -> str | None:
    r"""去掉 `body` 末尾一个闭合括号；不是可删的那种就返回 None。

    ## 两种形态都要处理，但删法不同

    内容里的字面花括号转出来是**转义**形式 `\{` `\}`。所以末尾可能是：

    - 裸 `}` —— 直接删掉；
    - `\}`（转义）—— 连反斜杠一起删，即删 2 个字符；
    - `\{`（转义的开括号）—— **不能删**，它不是闭合括号。

    ## 为什么不能简单 rstrip

    第一版写的是 `body[:-1].rstrip()`。当末尾是 `\}` 时它只删掉 `}`，
    剩下孤零零的 `\`，拼上 `\right.` 就变成 `\\right.`（两个反斜杠），
    渲染出来是个换行符——比原来的问题更糟。

    实测这批数据：`m:d` 的 `endChr` 为空，内容最后一个 run 是字面 `}`，
    转出来是 `\}`，所以要按「转义形态删 2 个字符」处理。
    """
    if not body.endswith(closer):
        return None
    index = len(body) - len(closer)

    backslashes = 0
    probe = index - 1
    while probe >= 0 and body[probe] == "\\":
        backslashes += 1
        probe -= 1

    if backslashes % 2 == 1:
        if closer != "}":
            return None
        return body[: index - 1].rstrip()
    return body[:index].rstrip()


def conv_delimiter(el) -> str:
    """转换 `m:d`（自动括号）。

    ## 内容末尾可能重复一个闭合定界符

    上游转出来的 `m:d` 有时会这样：`endChr` 为空（右侧不显示），但
    **内容里还留着一个字面的闭合括号**：

        <m:dPr><m:begChr m:val="{"/><m:endChr m:val=""/></m:dPr>
        <m:e>… <m:r><m:t>}</m:t></m:r></m:e>

    转出来就是 `\\left\\{x|-1<x<2\\}\\right.`——`\\}` 与 `\\right.` 撞在一起，
    读起来多了一个右括号，而且花括号账面失衡（有 `\\{` 两个闭、一个开）。
    实测一份试卷里有 2 处。

    处理：`endChr` 为空且内容末尾正好是与 `begChr` 配对的闭合字符时，
    把内容末尾那个字符去掉——那个位置本来就由 `\\right.` 承担。
    """
    dpr = _find(el, "dPr")
    beg, end, sep = "(", ")", "|"
    if dpr is not None:
        b = _find(dpr, "begChr")
        e2 = _find(dpr, "endChr")
        s = _find(dpr, "sepChr")
        if b is not None:
            beg = b.get(M + "val", "")
        if e2 is not None:
            end = e2.get(M + "val", "")
        if s is not None:
            sep = s.get(M + "val", "|")
    parts = [conv_child(e) for e in _findall(el, "e")]
    body = (sep or "|").join(parts)

    pairs = {"{": "}", "(": ")", "[": "]", "|": "|"}
    closer = pairs.get(beg)
    if end == "" and closer and body.endswith(closer):
        trimmed = _trim_trailing_closer(body, closer)
        if trimmed is not None and _braces_balanced(trimmed):
            body = trimmed

    lb = {"{": r"\{", "": ".", "|": "|"}.get(beg, beg)
    rb = {"}": r"\}", "": ".", "|": "|"}.get(end, end)
    if beg == "" and end == "":
        return body
    return f"\\left{lb}{body}\\right{rb}"


def conv_nary(el) -> str:
    npr = _find(el, "naryPr")
    chr_ = "∫"
    sub_hide = sup_hide = False
    if npr is not None:
        c = _find(npr, "chr")
        if c is not None:
            chr_ = c.get(M + "val", "∫")
        sh = _find(npr, "subHide")
        sub_hide = sh is not None and sh.get(M + "val") in ("1", "on", "true")
        uh = _find(npr, "supHide")
        sup_hide = uh is not None and uh.get(M + "val") in ("1", "on", "true")
    cmd = {
        "∫": r"\int", "∬": r"\iint", "∭": r"\iiint", "∮": r"\oint",
        "∑": r"\sum", "∏": r"\prod", "∐": r"\coprod",
        "⋃": r"\bigcup", "⋂": r"\bigcap",
    }.get(chr_)
    if cmd is None:
        raise Unsupported(f"nary chr {chr_!r}")
    sub = "" if sub_hide else conv_child(_find(el, "sub"))
    sup = "" if sup_hide else conv_child(_find(el, "sup"))
    e = conv_child(_find(el, "e"))
    out = cmd
    if sub:
        out += f"_{{{sub}}}"
    if sup:
        out += f"^{{{sup}}}"
    return out + " " + e


def conv_matrix(el) -> str:
    rows = _findall(el, "mr")
    body = []
    for row in rows:
        cells = [conv_child(c) for c in _findall(row, "e")]
        body.append(" & ".join(cells))
    return r"\begin{matrix}" + r" \\ ".join(body) + r"\end{matrix}"


_ARROW_NAMES = ("overrightarrow", "overleftarrow")

_RUN = re.compile(r"<m:r>.*?</m:r>", re.S)
_RUN_TEXT = re.compile(r"<m:t[^>]*>(.*?)</m:t>", re.S)


def reorder_coefficient_arrows(block: str) -> str:
    r"""把「系数 + 箭头 + 操作数」的 run 顺序换成「系数 + 操作数 + 箭头」。

    ## 为什么需要

    MathType 把向量写成「操作数 + 箭头」（实测 35 条都是这个顺序），
    所以还原命令名时取箭头**前面**那个字符是对的。

    但有一类是「系数 + 箭头 + 操作数」：

        run1  m:nor  2              ← 系数，被上游标成非数学文本
        run2  m:nor  overrightarrow
        run3  数学   b              ← 真正的操作数

    箭头前面是系数而不是操作数，直接还原会把箭头套到 2 上。

    ## 做法

    把操作数 run 提到箭头前面：`2` + `箭头` + `b` → `2` + `b` + `箭头`。
    转换后文本是 `2boverrightarrow`，`repair_bare_commands` 取前一个字符 `b`，
    得到 `2\overrightarrow{b}`。

    ## 判据

    「箭头前的 run 是 `m:nor`」且「箭头后的 run 不是」。
    前者说明它多半是系数（数学 run 才是正常操作数），后者确认操作数在后面。
    两个条件同时成立才调整，避免误改正常写法。
    """
    runs = list(_RUN.finditer(block))
    if len(runs) < 3:
        return block

    def is_nor(fragment: str) -> bool:
        return "<m:nor/>" in fragment

    def body_of(fragment: str) -> str:
        found = _RUN_TEXT.search(fragment)
        return found.group(1) if found else ""

    pieces: list[str] = []
    cursor = 0
    index = 0
    changed = False
    while index < len(runs):
        run = runs[index]
        fragment = run.group(0)
        text = body_of(fragment)
        is_arrow = any(name in text for name in _ARROW_NAMES)
        if is_arrow and index > 0 and index + 1 < len(runs):
            previous = runs[index - 1]
            following = runs[index + 1]
            if is_nor(previous.group(0)) and not is_nor(following.group(0)):
                pieces.append(block[cursor:run.start()])
                pieces.append(following.group(0))
                pieces.append(fragment)
                cursor = following.end()
                index += 2
                changed = True
                continue
        pieces.append(block[cursor:run.end()])
        cursor = run.end()
        index += 1
    if not changed:
        return block
    pieces.append(block[cursor:])
    return "".join(pieces)


_NAMESPACES = {
    "wpc": "http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "o": "urn:schemas-microsoft-com:office:office",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "m": NS_M,
    "v": "urn:schemas-microsoft-com:vml",
    "wp14": "http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "w": NS_W,
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
}


def _declare_namespaces(fragment: str) -> str:
    r"""给片段补上它用到、但没声明的命名空间前缀。

    ## 为什么需要

    调用方可能只截出一段 `<m:oMath>` 就交给这里（损坏检测就是这么做的）。
    这时片段里若含 `<w14:textFill>`、`<mc:AlternateContent>` 这类元素，
    前缀声明留在了原文档的根节点上，孤立出来就变成 `unbound prefix`，
    `ET.fromstring` 直接抛 `ParseError`。

    后果是那些公式**全都**被判成 `__UNPARSABLE__`——实测一份试卷里 17 条
    正常公式因此被标成待补，而它们本身没有任何问题。

    `docx_to_bundle` 走 `ET.tostring`，序列化时自带声明，不受影响；
    但既然进出都在这个函数里，就统一在这里兜住。

    只补**缺失的**前缀，已有的不动——重复声明同名前缀在 XML 里会报错。
    """
    for prefix, uri in _NAMESPACES.items():
        declaration = f"xmlns:{prefix}="
        if declaration in fragment:
            continue
        if f"<{prefix}:" not in fragment and f" {prefix}:" not in fragment:
            continue
        fragment = fragment.replace(
            "<m:oMath", f'<m:oMath {declaration}"{uri}"', 1)
    return fragment


def omml_to_latex(xml_fragment: str) -> str:
    """把一段 <m:oMath>...</m:oMath> 转为 LaTeX。抛 Unsupported 表示不支持。

    末尾会过一遍 `repair_bare_commands`。**这一步不能省**：RevSheaf 把
    MathType 的 `\\overrightarrow{AB}` 转成 OMML 时会拆成两段纯文本
    （`m:nor` 标记），转出来就是 `aoverrightarrow` 这种读不出原意的东西。
    实测一份 1088 条公式的试卷里 39 条是这种形态。

    放在这里而不是调用方：`omml_to_latex` 是公式转换的唯一入口，
    修复挂在这里，所有路径（拆解产出、损坏判定、自检）自动一致。
    """
    wrapper = reorder_coefficient_arrows(xml_fragment)
    if not wrapper.strip().startswith("<m:oMath"):
        wrapper = f'<m:oMath xmlns:m="{NS_M}" xmlns:w="{NS_W}">{wrapper}</m:oMath>'
    if "xmlns:m" not in wrapper:
        wrapper = wrapper.replace("<m:oMath", f'<m:oMath xmlns:m="{NS_M}"', 1)
    if "xmlns:w" not in wrapper:
        wrapper = wrapper.replace("<m:oMath", f'<m:oMath xmlns:w="{NS_W}"', 1)
    wrapper = _declare_namespaces(wrapper)
    root = ET.fromstring(wrapper)
    latex = conv_element(root)
    latex = re.sub(r"\s+", " ", latex).strip()
    if not latex:
        raise Unsupported("empty")
    return repair_bare_commands(latex)


_BARE_COMMANDS = (
    "overrightarrow", "overleftarrow", "overbrace", "underbrace",
    "widehat", "widetilde", "vec",
)

_BARE_AFTER = re.compile(
    r"(?<!\\)([A-Za-z0-9])(" + "|".join(_BARE_COMMANDS) + r")")
_BARE_BEFORE = re.compile(
    r"(?<!\\)(" + "|".join(_BARE_COMMANDS) + r")([A-Za-z0-9])(?![" +
    "|".join(_BARE_COMMANDS) + r"])")


def repair_bare_commands(latex: str) -> str:
    r"""把被拆散的 LaTeX 命令名拼回去。

    ## 上游怎么把它拆坏的

    RevSheaf 的 OLE→OMML 会把 MathType 的 `\overrightarrow{AB}` 拆成两段
    **纯文本** run（第二段带 `m:nor`），于是 `conv_element` 老老实实按顺序
    拼出来，反斜杠与花括号都没了。实测一份 1088 条公式的试卷里 39 条如此。

    ## 两种拆法都要接住

    拆出来的两段顺序并不固定：

        aoverrightarrow        ← 操作数在前（35 条，占多数）
        overrightarrowa        ← 命令名在前（含 |…| 里那几条）

    先按前一种还原，再处理剩下的后一种。顺序不能反：`aoverrightarrow`
    若先跑「命令名+操作数」那条规则，`a` 会被当成命令名的一部分之外的
    字符而漏掉。

    实测出现过的形态：
        `aoverrightarrow`、`boverrightarrow`、`noverrightarrow`
        `\left|overrightarrowa\right|`

    ## 为什么判据是「已知命令名」

    正常公式里不会有裸露的 `overrightarrow` 这几个字母——真正的命令必须
    以反斜杠开头。所以「前面/后面只有一个字符且都不是反斜杠」时，可以
    断定是上游拆坏的。只处理实测遇到的这几种拼写，不做通用猜测：把
    合法公式改坏比漏修更糟。

    修复方向取「让操作数落进花括号」：
        `aoverrightarrow`      → `\overrightarrow{a}`
        `overrightarrowa`      → `\overrightarrow{a}`
    """
    def after(match: re.Match[str]) -> str:
        operand, name = match.group(1), match.group(2)
        return "\\%s{%s}" % (name, operand)

    def before(match: re.Match[str]) -> str:
        name, operand = match.group(1), match.group(2)
        return "\\%s{%s}" % (name, operand)

    return _BARE_BEFORE.sub(before, _BARE_AFTER.sub(after, latex))
