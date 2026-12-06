"""大题标题必须参与题型判定，不能丢。

钉住三个回归点：
1. 多选大题下的题判成多选题（历史上全库 0 道多选，就因为没这条）；
2. 单选大题下即使题干有「正确的有」也判单选（这是固定套话）；
3. 没有大题标题时默认单选，不靠题干猜——猜成多选比标错更糟。
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-section-")
os.environ.setdefault("TIKU_DB_PATH", str(Path(_TMP) / "test.db"))
os.environ.setdefault("TIKU_DATA_DIR", _TMP)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import word_common as wc  # noqa: E402


def test_section_kind_multi():
    assert wc.section_kind(
        "多选题：本题共3小题，每小题6分，共18分．在每小题给出的四个选项中，"
        "有多项符合题目要求．全部选对的得6分") == "多选题"
    assert wc.section_kind("二、多项选择题：本题共4小题") == "多选题"


def test_section_kind_single():
    assert wc.section_kind(
        "选择题：本大题共8小题，每小题5分，共40分。在每小题给出的四个选项中，"
        "只有一个是符合题目要求的") == "单选题"
    assert wc.section_kind("一、单项选择题：本题共8小题") == "单选题"


def test_section_kind_ignores_math_terms():
    """「多项式」「二项展开」不能被当成多选大题。

    实测 767 份样本里含「多项」的段落 351 处，其中 43 处是数学术语。
    判据若用裸的「多项」子串，会把因式分解的正文判成多选大题。
    """
    for text in (
        "（一）多项式因式分解就是把一个多项式化为几个整式的积",
        "二项展开式：右边的多项式叫做的二项展开式",
        "如果多项式的系数满足，使得成立，将依照下图办法排列",
        "例 112 处理对称多项式，先试 x=y 猜出最小值",
    ):
        assert wc.section_kind(text) is None, f"误判成选择题大题：{text}"


def test_guess_type_uses_section():
    opts = ["甲", "乙", "丙", "丁"]
    assert wc.guess_type("下列正确的是", opts, "多选题") == "多选题"
    assert wc.guess_type("下列正确的是", opts, "单选题") == "单选题"


def test_single_section_overrides_stem_wording():
    """单选大题里「正确的有」是固定套话，不能据此判多选。"""
    opts = ["甲", "乙", "丙", "丁"]
    stem = "下列说法中正确的有（　　）"
    assert wc.guess_type(stem, opts, "单选题") == "单选题"


def test_no_section_defaults_to_single():
    """没有大题上下文时默认单选：猜成多选会让判分方式出错。

    「下列正确的是」在单选题里到处都是，不能据此判多选。
    """
    opts = ["甲", "乙", "丙", "丁"]
    assert wc.guess_type("下列正确的是（　　）", opts, None) == "单选题"
    assert wc.guess_type("下列说法正确的有（　　）", opts, None) == "单选题"


def test_build_bundle_keeps_section_across_questions():
    """大题标题要影响该区间的**所有**题，不是只影响第一道。"""
    def para(text):
        p = wc.Para()
        p.runs.append(("text", text))
        return p

    paras = [
        para("二、多项选择题：本题共2小题，有多项符合题目要求．全部选对得6分"),
        para("1．下列命题正确的是（　　）"),
        para("A．甲　　B．乙　　C．丙　　D．丁"),
        para("2．下列结论正确的是（　　）"),
        para("A．甲　　B．乙　　C．丙　　D．丁"),
    ]
    bundle = wc.build_bundle(paras, book={"title": "t"}, sink=None,
                             knowledge_points=["x"])
    types = [q["q_type"] for q in bundle["questions"]]
    assert types == ["多选题", "多选题"], f"大题标题没有覆盖全部题：{types}"


def test_section_heading_before_first_question_is_kept():
    """卷头大标题排在第一个题号之前，也要生效。

    旧实现按 first_q 截前言，会把这道题之前的标题一起丢掉，
    导致第一道题永远拿不到 section。
    """
    def para(text):
        p = wc.Para()
        p.runs.append(("text", text))
        return p

    paras = [
        para("二、多项选择题：本题共1小题，有多项符合题目要求"),
        para("1．下列命题正确的是（　　）"),
        para("A．甲　　B．乙　　C．丙　　D．丁"),
    ]
    bundle = wc.build_bundle(paras, book={"title": "t"}, sink=None,
                             knowledge_points=["x"])
    assert bundle["questions"], "没切出题"
    assert bundle["questions"][0]["q_type"] == "多选题", \
        "卷首大题标题被当成前言丢掉了"
