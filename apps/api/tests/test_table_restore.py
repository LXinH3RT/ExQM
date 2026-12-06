"""表格还原：结构、位置、格内公式与图片。

钉住三条实测出来的判据：
1. 表格不能被跳过——旧实现只遍历 `body/w:p`，447 份试卷的 1335 个表全丢；
2. 表格要留在它原本的位置——统计题写作「观察下表…（表）…请回答」，
   挪到开头或末尾题意就变了；
3. 表格里可以既有公式又有图片——格内图片若不单独收集，
   题目层的 images 会是空的，前端就没有图可显示。
"""
import os
import sys
import tempfile
import zipfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-table-")
os.environ.setdefault("TIKU_DB_PATH", str(Path(_TMP) / "test.db"))
os.environ.setdefault("TIKU_DATA_DIR", _TMP)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import docx_to_bundle  # noqa: E402
import word_common  # noqa: E402

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx(tmp: Path, body_xml: str, *, rels: str = "", media: dict | None = None) -> Path:
    """造一个最小可用的 .docx，只含 document.xml 与必要声明。"""
    path = tmp / "t.docx"
    doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W_NS}" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", doc)
        z.writestr("word/_rels/document.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8"?><Relationships '
                   'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + rels + "</Relationships>")
        for name, data in (media or {}).items():
            z.writestr(f"word/media/{name}", data)
    return path


def _p(text: str) -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def _tbl(rows: list[list[str]]) -> str:
    out = ["<w:tbl>"]
    for row in rows:
        out.append("<w:tr>")
        for cell in row:
            out.append(f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>")
        out.append("</w:tr>")
    out.append("</w:tbl>")
    return "".join(out)


def test_table_is_not_skipped(tmp_path):
    """表格必须出现在 Para 流里，且带 table run。"""
    body = _p("1．第一题题干。") + _tbl([["甲", "乙"], ["1", "2"]])
    path = _docx(tmp_path, body)
    paras = docx_to_bundle.read_paragraphs(path, sink=None)
    tables = [t for p in paras for t in p.tables()]
    assert len(tables) == 1, "表格被跳过了"
    assert "<table" in tables[0] and "甲" in tables[0] and "乙" in tables[0]


def test_table_keeps_row_and_column_count(tmp_path):
    """行列数要与原表一致，否则渲染出来是另一张表。"""
    body = _p("1．题干。") + _tbl([["a", "b", "c"], ["1", "2", "3"]])
    path = _docx(tmp_path, body)
    paras = docx_to_bundle.read_paragraphs(path, sink=None)
    html = [t for p in paras for t in p.tables()][0]
    assert html.count("<tr>") == 2
    assert html.count("<td>") == 6


def test_table_stays_in_original_position(tmp_path):
    """表格要留在题干与后续文字之间，不能被挪到末尾。"""
    body = (_p("1．观察下表回答问题：")
            + _tbl([["类别", "数量"], ["甲", "3"]])
            + _p("请写出数量最多的类别。"))
    path = _docx(tmp_path, body)
    paras = docx_to_bundle.read_paragraphs(path, sink=None)
    bundle = word_common.build_bundle(
        paras, book={"title": "t"}, sink=None, knowledge_points=["x"])
    q = bundle["questions"][0]
    html = q.get("stem_html") or ""
    assert "<table" in html
    assert html.index("观察下表") < html.index("<table") < html.index("最多"), \
        "表格位置被挪动了"


def test_cell_formula_is_preserved(tmp_path):
    """格内公式要保留成 `$...$`，不能只剩纯文本。"""
    body = (_p("1．题干。")
            + '<w:tbl><w:tr><w:tc><w:p>'
              '<m:oMath xmlns:m="http://schemas.openxmlformats.org/'
              'officeDocument/2006/math"><m:r><m:t>x</m:t></m:r></m:oMath>'
              '</w:p></w:tc></w:tr></w:tbl>')
    path = _docx(tmp_path, body)
    paras = docx_to_bundle.read_paragraphs(path, sink=None)
    html = [t for p in paras for t in p.tables()][0]
    assert "$" in html, f"格内公式丢了：{html}"


def test_table_images_are_collected(tmp_path):
    """格内图片的路径必须进题目层，否则前端没有图可显示。"""
    rels = ('<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/image" Target="media/pic.png"/>')
    blip = (
        '<w:p><w:r><w:drawing><wp:inline><a:graphic><a:graphicData>'
        '<a:blip r:embed="rId9"/></a:graphicData></a:graphic></wp:inline>'
        '</w:drawing></w:r></w:p>'
    )
    body = (_p("1．题干。")
            + "<w:tbl><w:tr><w:tc>" + blip + "</w:tc></w:tr></w:tbl>")
    path = _docx(tmp_path, body, rels=rels,
                 media={"pic.png": b"\x89PNG\r\n\x1a\n0000"})

    sink = word_common.AssetSink(out_dir=tmp_path / "assets", bundle_path=None)
    paras = docx_to_bundle.read_paragraphs(path, sink=sink)
    imgs = [i for p in paras for i in p.images()]
    assert imgs, "格内图片没有收集到 Para 上"
    assert (tmp_path / "assets").exists() and any(
        (tmp_path / "assets").iterdir()), "图片没有落盘"


def test_doc_without_table_unchanged(tmp_path):
    """没有表格的文档，产出与以前一致（不能因为加了表格逻辑而变）。"""
    body = _p("1．普通题目。") + _p("2．另一道题。")
    path = _docx(tmp_path, body)
    paras = docx_to_bundle.read_paragraphs(path, sink=None)
    bundle = word_common.build_bundle(
        paras, book={"title": "t"}, sink=None, knowledge_points=["x"])
    assert len(bundle["questions"]) == 2
    assert all("stem_html" not in q for q in bundle["questions"]), \
        "无表格的题不应凭空多出 stem_html"
