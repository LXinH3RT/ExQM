"""RevSheaf 前处理的两类公式损坏识别与还原。

## 这组测试对应的问题

RevSheaf 1.10.x 的 OLE→OMML 会把 MathType 的 `\\overrightarrow{AB}` 转成
两段纯文本，拼起来是 `aoverrightarrow`——反斜杠与花括号都没了。实测一份
1088 条公式的试卷里 39 条是这种形态，全被标成 `〔公式待补〕`。

另一类是判据本身错：`\\left\\{...\\right.` 这种定界符不对称的写法是合法的
（方程组几乎都这样），却被「`\\left\\{` 与 `\\right\\}` 数量必须相等」
误判成损坏（7 条）。

两者合计 39 条待补，修好后 0 条。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

import revsheaf_prep  # noqa: E402


@pytest.mark.parametrize("broken,expected", [
    ("aoverrightarrow", r"\overrightarrow{a}"),
    ("boverrightarrow", r"\overrightarrow{b}"),
    ("noverrightarrow", r"\overrightarrow{n}"),
    ("aoverleftarrow", r"\overleftarrow{a}"),
    (r"\left|aoverrightarrow\right|", r"\left|\overrightarrow{a}\right|"),
    (r"\frac{1}{2}boverrightarrow", r"\frac{1}{2}\overrightarrow{b}"),
])
def test_bare_command_is_repaired(broken, expected):
    r"""上游转丢的反斜杠要补回来。

    上游把操作数丢进了前一段文本（`a` + `overrightarrow`），所以还原成
    `\overrightarrow{a}` 是保住原意的最短路径。
    """
    assert revsheaf_prep._repair_bare_commands(broken) == expected


@pytest.mark.parametrize("healthy", [
    r"\overrightarrow{AB}",
    r"\vec{a}",
    r"\frac{1}{2}",
    r"x+1",
    r"\left|a\right|",
])
def test_healthy_latex_is_untouched(healthy):
    """已经正常的公式不能被这个还原逻辑改动。

    判据必须是「已知命令名的裸拼写」，不是「看起来像命令」——否则会把
    合法公式改坏，那比漏修更糟。
    """
    assert revsheaf_prep._repair_bare_commands(healthy) == healthy


@pytest.mark.parametrize("latex", [
    r"\left\{\frac{1}{2}\right.",
    r"\therefore \left\{\begin{matrix}a \\ b\end{matrix}\right.",
    r"\left\{\right}x\right\}",
    r"\left(\frac{1}{2}\right)",
    r"U=\left\{1,2,3,4\right\}",
    r"\{x|x^{2}-x-2\le 0\}",
])
def test_left_right_asymmetry_is_not_damage(latex):
    r"""`\\left\\{` 与 `\\right\\}` 数量不等是合法的。

    Word 的定界符对象（`m:d`）会被转换器输出成这种形态——左花括号开、
    右侧用 `.` 表示不显示。早期判据要求二者数量相等，把这类合法公式
    全判成损坏。
    """
    assert not revsheaf_prep._is_damaged(latex), f"误判为损坏：{latex}"


@pytest.mark.parametrize("latex", [
    r"\}",
    r"\{",
    r"U=1,2,3,\}",
    r"\frac{1}{2",
    r"a}b",
    r"\left\{a\right\}+\{b",
])
def test_real_damage_is_still_caught(latex):
    """真损坏仍要抓住——放松判据不能变成「一并放行」。"""
    assert revsheaf_prep._is_damaged(latex), f"漏判为正常：{latex}"


def test_legal_arrow_command_is_not_flagged_as_rrow_damage():
    r"""`\\overrightarrow` 里含 `rrow`，不能因此被当成残骸。

    上游把 `\\rightarrow` 截成字面 `rrow` 之后，判据一度是「含 `rrow`
    就坏」。但 `\\overrightarrow` = `ove` + **`rrow`** + `ightarrow`，
    合法命令名正中间就是这三个字母。不排除它们，向量箭头修好之后仍会
    整批判成损坏（实测 39 条），等于白修。
    """
    for latex in (r"\overrightarrow{a}", r"\overleftarrow{AB}",
                  r"\leftarrow", r"\Rightarrow"):
        assert not revsheaf_prep._is_damaged(latex), f"误伤：{latex}"


def test_rrow_remnant_is_still_caught():
    r"""真正的 `rrow` 残骸仍要抓住。"""
    assert revsheaf_prep._is_damaged(r"|\frac{BC}{AC}\right.rrow\}BC\}")


def test_latex_of_block_applies_the_repair():
    r"""`_latex_of_block` 内部必须真的走一遍还原。

    这条是端点断言：前面那些用例直接调 `_repair_bare_commands`，测不出
    「它有没有被接进转换流程」。第一版就是这个问题——把还原调用删掉，
    25 条测试仍然全绿，因为没有任何一条经过 `_latex_of_block`。
    """
    omml = (
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/'
        'officeDocument/2006/math">'
        "<m:r><m:t>a</m:t></m:r>"
        "<m:r><m:rPr><m:nor/></m:rPr><m:t>overrightarrow</m:t></m:r>"
        "</m:oMath>"
    )
    got = revsheaf_prep._latex_of_block(omml)
    assert "overrightarrow" in got, f"转换结果异常：{got!r}"
    assert got.startswith("\\"), (
        f"没有补回反斜杠，说明还原逻辑没接进 _latex_of_block：{got!r}")
    assert not revsheaf_prep._is_damaged(got), f"还原后仍判损坏：{got!r}"


def test_latex_of_block_marks_unparsable():
    """解析失败仍返回哨兵值，不能被还原逻辑吃掉。"""
    assert revsheaf_prep._latex_of_block("<not-omml>") == "__UNPARSABLE__"


def _omml(*runs: str) -> str:
    ns = ('xmlns:m="http://schemas.openxmlformats.org/'
          'officeDocument/2006/math"')
    return (f"<m:oMath {ns}>" + "".join(runs) + "</m:oMath>")


def _run(text: str, nor: bool = False) -> str:
    prefix = "<m:rPr><m:nor/></m:rPr>" if nor else ""
    return f"<m:r>{prefix}<m:t>{text}</m:t></m:r>"


def test_coefficient_before_arrow_takes_the_following_operand():
    r"""`2` + 箭头 + `b` 要还原成 `2\overrightarrow{b}`。

    MathType 通常写「操作数 + 箭头」（实测 35/39 条），但有一类写「系数 +
    箭头 + 操作数」：系数被标成 `m:nor`（非数学文本），真正的操作数在后面。
    若不区分，箭头会作用到系数上——公式含义就变了。

    判据是「箭头前一段也是 m:nor」且「箭头后一段是数学 run」。
    """
    block = _omml(_run("2", nor=True), _run("overrightarrow", nor=True),
                  _run("b"))
    assert revsheaf_prep._latex_of_block(block) == r"2\overrightarrow{b}"


def test_normal_operand_before_arrow_stays():
    r"""常规写法「操作数 + 箭头」不能被系数规则误改。"""
    block = _omml(_run("a"), _run("overrightarrow", nor=True))
    assert revsheaf_prep._latex_of_block(block) == r"\overrightarrow{a}"


def test_reorder_is_noop_when_pattern_absent():
    """不符合「系数在前」时原样返回，不做任何调整。"""
    import omml2latex

    block = _omml(_run("a"), _run("b"))
    assert omml2latex.reorder_coefficient_arrows(block) == block


@pytest.mark.parametrize("broken,expected", [
    (r"\left|overrightarrowa\right|", r"\left|\overrightarrow{a}\right|"),
    ("overrightarrowa", r"\overrightarrow{a}"),
    ("overrightarrowb", r"\overrightarrow{b}"),
])
def test_command_name_after_operand_is_repaired(broken, expected):
    r"""命令名在前、操作数在后的拆法也要接住。

    上游拆坏时两段顺序并不固定：

        aoverrightarrow      ← 操作数在前（多数）
        overrightarrowa      ← 命令名在前

    第二种以前完全没覆盖——用户报的 `\left|overrightarrowa\right|`
    就是这个形态，产出里仍然是 `overrightarrowa`。

    两种顺序都要还原成 `\overrightarrow{a}`。
    """
    import omml2latex

    assert omml2latex.repair_bare_commands(broken) == expected


def test_repair_runs_inside_the_single_entry_point():
    r"""修复必须挂在 `omml_to_latex` 里，不能只在 revsheaf_prep 那一层。

    ## 这是个真实溢出的漏洞

    修复最初只挂在 `revsheaf_prep._latex_of_block`，而那个函数只做「损坏
    判定」。真正把公式写进 bundle 的是 `docx_to_bundle._extract_paragraph`
    里直接调 `omml_to_latex` 的那一行——它绕过了修复。

    后果很隐蔽：库里照样出现 `aoverrightarrow`（用户报的题 4 就是这样），
    而判定侧认为一切正常、不标记任何待补。

    这条断言只认「修复在 omml_to_latex 内部」，
    避免将来又被挪回某一层调用方。
    """
    import omml2latex

    block = (
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/'
        'officeDocument/2006/math">'
        "<m:r><m:t>a</m:t></m:r>"
        "<m:r><m:rPr><m:nor/></m:rPr><m:t>overrightarrow</m:t></m:r>"
        "</m:oMath>"
    )
    assert omml2latex.omml_to_latex(block) == r"\overrightarrow{a}"

    reversed_block = (
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/'
        'officeDocument/2006/math">'
        "<m:r><m:rPr><m:nor/></m:rPr><m:t>overrightarrow</m:t></m:r>"
        "<m:r><m:t>a</m:t></m:r>"
        "</m:oMath>"
    )
    assert omml2latex.omml_to_latex(reversed_block) == r"\overrightarrow{a}"


def test_docx_to_bundle_uses_the_repairing_entry():
    r"""`docx_to_bundle` 必须走会修复的那个入口。

    它若自行拼接 `conv_element` 之类绕过 `omml_to_latex`，修复就又漏了。
    这条按源码断言，防止将来有人为了「省一次函数调用」改掉。
    """
    text = (Path(revsheaf_prep.__file__).parent / "docx_to_bundle.py"
            ).read_text(encoding="utf-8")
    assert "omml_to_latex(" in text, (
        "docx_to_bundle 没有调用 omml_to_latex，公式不会经过修复")
