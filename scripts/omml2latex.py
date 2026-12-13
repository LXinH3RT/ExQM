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
    t = _find(r, "t")
    if t is None or t.text is None:
        return ""
    text = t.text
    if _rpr_is_bold(r):
        return r"\mathbf{" + escape_text(text) + "}"
    return escape_text(text)


def conv_child(el) -> str:
    """转换 m:e / m:num / m:den / m:sup / m:sub 等容器下的内容。"""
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
        return None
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


def conv_delimiter(el) -> str:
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


def omml_to_latex(xml_fragment: str) -> str:
    """把一段 <m:oMath>...</m:oMath> 转为 LaTeX。抛 Unsupported 表示不支持。"""
    wrapper = xml_fragment
    if not wrapper.strip().startswith("<m:oMath"):
        wrapper = f'<m:oMath xmlns:m="{NS_M}" xmlns:w="{NS_W}">{wrapper}</m:oMath>'
    if "xmlns:m" not in wrapper:
        wrapper = wrapper.replace("<m:oMath", f'<m:oMath xmlns:m="{NS_M}"', 1)
    if "xmlns:w" not in wrapper:
        wrapper = wrapper.replace("<m:oMath", f'<m:oMath xmlns:w="{NS_W}"', 1)
    root = ET.fromstring(wrapper)
    latex = conv_element(root)
    latex = re.sub(r"\s+", " ", latex).strip()
    if not latex:
        raise Unsupported("empty")
    return latex
