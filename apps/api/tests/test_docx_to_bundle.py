"""docx 拆解链路的回归测试。

这些断言直接钉住实测过的失败模式——每一条都对应一个曾经真实发生的缺陷：
1. 把「2026-2027学年…」的年份误当成题号 202；
2. `A．3B．5C．9D．15` 这种短选项整块切不开；
3. 图片写成了 `media/image1.png` 而 zip 里是 `word/media/image1.png`，导致题图全丢；
4. 带插图的文字层题目被误标成 `ocr`（会让重导永久转人工）。

测试自己生成一个最小 docx，不依赖 `.test/`（那里是版权素材，不入仓库）。
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from docx_to_bundle import docx_to_bundle, _guess_type  # noqa: E402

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


def _make_docx(path: Path, paragraphs: list[str], images: dict[str, bytes] | None = None) -> None:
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
        for name, raw in images.values():
            z.writestr(f"word/media/{name}", raw)


@pytest.fixture()
def sample(tmp_path: Path) -> tuple[Path, Path]:
    docx = tmp_path / "卷子.docx"
    paragraphs = [
        # 标题：年份不得被当成题号
        _p(_t("2026-2027学年某校八年级上学期期中考试")),
        _p(_t("")),
        # 第 1 题：短选项，字母紧贴数字
        _p(_t("1.\u00a0\u00a0若a 2-2a-2=3，则3a（a-2）的值为（  ）\n"
              "A．3B．5C．9D．15")),
        # 第 2 题：带公式 + 插图的文字层题
        _p(_t("2.\u00a0\u00a0代数式"), _math("a"), _t("可以表示为（  ）"), _drawing("rId9")),
        _p(_t("A．a")),
        # 第 3 题：解答题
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
    # 题干里不该再残留选项文本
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
    assert _guess_type(stem, options) in allowed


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
    # 图片确实被写出来了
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
