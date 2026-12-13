"""公式中和与转换的三个结构性缺陷。

## 这组对应一个真实事故

三份试卷经前处理后产出 `mismatched tag`，Word 完全打不开。根因是
`_neutralize_damaged` 用非贪婪正则切 `<m:oMath>` 块——`.*?` 遇到第一个
`</m:oMath>` 就收尾，而公式里可以嵌套 `m:oMath`（一份试卷 271 个开标签里
有 2 个嵌套），于是切出来的是「外层开 + 内层闭」，替换后留下悬空标签：

    ...〔公式待补〕</w:t></w:r></m:r></m:oMath>
                            ↑ 没有对应开标签

顺着这条线又查出两个独立缺陷：`m:r` 内嵌 `m:oMath` 时被判不可解析、
片段缺命名空间声明时被判不可解析。三者都会让正常公式被标成待补。
"""
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

import omml2latex  # noqa: E402
import revsheaf_prep  # noqa: E402

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"


def _docx(path: Path, body: str) -> Path:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W}" xmlns:m="{M}"><w:body>'
        + body
        + "</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
            'content-types"><Default Extension="xml" '
            'ContentType="application/xml"/></Types>')
        z.writestr("word/document.xml", document)
    return path


def _damaged_formula() -> str:
    """一条确定会被判损坏的公式（含 `rrow` 残骸）。"""
    return (
        "<m:oMath><m:r><m:t>rrow</m:t></m:r></m:oMath>"
    )


def test_nested_omath_does_not_break_xml(tmp_path):
    r"""嵌套 `m:oMath` 时中和后必须仍是合法 XML。

    这是事故的直接复现。外层公式里嵌一个内层公式，外层含损坏标记，
    中和后应当整块变成占位符，且 XML 结构完好。

    旧写法（非贪婪正则）会切在「外层开 + 内层闭」，留下
    `</m:r></m:oMath>` 悬空，`ET.fromstring` 报 mismatched tag。
    """
    body = (
        "<w:p><m:oMath><m:r><m:t>rrow</m:t></m:r>"
        "<m:oMath><m:r><m:t>-1</m:t></m:r></m:oMath>"
        "</m:oMath></w:p>"
    )
    source = _docx(tmp_path / "nested.docx", body)

    with zipfile.ZipFile(source) as z:
        before = z.read("word/document.xml").decode("utf-8")
    ET.fromstring(before)

    result = revsheaf_prep._neutralize_damaged(source)
    assert result is not None, "中和返回 None"

    with zipfile.ZipFile(result) as z:
        after = z.read("word/document.xml").decode("utf-8")

    ET.fromstring(after)
    assert revsheaf_prep.PLACEHOLDER in after


def test_span_scanner_pairs_by_depth():
    r"""区间扫描按深度配对，不是按「第一个闭标签」。

    三个公式、其中第一个嵌套一个内层，应扫出 2 个区间——
    嵌套的内层属于外层，不单独成区间。
    """
    xml = (
        "<m:oMath><m:oMath></m:oMath></m:oMath>"
        "<m:oMath></m:oMath>"
    )
    spans = revsheaf_prep._omath_spans(xml)
    assert len(spans) == 2, f"应扫出 2 个区间，实际 {len(spans)}"
    assert spans[0] == (0, 38)
    assert xml[spans[0][0]:spans[0][1]] == (
        "<m:oMath><m:oMath></m:oMath></m:oMath>")
    assert spans[1] == (38, 57)


def test_span_scanner_ignores_self_closing():
    """自闭合的空公式不产生区间，也不打乱深度。"""
    xml = "<m:oMath/><m:oMath></m:oMath>"
    spans = revsheaf_prep._omath_spans(xml)
    assert len(spans) == 1
    assert spans[0] == (10, 29)
    assert xml[spans[0][0]:spans[0][1]] == "<m:oMath></m:oMath>"


def test_run_with_nested_omath_is_converted():
    r"""`m:r` 里直接嵌 `m:oMath` 时要去转内层，不能返回空串。

    上游会产出这种畸形写法（`m:r` 没有 `m:t`，而是包了一整个 `m:oMath`）。
    早期只找 `m:t`，取不到就返回空串，于是整条公式变成空、抛
    `Unsupported("empty")` 被判损坏——实测一份试卷里有 2 处，
    内容是 `-1`，本身完全正常。
    """
    block = (
        f'<m:oMath xmlns:m="{M}" xmlns:w="{W}">'
        "<m:r><m:rPr/><w:rPr/>"
        "<m:oMath><m:r><m:t>-</m:t></m:r>"
        "<m:r><m:rPr><m:nor/></m:rPr><m:t>1</m:t></m:r></m:oMath>"
        "</m:r></m:oMath>"
    )
    got = omml2latex.omml_to_latex(block)
    assert got == "-1", f"应转出 -1，实际 {got!r}"


def test_missing_namespace_is_declared():
    r"""片段缺命名空间声明时要补上，不能判成不可解析。

    调用方可能只截出一段 `<m:oMath>`（损坏检测就是这么做的），
    而 `w14`、`mc` 这些前缀声明留在原文档的根节点上。孤立出来就是
    `unbound prefix`——实测一份试卷里 17 条正常公式因此被标成待补。
    """
    block = (
        f'<m:oMath xmlns:m="{M}" xmlns:w="{W}">'
        "<m:r><w:rPr><w14:textFill>"
        '<w14:solidFill><w14:schemeClr w14:val="tx1"/>'
        "</w14:solidFill></w14:textFill></w:rPr>"
        "<m:t>x</m:t></m:r></m:oMath>"
    )
    got = omml2latex.omml_to_latex(block)
    assert got == "x", f"应转出 x，实际 {got!r}"


def test_duplicate_close_delimiter_in_content_is_trimmed():
    r"""`m:d` 的 `endChr` 为空、内容末尾又留了闭合括号时要去重。

    实测形态：

        <m:dPr><m:begChr m:val="{"/><m:endChr m:val=""/></m:dPr>
        <m:e>… <m:r><m:t>}</m:t></m:r></m:e>

    转出来是 `\left\{x|-1<x<2\}\right.`——`\}` 与 `\right.` 撞在一起，
    花括号账面失衡被判损坏。那个末尾的 `}` 本来就由 `\right.` 承担。
    """
    block = (
        f'<m:oMath xmlns:m="{M}" xmlns:w="{W}">'
        "<m:r><m:t>A=</m:t></m:r>"
        '<m:d><m:dPr><m:begChr m:val="{"/><m:endChr m:val=""/></m:dPr>'
        "<m:e><m:r><m:t>x|-1&lt;x&lt;2</m:t></m:r>"
        "<m:r><m:t>}</m:t></m:r></m:e></m:d></m:oMath>"
    )
    got = omml2latex.omml_to_latex(block)
    assert got == "A=\\left\\{x|-1<x<2\\right.", got
    assert "\\\\right" not in got, f"右定界符前多了反斜杠：{got!r}"
    assert not revsheaf_prep._is_damaged(got)


def test_trimming_does_not_break_matrix_close():
    r"""去重不能把 `\end{matrix}` 的收尾也删掉。

    收紧后的判据是「删完之后花括号仍配对」才删。分段函数是
    `\left\{\begin{matrix}…\end{matrix}\right.`——末尾那个 `}` 是
    `\end{matrix` 的，删掉就变成 `\end{matrix\right.`，反而坏得更明显。

    这里用真实分段函数结构：`m:d` + `m:m`（矩阵），矩阵最后一行以
    `\end{matrix}` 收尾。
    """
    block = (
        f'<m:oMath xmlns:m="{M}" xmlns:w="{W}">'
        "<m:r><m:t>G=</m:t></m:r>"
        '<m:d><m:dPr><m:begChr m:val="{"/><m:endChr m:val=""/></m:dPr>'
        "<m:e><m:m><m:mr><m:e><m:r><m:t>x</m:t></m:r></m:e></m:mr>"
        "</m:m></m:e></m:d></m:oMath>"
    )
    got = omml2latex.omml_to_latex(block)
    assert got.endswith("\\right."), got
    assert "\\end{matrix}" in got, f"matrix 收尾被删掉了：{got!r}"
    assert not revsheaf_prep._braces_unbalanced(got), f"失衡：{got!r}"


@pytest.mark.parametrize("body,expect_valid", [
    ("<m:oMath><m:r><m:t>x</m:t></m:r></m:oMath>", True),
])
def test_healthy_formula_untouched_by_neutralize(tmp_path, body, expect_valid):
    """没有损坏时不产出 `_修复.docx`，直接返回原件。"""
    source = _docx(tmp_path / "healthy.docx", f"<w:p>{body}</w:p>")
    result = revsheaf_prep._neutralize_damaged(source)
    assert result == source
