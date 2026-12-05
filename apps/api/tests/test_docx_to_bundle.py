"""docx 拆解链路的回归测试。

这些断言直接钉住实测过的失败模式——每一条都对应一个曾经真实发生的缺陷：
1. 把「2026-2027学年…」的年份误当成题号 202；
2. `A．3B．5C．9D．15` 这种短选项整块切不开；
3. 图片写成了 `media/image1.png` 而 zip 里是 `word/media/image1.png`，导致题图全丢；
4. 带插图的文字层题目被误标成 `ocr`（会让重导永久转人工）。

测试自己生成一个最小 docx，不依赖 `.test/`（那里是版权素材，不入仓库）。
"""
from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from docx_to_bundle import docx_to_bundle  # noqa: E402
from word_common import guess_type  # noqa: E402

NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
)


def _p(*fragments: str) -> str:
    return f"<w:p>{''.join(fragments)}</w:p>"


def _t(text: str) -> str:
    return f"<w:r><w:t xml:space=\"preserve\">{text}</w:t></w:r>"


def _math(latex_src: str) -> str:
    """构造一个最小 OMML 公式：x^2 形式。"""
    return (
        "<m:oMath><m:sSup>"
        f"<m:e><m:r><m:t>{latex_src}</m:t></m:r></m:e>"
        "<m:sup><m:r><m:t>2</m:t></m:r></m:sup>"
        "</m:sSup></m:oMath>"
    )


def _drawing(rid: str) -> str:
    return (
        "<w:r><w:drawing><a:blip r:embed=\"" + rid + "\"/></w:drawing></w:r>"
    )


def _make_docx(path: Path, paragraphs: list[str], images: dict[str, bytes] | None = None,
               numbering: str | None = None) -> None:
    images = images or {}
    body = "".join(paragraphs)
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f"<w:document {NS}><w:body>{body}"
        '<w:sectPr/></w:body></w:document>'
    )
    rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    for rid, (name, _) in images.items():
        rels.append(f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/'
                    f'officeDocument/2006/relationships/image" Target="media/{name}"/>')
    rels.append("</Relationships>")

    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", document)
        z.writestr("word/_rels/document.xml.rels", "".join(rels))
        if numbering is not None:
            z.writestr("word/numbering.xml", numbering)
        for name, raw in images.values():
            z.writestr(f"word/media/{name}", raw)


def _numbered(*texts: str, num_id: int = 1, ilvl: int = 0) -> list[str]:
    """把若干段落写成「带自动编号」，题号本身不出现在文字里。"""
    return [
        f'<w:p><w:pPr><w:numPr><w:ilvl w:val="{ilvl}"/>'
        f'<w:numId w:val="{num_id}"/></w:numPr></w:pPr>{_t(text)}</w:p>'
        for text in texts
    ]


def _numbering_xml(*nums: tuple[int, str, list[tuple[int, str, str]]]) -> str:
    """构造最小 `numbering.xml`。

    每个参数是 `(numId, abstractNumId, [(ilvl, numFmt, lvlText), ...])`。
    多个 `numId` 指向不同 `abstractNumId` 时，各自的计数器独立。
    """
    abstracts = []
    links = []
    for num_id, abstract_id, levels in nums:
        lvls = "".join(
            f'<w:lvl w:ilvl="{ilvl}"><w:start w:val="1"/>'
            f'<w:numFmt w:val="{fmt}"/><w:lvlText w:val="{text}"/></w:lvl>'
            for ilvl, fmt, text in levels
        )
        abstracts.append(
            f'<w:abstractNum w:abstractNumId="{abstract_id}">{lvls}</w:abstractNum>')
        links.append(
            f'<w:num w:numId="{num_id}">'
            f'<w:abstractNumId w:val="{abstract_id}"/></w:num>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:numbering {NS}>' + "".join(abstracts) + "".join(links) + "</w:numbering>"
    )


@pytest.fixture()
def sample(tmp_path: Path) -> tuple[Path, Path]:
    docx = tmp_path / "卷子.docx"
    paragraphs = [
        _p(_t("2026-2027学年某校八年级上学期期中考试")),
        _p(_t("")),
        _p(_t("1.\u00a0\u00a0若a 2-2a-2=3，则3a（a-2）的值为（  ）\n"
              "A．3B．5C．9D．15")),
        _p(_t("2.\u00a0\u00a0代数式"), _math("a"), _t("可以表示为（  ）"), _drawing("rId9")),
        _p(_t("A．a")),
        _p(_t("3.\u00a0\u00a0如图，求证：AB=ED．")),
    ]
    _make_docx(docx, paragraphs, {"rId9": ("image1.png", b"\x89PNG\r\n\x1a\nfake")})
    out = tmp_path / "out" / "bundle.json"
    return docx, out


def _convert(sample) -> dict:
    docx, out = sample
    bundle = docx_to_bundle(
        docx, title="测试卷", subject="数学", grade=8, semester="上册",
        publisher="人教版", edition_year=2025, role="paper_set",
        assets_dir=out.parent / "assets", bundle_path=out,
    )
    return bundle


def test_year_in_title_is_not_question_no(sample):
    """标题里的 2026 不能被切成一题「第 202 题」。"""
    bundle = _convert(sample)
    nos = [q.get("question_no") for q in bundle["questions"]]
    assert nos == ["1", "2", "3"], f"题号应为 1/2/3，实际 {nos}"
    assert all("学期" not in (q["stem"] or "") for q in bundle["questions"])


def test_short_options_are_split(sample):
    """`A．3B．5C．9D．15` 必须拆成四个选项。"""
    bundle = _convert(sample)
    q1 = bundle["questions"][0]
    assert q1.get("options") == ["3", "5", "9", "15"]
    assert q1["q_type"] == "单选题"
    assert "B．" not in q1["stem"] and "D．" not in q1["stem"]


@pytest.mark.parametrize("stem,options", [
    ("计算：$1+2$", []),
    ("证明：AB=CD", []),
    ("下列说法正确的是", ["A", "B", "C", "D"]),
    ("填空：____", []),
    ("随便一段话", []),
    ("(1) 1+1=  (2) 2+2=  (3) 3+3=", []),
])
def test_guess_type_only_emits_four_canonical_types(stem, options):
    """题型粗判只能产出四类名。

    别名表（`services/qtypes.py`）确实接得住 `计算题`、`其他` 这些旧名，
    所以这里返旧名也不会立刻出错——正因如此更需要一条测试盯着：
    「库里只有四类值」应当靠上游自律，而不是永远靠下游兜底。
    日后若去掉别名表（那是合理的清理），这些旧名会当场变成废数据。
    """
    allowed = {"单选题", "多选题", "填空题", "解答题"}
    assert guess_type(stem, options) in allowed


def test_question_no_prefix_is_stripped(sample):
    bundle = _convert(sample)
    for q in bundle["questions"]:
        assert not q["stem"].startswith("1."), q["stem"][:20]
        assert not q["stem"].startswith("2."), q["stem"][:20]


def test_image_paths_resolve_into_zip(sample):
    """rels 的 Target 相对 `word/`，落盘必须找得到条目，否则题图静默丢失。"""
    bundle = _convert(sample)
    q2 = next(q for q in bundle["questions"] if q.get("question_no") == "2")
    assert q2.get("images"), "带 drawing 的题目应产出 images"
    rel = q2["images"][0]["path"]
    assert rel.startswith("assets/"), rel
    docx, out = sample
    assert (out.parent / rel).is_file(), f"图片未落盘: {rel}"


def test_math_marks_content_format_but_image_does_not_mean_ocr(sample):
    """有公式 → omml；仅带插图仍是 text，不能标成 ocr。"""
    bundle = _convert(sample)
    q2 = next(q for q in bundle["questions"] if q.get("question_no") == "2")
    assert q2["content_format"] == "omml"
    q1 = bundle["questions"][0]
    assert q1["content_format"] == "text"


def test_bundle_passes_schema(sample):
    """产物必须能过导入端校验，否则整条链路是断的。"""
    sys.path.insert(0, str(ROOT / "apps" / "api"))
    from app.services.bundle_import import validate_bundle

    bundle = _convert(sample)
    assert validate_bundle(bundle) == "question"


@pytest.fixture()
def auto_numbered(tmp_path: Path):
    """题号来自自动编号、正文里一个字面题号都没有的卷子。

    这是实测语料的主流形态：517 份试卷类 docx 里，题号几乎都写在
    `numPr` 里，正文只有题干。改造前这类文档切出 0 题。

    大题标题用 `chineseCounting`（渲染成「一、」），题号用 `decimal`
    （渲染成「1．」）——这正是真实语料的组合，两者必须被区分开。
    """
    docx = tmp_path / "自动编号.docx"
    paragraphs = [
        _p(_t("某校期中考试")),
        *_numbered("选择题：本大题共 2 小题，每小题 5 分", num_id=9),
        *_numbered("若 $a=1$，则 $a+1$ 的值为（  ）A．1B．2C．3D．4"),
        *_numbered("下列各数中最小的是（  ）A．0B．1C．2D．3"),
        *_numbered("填空题：本大题共 2 小题，每小题 5 分", num_id=9),
        *_numbered("计算：____"),
        *_numbered("已知 $x=2$，则 $x^2$ 的值是____"),
    ]
    numbering = _numbering_xml(
        (1, "7", [(0, "decimal", "%1．")]),
        (9, "8", [(0, "chineseCounting", "%1、")]),
    )
    _make_docx(docx, paragraphs, numbering=numbering)
    out = tmp_path / "out" / "bundle.json"
    return docx, out


def _convert_path(docx: Path, out: Path) -> dict:
    return docx_to_bundle(
        docx, title="测试卷", subject="数学", grade=8, semester="上册",
        publisher="人教版", edition_year=2025, role="paper_set",
        assets_dir=out.parent / "assets", bundle_path=out,
    )


def test_auto_numbering_restores_question_nos(auto_numbered):
    """自动编号必须还原成题号，且连续——否则整卷会切出 0 题。"""
    docx, out = auto_numbered
    bundle = _convert_path(docx, out)
    nos = [q.get("question_no") for q in bundle["questions"]]
    assert nos == ["1", "2", "3", "4"], f"题号应为 1/2/3/4，实际 {nos}"


def test_chinese_counting_heading_is_not_a_question_no(auto_numbered):
    """「一、选择题」是**大题标题**，用它自己的 `chineseCounting` 渲染，不该成为题号。

    若按「`numFmt == decimal` 才算题号」以外的任何宽松判据处理，
    每个大题标题都会多出一题，整卷题号从第二题起全部错位一位。
    """
    docx, out = auto_numbered
    bundle = _convert_path(docx, out)
    stems = [q["stem"] for q in bundle["questions"]]
    assert not any("选择题：" in s and q.get("question_no") == "1"
                   for s, q in zip(stems, bundle["questions"])), stems[:2]
    assert not any("填空题：本大题共 2 小题" in s for s in stems), stems


def test_auto_numbering_is_not_stripped_from_stem(auto_numbered):
    """题号只进 `question_no`，不能遗留成题干开头的「1．」。"""
    docx, out = auto_numbered
    bundle = _convert_path(docx, out)
    for q in bundle["questions"]:
        assert not re.match(r"^\s*\d{1,3}\s*[.．、]", q["stem"]), q["stem"][:20]


def test_upper_letter_numbering_is_not_a_question_no(tmp_path: Path):
    """`upperLetter` 的 `A．` 是选项编号，不是题号——认错了会把每个选项切成一题。"""
    docx = tmp_path / "选项编号.docx"
    paragraphs = [
        *_numbered("题干一（  ）", num_id=1),
        *_numbered("选项甲", num_id=2, ilvl=0),
        *_numbered("选项乙", num_id=2, ilvl=0),
        *_numbered("题干二（  ）", num_id=1),
    ]
    numbering = _numbering_xml(
        (1, "7", [(0, "decimal", "%1．")]),
        (2, "9", [(0, "upperLetter", "%1．")]),
    )
    _make_docx(docx, paragraphs, numbering=numbering)
    out = tmp_path / "out" / "bundle.json"
    bundle = _convert_path(docx, out)
    nos = [q.get("question_no") for q in bundle["questions"]]
    assert nos == ["1", "2"], f"A．B．不该产生题号，实际 {nos}"


def test_circled_parenthesis_numbering_is_not_a_question_no(tmp_path: Path):
    """`（%1）` 是小问编号，不是题号——认错了会把每个小问切成一题。"""
    docx = tmp_path / "小问编号.docx"
    paragraphs = [
        *_numbered("计算下列各题：", num_id=1),
        *_numbered("先化简，再求值", num_id=2),
        *_numbered("已知 $x=1$，求值", num_id=2),
    ]
    numbering = _numbering_xml(
        (1, "7", [(0, "decimal", "%1．")]),
        (2, "9", [(0, "decimal", "（%1）")]),
    )
    _make_docx(docx, paragraphs, numbering=numbering)
    out = tmp_path / "out" / "bundle.json"
    bundle = _convert_path(docx, out)
    nos = [q.get("question_no") for q in bundle["questions"]]
    assert nos == ["1"], f"（1）（2）不该产生题号，实际 {nos}"


def test_zero_num_id_means_no_numbering(tmp_path: Path):
    """`numId=0` 是「本段不编号」，误当成编号组会让题号从 0 起并全卷错位。"""
    docx = tmp_path / "numId0.docx"
    paragraphs = [
        *_numbered("第一题（  ）", num_id=1),
        *_numbered("第二题（  ）", num_id=1),
        f'<w:p><w:pPr><w:numPr><w:numId w:val="0"/></w:numPr></w:pPr>{_t("补充说明")}</w:p>',
        *_numbered("第三题（  ）", num_id=1),
    ]
    numbering = _numbering_xml((1, "7", [(0, "decimal", "%1．")]))
    _make_docx(docx, paragraphs, numbering=numbering)
    out = tmp_path / "out" / "bundle.json"
    bundle = _convert_path(docx, out)
    nos = [q.get("question_no") for q in bundle["questions"]]
    assert nos == ["1", "2", "3"], f"numId=0 不该推进计数器，实际 {nos}"


def test_numbering_and_literal_qno_are_equivalent(tmp_path: Path):
    """同一份卷子，题号在文字里 / 在自动编号里，切出的题数必须一致。"""
    literal = [
        _p(_t("某校期中考试")),
        _p(_t("1．第一题（  ）A．1B．2C．3D．4")),
        _p(_t("2．第二题（  ）A．1B．2C．3D．4")),
    ]
    numbered = [
        _p(_t("某校期中考试")),
        *_numbered("第一题（  ）A．1B．2C．3D．4"),
        *_numbered("第二题（  ）A．1B．2C．3D．4"),
    ]
    numbering = _numbering_xml((1, "7", [(0, "decimal", "%1．")]))

    a = tmp_path / "字面.docx"
    b = tmp_path / "编号.docx"
    _make_docx(a, literal)
    _make_docx(b, numbered, numbering=numbering)

    bundle_a = _convert_path(a, tmp_path / "out_a" / "bundle.json")
    bundle_b = _convert_path(b, tmp_path / "out_b" / "bundle.json")
    assert len(bundle_a["questions"]) == len(bundle_b["questions"]) == 2
    assert [q.get("question_no") for q in bundle_a["questions"]] == \
           [q.get("question_no") for q in bundle_b["questions"]] == ["1", "2"]
    for qa, qb in zip(bundle_a["questions"], bundle_b["questions"]):
        assert qa["stem"] == qb["stem"], (qa["stem"], qb["stem"])
        assert qa.get("options") == qb.get("options")
