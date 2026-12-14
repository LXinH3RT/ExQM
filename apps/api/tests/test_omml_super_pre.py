"""`m:sPre`（前置上下标）与公式降级路径。

## 两个缺陷

**一、`m:sPre` 被整块静默丢弃。** 原实现 `return None`，随后被
`conv_child` 的 `if p` 过滤掉。后果是产出「结构合法、含义变了」的 LaTeX：
`^{14}_{6}C` 变成 `C`，且**不触发 `Unsupported`**，调用方没有任何机会
降级成占位符。前置上下标在化学方程式里很常见。

**二、降级时显示成 `[图]` 而不是「公式待补」。** 遇到 `Unsupported` 时
原代码 `result.runs.append(("image", ""))`，经 `Para.plain()` 变成 `[图]`。
用户看到「图」会去找并不存在的插图，而真实原因是公式解析不了。
"""
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from omml2latex import Unsupported, omml_to_latex  # noqa: E402

M_NS = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'


def build(inner: str) -> str:
    return f"<m:oMath {M_NS}>{inner}</m:oMath>"


def test_superscript_pre_is_converted():
    r"""前置上下标必须转成 LaTeX，不能丢弃。

    `^{14}_{6}C` 是碳-14 的标准写法。原实现返回 None → 整块消失，剩下的
    `C` 看起来完全正常，没有任何错误信号。
    """
    xml = build(
        "<m:sPre><m:sPrePr/>"
        "<m:sub><m:r><m:t>6</m:t></m:r></m:sub>"
        "<m:sup><m:r><m:t>14</m:t></m:r></m:sup>"
        "<m:e><m:r><m:t>C</m:t></m:r></m:e>"
        "</m:sPre>")
    latex = omml_to_latex(xml)
    assert "14" in latex, f"上标丢了：{latex!r}"
    assert "6" in latex, f"下标丢了：{latex!r}"
    assert "C" in latex, f"主体丢了：{latex!r}"
    assert latex == r"_{6}^{14}{C}", latex


def test_superscript_pre_without_sup():
    """只有下标时也不能崩，且上标位置留空。"""
    xml = build(
        "<m:sPre>"
        "<m:sub><m:r><m:t>2</m:t></m:r></m:sub>"
        "<m:sup/>"
        "<m:e><m:r><m:t>H</m:t></m:r></m:e>"
        "</m:sPre>")
    latex = omml_to_latex(xml)
    assert "H" in latex and "2" in latex, latex


def test_regular_subsup_still_works():
    """普通上下标不受影响（回归）。"""
    xml = build(
        "<m:sSubSup><m:e><m:r><m:t>x</m:t></m:r></m:e>"
        "<m:sub><m:r><m:t>1</m:t></m:r></m:sub>"
        "<m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSubSup>")
    assert omml_to_latex(xml) == "{x}_{1}^{2}"


def test_missing_container_does_not_crash():
    """容器缺失时返回空串，不抛异常。

    OMML 里上下标可省略，缺一个不该让整条公式失败——那样会变成占位符，
    比少一个上标更糟。
    """
    xml = build(
        "<m:sSubSup><m:e><m:r><m:t>a</m:t></m:r></m:e>"
        "<m:sub><m:r><m:t>n</m:t></m:r></m:sub><m:sup/></m:sSubSup>")
    latex = omml_to_latex(xml)
    assert "a" in latex and "n" in latex


def test_unknown_element_still_raises():
    """真正不支持的元素仍要抛 `Unsupported`，供调用方降级。

    不能为了「不丢内容」把所有异常都吞掉——那样错误信号就没了。
    """
    xml = build("<m:totallyUnknown><m:r><m:t>x</m:t></m:r></m:totallyUnknown>")
    with pytest.raises(Unsupported):
        omml_to_latex(xml)


def test_unsupported_falls_back_to_placeholder_not_image():
    r"""降级必须产出「公式待补」，不能产出 `[图]`。

    这是缺陷二的直接复现：`("image", "")` 经 `Para.plain()` 变成 `[图]`，
    用户会去找并不存在的插图，而真实原因是公式解析不了。
    """
    source = (ROOT / "scripts" / "docx_to_bundle.py").read_text(encoding="utf-8")
    marker = 'except (Unsupported, ET.ParseError):'
    index = source.index(marker)
    snippet = source[index:index + 260]
    assert '("text", FORMULA_PLACEHOLDER)' in snippet, (
        f"Unsupported 分支没有降级成占位符：{snippet}")
    assert '("image", "")' not in snippet, "仍在降级成图片占位"
