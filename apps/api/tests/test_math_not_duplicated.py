"""公式不该被输出两遍：LaTeX 一次，回退纯文本又一次。

## 缺陷（实测发现的第 9 个拆解缺陷）

`docx_to_bundle` 的遍历用 `_localname()` 判断标签，而它**只取 localname、
丢掉命名空间**。于是 `m:t`（数学文本）与 `w:t`（普通文本）都变成 `t`，
公式里的每个文字片段被当成正文又加了一遍：

    改前：已知等差数列$\\left\\{{a}_{n}\\right\\}$an的公差为$2$2
    改后：已知等差数列$\\left\\{{a}_{n}\\right\\}$的公差为$2$

`an`、`2` 这些是从 `m:t` 抄来的残渣——屏幕上 KaTeX 与原文各渲染一次，
打印出来是乱码。真实试卷实测 23 题里 33 处。

这条缺陷此前被 sPre 的「整块丢弃」掩盖了：sPre 内容消失时，抄来的
纯文本恰好补上了位置，看起来「对」。修好 sPre 后才暴露出来。
"""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from docx_to_bundle import _extract_paragraph, _localname  # noqa: E402

M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def build_para(inner: str) -> ET.Element:
    xml = (f'<w:p xmlns:w="{W_NS}" xmlns:m="{M_NS}">{inner}</w:p>')
    return ET.fromstring(xml)


def omath(inner: str) -> str:
    return f"<m:oMath>{inner}</m:oMath>"


def mrun(text: str) -> str:
    return f"<m:r><m:t>{text}</m:t></m:r>"


def wrun(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'


def test_localname_loses_namespace():
    """`_localname` 确实会丢掉命名空间——这是缺陷的根因，必须记录。"""
    t_w = ET.fromstring(f'<w:t xmlns:w="{W_NS}">x</w:t>')
    t_m = ET.fromstring(f'<m:t xmlns:m="{M_NS}">x</m:t>')
    assert _localname(t_w) == "t"
    assert _localname(t_m) == "t", "两者 localname 相同，光靠它区分不了"


def test_w_t_kept():
    """普通文本仍要保留。"""
    para = build_para(wrun("普通文字"))
    runs = _extract_paragraph(para, rels={}).runs
    texts = [v for kind, v in runs if kind == "text"]
    assert "普通文字" in "".join(texts), runs


def test_math_not_duplicated_as_plain_text():
    r"""公式里的 `m:t` 不能被当成正文再抄一遍。

    构造「文字 + 上标公式 + 文字」，断言 `x` 只在 LaTeX 里出现一次，
    不出现在公式外面的纯文本里。
    """
    inner = (wrun("已知")
             + omath("<m:sSup><m:e>" + mrun("x")
                     + "</m:e><m:sup>" + mrun("2")
                     + "</m:sup></m:sSup>")
             + wrun("的值"))
    runs = _extract_paragraph(build_para(inner), rels={}).runs

    plain = "".join(v for kind, v in runs if kind == "text")
    math = "".join(v for kind, v in runs if kind == "math")

    assert "x" in math, f"公式没解析出来：{runs}"
    assert "x" not in plain, f"公式内容被抄成正文了：{plain!r}"
    assert "2" not in plain, f"上标被抄成正文了：{plain!r}"
    assert plain.strip() == "已知的值", plain


def test_superscript_pre_not_duplicated():
    """前置上下标同理：`C`、`6`、`14` 都只应出现在 LaTeX 里。"""
    inner = (wrun("记作")
             + omath("<m:sPre>"
                     "<m:sub>" + mrun("6") + "</m:sub>"
                     "<m:sup>" + mrun("14") + "</m:sup>"
                     "<m:e>" + mrun("C") + "</m:e>"
                     "</m:sPre>")
             + wrun("的质子数"))
    runs = _extract_paragraph(build_para(inner), rels={}).runs

    plain = "".join(v for kind, v in runs if kind == "text")
    math = "".join(v for kind, v in runs if kind == "math")

    assert "C" in math and "14" in math
    assert "C" not in plain, f"主体被抄成正文：{plain!r}"
    assert plain.strip() == "记作的质子数", plain


def test_multiple_math_in_one_paragraph():
    """一段里多个公式，每个都不该被抄。"""
    inner = (omath("<m:sSup><m:e>" + mrun("a") + "</m:e><m:sup>"
                   + mrun("2") + "</m:sup></m:sSup>")
             + wrun("加")
             + omath("<m:sSup><m:e>" + mrun("b") + "</m:e><m:sup>"
                     + mrun("3") + "</m:sup></m:sSup>"))
    runs = _extract_paragraph(build_para(inner), rels={}).runs
    plain = "".join(v for kind, v in runs if kind == "text")
    assert plain.strip() == "加", f"多个公式都被抄了：{plain!r}"
