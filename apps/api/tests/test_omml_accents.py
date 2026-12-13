"""OMML（Word 原生公式）→ LaTeX 的重音映射。

## 这组测试对应的问题

`omml2latex` 的 `acc` 分支用一张 `m:chr → LaTeX 命令` 表。表的缺口会抛
`Unsupported`，调用方据此把整条公式退回视觉识别——对已开视觉识别的环境
只是慢一点，对纯文字链路就是**公式直接丢失**。

向量箭头踩过这个坑：Word 存 `m:acc` 时 `m:chr` 用的是 **U+20D7**
（COMBINING RIGHT ARROW ABOVE，组合用右箭头），而不是 U+2192（`→`，
普通箭头符号）。只映射 U+2192 时，所有向量都会抛 `Unsupported`。

另有一个变体 **U+20D1**（COMBINING RIGHT HARPOON ABOVE，组合用右鱼叉），
部分模板与旧文档用它，视觉上同为上方箭头。

## 判据

1. 两个码位都要转成 `\\vec`；
2. 原有映射不能因此失效（回归）；
3. **未映射字符仍须抛 `Unsupported`**——这条最重要：静默产出一个错的
   或空的 LaTeX，比明确失败危险得多，因为下游分不清「这题没公式」和
   「公式转坏了」。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

import omml2latex  # noqa: E402

NS = ('xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
      'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"')


def omath(inner: str) -> str:
    return f"<m:oMath {NS}>{inner}</m:oMath>"


def acc(chr_value: str, body: str = "a") -> str:
    """造一个带指定重音字符的 OMML 片段。"""
    return omath(
        "<m:acc><m:accPr>"
        f'<m:chr m:val="{chr_value}"/>'
        "</m:accPr>"
        f"<m:e><m:r><m:t>{body}</m:t></m:r></m:e></m:acc>"
    )


@pytest.mark.parametrize("cp,label", [
    (0x20D7, "COMBINING RIGHT ARROW ABOVE"),
    (0x20D1, "COMBINING RIGHT HARPOON ABOVE"),
    (0x2192, "RIGHTWARDS ARROW"),
])
def test_vector_arrow_converts_to_vec(cp, label):
    """所有已知的向量箭头码位都要转成 `\\vec`。

    U+20D7 是 Word 实际写入的那个；只映射 U+2192 会让全部向量公式失败。
    """
    got = omml2latex.omml_to_latex(acc(chr(cp), "a"))
    assert got == r"\vec{a}", f"U+{cp:04X}（{label}）转成了 {got!r}"


def test_vector_arrow_wraps_the_body_not_the_whole_expression():
    """`\\vec` 只包住重音作用的那一项。

    包错范围不会报错，只会让渲染出来的箭头盖到整串式子——这类错误在
    文字层看不出来，必须靠断言形状。
    """
    got = omml2latex.omml_to_latex(acc(chr(0x20D7), "AB"))
    assert got == r"\vec{AB}"
    assert got.count("{") == got.count("}")


@pytest.mark.parametrize("chr_value,expected", [
    ("^", r"\hat{x}"),
    ("~", r"\tilde{x}"),
    ("¯", r"\bar{x}"),
    ("˙", r"\dot{x}"),
    ("¨", r"\ddot{x}"),
    ("ˇ", r"\check{x}"),
    ("˘", r"\breve{x}"),
    ("´", r"\acute{x}"),
    ("`", r"\grave{x}"),
])
def test_existing_accents_still_work(chr_value, expected):
    """加了两行之后，原有重音一个都不能坏。"""
    assert omml2latex.omml_to_latex(acc(chr_value, "x")) == expected


def test_unknown_accent_still_raises():
    """未映射的重音必须抛 `Unsupported`，不能静默放过。

    U+0332（COMBINING LOW LINE，下划线）没有映射。若它被静默接受，
    下游会拿到一条缺了重音的公式，且无从判断这是转换失败还是本来如此。
    """
    with pytest.raises(omml2latex.Unsupported):
        omml2latex.omml_to_latex(acc(chr(0x0332), "q"))


def test_empty_acc_does_not_produce_bare_command():
    """重音元素里没有内容时不能产出孤立的 `\\vec`。

    孤立的命令在 KaTeX 里会渲染成空盒子，看起来像「公式丢了」。
    """
    got = omml2latex.omml_to_latex(
        omath("<m:acc><m:accPr>"
              f'<m:chr m:val="{chr(0x20D7)}"/>'
              "</m:accPr><m:e><m:r><m:t></m:t></m:r></m:e></m:acc>"))
    assert got in (r"\vec{}", ""), f"产出异常：{got!r}"
