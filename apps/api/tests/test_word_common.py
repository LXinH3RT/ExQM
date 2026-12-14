"""`word_common` 共用切题层的单元测试。

这些断言钉住两种格式**共用**的判据。它们存在的理由很具体：
`.doc` 与 `.docx` 各自的读取器可以不同，但切题规则一旦分叉，
同一份卷面会产出不同结果且不报错——所以判据必须钉在这里，
而不是散在两个文件各自的测试里。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from word_common import (  # noqa: E402
    Para,
    Style,
    build_bundle,
    guess_type,
    is_section_heading,
    match_qno,
    split_options,
    strip_qno,
)


def _p(*runs: tuple[str, str], prefix: str = "") -> Para:
    para = Para(runs=list(runs), prefix=prefix)
    para.has_math = any(k == "math" for k, _ in runs)
    para.has_image = any(k == "image" for k, _ in runs)
    return para


def test_prefix_is_part_of_plain():
    """自动编号还原出的题号必须出现在 `plain()` 里。

    切题循环只读 `plain()`，前缀若不在其中，`.docx` 主流形态
    （题号在 `numPr` 里）会被判成「没有题号」并整卷切出 0 题。
    """
    assert _p(("text", "题干"), prefix="7．").plain() == "7．题干"


def test_match_qno_accepts_three_delimiters():
    assert match_qno("12．题干") == "12"
    assert match_qno("12.题干") == "12"
    assert match_qno("12、题干") == "12"
    assert match_qno("第12题 题干") == "12"


def test_match_qno_rejects_decimal_number():
    """`1.5 米` 不是题号——分隔符后紧跟数字时必须落空。"""
    assert match_qno("1.5米长的绳子") is None


@pytest.mark.parametrize("text", [
    "解答题：本大题共 6 小题，共 70 分．",
    "选择题：本大题共12小题，每小题5分",
    "多项选择题（本大题共$2$小题，共$10.0$分）",
    "一、填空题：本大题4小题，每小题5分",
    "一、选择题（每题3分，共30分）",
    "三、解答题（共58分）",
    "二、填空题（每小题3分，共24分）",
])
def test_section_headings_recognized(text):
    assert is_section_heading(text)


def test_section_heading_needs_no_question_number():
    """带题号的段落不是标题，即使它含「共 N 分」。

    放宽「共 N 分」判据后，`6．选择题：下列说法正确的是，共5分` 这类题干
    会命中数量说明而被误判成标题——那样它会被 flush 掉，整道题丢失。
    """
    assert not is_section_heading("6．选择题：下列说法正确的是，共5分")
    assert not is_section_heading("12. 解答题：本大题共3小题，共20分")


@pytest.mark.parametrize("text", [
    "下列说法正确的是（  ）",
    "选择题中正确的个数是（  ）",
    "解答题：本大题共 6 小题，共 70 分．解答应写出文字说明、证明过程或演算步骤，"
    "并且要求每一步都有依据，不能跳步，这一句把长度撑过八十字上限，因此不算标题，"
    "再补一句让它确实超过那八十个字符的长度限制。",
])
def test_non_section_heading_not_matched(text):
    """题干里出现「选择题」不算标题；过长的不算；没有数量说明的不算。"""
    assert not is_section_heading(text)


def test_split_options_short_chain():
    head, options = split_options("题干（  ）\nA．3B．5C．9D．15")
    assert head == "题干（  ）"
    assert options == ["3", "5", "9", "15"]


@pytest.mark.parametrize("count", [5, 6, 8])
def test_split_options_supports_up_to_h(count):
    """选项字母必须支持 A–H。

    原先硬编码 `order = "ABCD"`，`_OPT_MARK` 也只认 A–D，于是五选项的
    多选题里 E 被并进 D：`A．1B．2C．3D．4E．5` → `['1','2','3','4E．5']`。
    这种残缺**体检拦不住**（`len(options) >= 2` 仍成立），题正常进池、
    印出来少一个选项。

    与 `qtypes._looks_multi_answer` 的 A–H 对齐。
    """
    letters = "ABCDEFGH"[:count]
    text = "题干（  ）\n" + "".join(f"{c}．{i+1}" for i, c in enumerate(letters))
    head, options = split_options(text)
    assert head == "题干（  ）"
    assert options == [str(i + 1) for i in range(count)], options


def test_split_options_rejects_letters_mid_sentence():
    """放宽到 A–H 后，句子里的「已知 A．B．都是点」仍不能切出选项。"""
    text = "已知 A．B．都是点，求其距离"
    head, options = split_options(text)
    assert options == []
    assert head == text


def test_split_options_inline_with_stem():
    r"""题干与选项写在同一段时要能切开。

    原判据要求第一个选项标记必须在行首，于是
    `下列说法正确的是（  ）A．1 B．2 C．3 D．4` 整段变题干、
    `options=[]`，随后被判成解答题——题目报废。
    """
    text = "下列说法正确的是（  ）A．1 B．2 C．3 D．4"
    head, options = split_options(text)
    assert options == ["1", "2", "3", "4"], options
    assert head == "下列说法正确的是（  ）"


def test_split_options_inline_needs_three_marks():
    """两个标记不算——一段话里出现 `A．` 与 `B．` 更可能是行文。

    三道护栏之一：链长至少 3。
    """
    text = "题干（  ）A．甲 B．乙"
    head, options = split_options(text)
    assert options == []
    assert head == text


def test_split_options_inline_needs_separator_before_mark():
    """`A．` 前直接是汉字时不算选项（护栏之二）。"""
    text = "已知A．B．C．都是点"
    head, options = split_options(text)
    assert options == []
    assert head == text


def test_split_options_inline_needs_tail_short():
    """最后一项之后不能还剩大段内容，否则那是引用而非选项区（护栏之三）。"""
    text = ("题干（  ）A．1 B．2 C．3 D．4 "
            "然后请再根据上述四个选项讨论一下这道题在各种情况下应该如何求解")
    head, options = split_options(text)
    assert options == []
    assert head == text


def test_split_options_requires_line_start():
    """题干里的「记作 A．B．」不是选项，必须保持整段。"""
    text = "记作 A．B．的形式，求其值"
    head, options = split_options(text)
    assert options == []
    assert head == text


def test_split_options_paren_style_only_when_style_says_so():
    """`（A）` 形态的选项只在整卷风格判定为「括号编号」时才拆。"""
    text = "题干（  ）\n（A）1（B）2（C）3（D）4"
    assert split_options(text)[1] == []
    paren = Style(paren_numbering=True)
    head, options = split_options(text, paren)
    assert options == ["1", "2", "3", "4"]
    assert head == "题干（  ）"


def test_style_detects_paren_numbering_by_option_shape():
    """`（N）` 是题号还是小问，由整卷选项写法决定。

    阈值是「至少 4 个 `（A）` 选项且一个 `A．` 都没有」——真实卷子的选择题
    不会只有两个选项，阈值低一点会把偶然出现的 `（A）` 误当成风格。
    """
    paren_doc = ["（1）题干\n（A）甲（B）乙（C）丙（D）丁",
                 "（2）题干\n（A）甲（B）乙（C）丙（D）丁"]
    dot_doc = ["（1）先化简\nA．甲B．乙C．丙D．丁",
               "（2）再求值\nA．甲B．乙C．丙D．丁"]
    mixed_doc = ["（1）题干\n（A）甲（B）乙（C）丙（D）丁",
                 "说明\nA．甲B．乙C．丙D．丁"]
    assert Style.detect(paren_doc).paren_numbering is True
    assert Style.detect(dot_doc).paren_numbering is False
    assert Style.detect(mixed_doc).paren_numbering is False


def test_style_qno_ignores_paren_when_not_enabled():
    assert Style().qno("（3）题干") is None
    assert Style(paren_numbering=True).qno("（3）题干") == "3"


def test_strip_qno_matches_actual_number():
    assert strip_qno("3．题干内容", "3") == "题干内容"
    assert strip_qno("第3题 题干内容", "3") == "题干内容"
    assert strip_qno("3．题干内容", "4") == "3．题干内容"


@pytest.mark.parametrize("stem,options", [
    ("计算：$1+2$", []),
    ("下列说法正确的是", ["A", "B", "C", "D"]),
    ("填空：____", []),
    ("随机一段话", []),
])
def test_guess_type_only_four_names(stem, options):
    allowed = {"单选题", "多选题", "填空题", "解答题"}
    assert guess_type(stem, options) in allowed


def test_build_bundle_splits_on_prefix_without_literal_number():
    """题号只在前缀里时也要能切题——这是 `.doc` 与 `.docx` 的共同形态。"""
    paragraphs = [
        _p(("text", "某校期中考试")),
        _p(("text", "第一题（  ）A．1B．2C．3D．4"), prefix="1．"),
        _p(("text", "第二题（  ）A．1B．2C．3D．4"), prefix="2．"),
    ]
    bundle = build_bundle(paragraphs, book={"title": "t"}, sink=None)
    assert [q["question_no"] for q in bundle["questions"]] == ["1", "2"]
    assert all("．" not in q["stem"][:2] for q in bundle["questions"])


def test_build_bundle_skips_section_heading_paragraphs():
    """大题标题段既不能成为题目，也不能并进上一题题干。"""
    paragraphs = [
        _p(("text", "第一题（  ）"), prefix="1．"),
        _p(("text", "选择题：本大题共 2 小题，每小题 5 分")),
        _p(("text", "第二题（  ）"), prefix="2．"),
    ]
    bundle = build_bundle(paragraphs, book={"title": "t"}, sink=None)
    stems = [q["stem"] for q in bundle["questions"]]
    assert len(bundle["questions"]) == 2
    assert all("本大题" not in s for s in stems), stems


def test_single_paragraph_without_qno_yields_no_question():
    """没有题号的孤立段落不产题。

    这是**有意**的：题号缺失时无法判断一段是不是一道题的开头，
    强行把它当一题会产出「整份文档 = 一道题」这种无效结果。
    实测模态：`is_section_heading` 拦掉的标题段、纯图片卷、参考答案页，
    都属于「宁可不产题」的情形。
    """
    paragraphs = [_p(("text", "求〔公式待补〕的值"))]
    bundle = build_bundle(paragraphs, book={"title": "t"}, sink=None)
    assert bundle["questions"] == []


def test_build_bundle_keeps_formula_placeholder():
    """公式待补占位符必须原样进题干，不能被清掉。

    清掉它意味着「这里本来有个公式」这条信息消失，
    人工复核时看不出缺了什么。
    """
    paragraphs = [
        _p(("text", "某校期中考试")),
        _p(("text", "求〔公式待补〕的值"), prefix="1．"),
    ]
    bundle = build_bundle(paragraphs, book={"title": "t"}, sink=None)
    assert "〔公式待补〕" in bundle["questions"][0]["stem"]
