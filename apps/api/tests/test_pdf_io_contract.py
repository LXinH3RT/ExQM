"""PDF 相关脚本与服务的端到端契约。

## 这组测试守的是什么

`doc_probe` / `ingest_llm.pdf_to_images` / `pdf_split_pages` / `pdf_native_pages`
四个调用点都走 `pdf_engine`，本身不再 import 任何 PDF 库。这里钉住的不是
「调用语法对不对」，而是**产出的东西对不对**：

1. 探测出的元信息（页数、有无文字层、类型判定）正确；
2. 渲染成图的张数与像素尺寸正确；
3. 内嵌图按页面取到原图、像素与嵌入时一致；
4. 引擎不可用时抛带说明的异常，不能静默返回空值。

第 4 条来自真实事故：早期 `doc_probe` 把「引擎不可用」写成静默返回空，
界面于是显示「这份 PDF 没有文字层」，用户把能读的文件当扫描件送去视觉识别。

> 这里曾有 4 条「双后端对照」测试，随 PyMuPDF 后端一起删掉了。单后端环境里
> 它们只能跳过，留着等于没有内容。
"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="exqm-pdfio-")
os.environ.setdefault("TIKU_DB_PATH", str(Path(_TMP) / "test.db"))
os.environ.setdefault("TIKU_DATA_DIR", _TMP)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

from app.services import doc_probe, ingest_llm  # noqa: E402
from app.services import pdf_engine as pe  # noqa: E402


def build_pdf(*, text: str = "八年级数学期中试卷", pages: int = 2,
              embed_image: bool = False) -> bytes:
    """手写一份最小 PDF：可选文字层、可选一张内嵌位图。

    不用 `pylopdf.create()` 造带文字的页——新文档里画文字必须自己提供
    OpenType 字体，而测试不该依赖字体文件。直接拼 PDF 结构更稳，
    也顺带证明「引擎读的是标准 PDF，不是某种私有产物」。
    """
    objs: dict[int, bytes] = {}
    catalog_id, pages_id, font_id = 1, 2, 3
    next_id = 4

    image_id = None
    if embed_image:
        image_id = next_id
        next_id += 1
        w = h = 8
        pixels = b"".join(
            (b"\x00\x00\x00" if (x + y) % 2 else b"\xff\xff\xff")
            for y in range(h) for x in range(w))
        objs[image_id] = (
            b"<< /Type /XObject /Subtype /Image /Width %d /Height %d "
            b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length %d >>\n"
            b"stream\n" % (w, h, len(pixels)) + pixels + b"\nendstream")

    content_ids = list(range(next_id, next_id + pages))
    next_id += pages
    page_ids = list(range(next_id, next_id + pages))
    next_id += pages

    encoded = text.encode("utf-8") if _ascii_only(text) else b"Grade 8 Math Exam"
    literal = encoded.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")

    objs[catalog_id] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id
    objs[pages_id] = (b"<< /Type /Pages /Count %d /Kids [%s] >>"
                      % (pages, b" ".join(b"%d 0 R" % p for p in page_ids)))
    objs[font_id] = (b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                     b"/Encoding /WinAnsiEncoding >>")

    for i, cid in enumerate(content_ids):
        ops = [b"BT /F1 18 Tf 60 760 Td (" + literal + b") Tj ET",
               b"0 0 0 rg 60 400 300 300 re f"]
        if image_id is not None and i == 0:
            ops.append(b"q 80 0 0 80 60 60 cm /Im1 Do Q")
        stream = b"\n".join(ops)
        objs[cid] = (b"<< /Length %d >>\nstream\n" % len(stream)
                     + stream + b"\nendstream")

    resources = b"<< /Font << /F1 %d 0 R >>" % font_id
    if image_id is not None:
        resources += b" /XObject << /Im1 %d 0 R >>" % image_id
    resources += b" >>"
    for pid, cid in zip(page_ids, content_ids):
        objs[pid] = (b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 595 842] "
                     b"/Resources " % pages_id + resources
                     + b" /Contents %d 0 R >>" % cid)

    top = max(objs)
    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for num in range(1, top + 1):
        offsets[num] = len(out)
        out += b"%d 0 obj\n" % num + objs[num] + b"\nendobj\n"
    xref_at = len(out)
    out += b"xref\n0 %d\n" % (top + 1)
    out += b"0000000000 65535 f \n"
    for num in range(1, top + 1):
        out += b"%010d 00000 n \n" % offsets[num]
    out += (b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (top + 1, catalog_id, xref_at))
    return bytes(out)


def _ascii_only(text: str) -> bool:
    try:
        text.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def test_probe_reads_pages_and_text_layer():
    """页数与文字层判定要正确——这是用户判断「能不能走文字层」的唯一依据。"""
    data = build_pdf(text="Grade 8 Math Exam Paper 2026", pages=3)
    got = doc_probe.probe_pdf(data, "卷子.pdf")
    assert got["pages"] == 3
    assert got["has_text_layer"] is True


def test_probe_reports_missing_text_layer():
    """没有文字层的页要判成「无文字层」，并在 notes 里说明。

    判反了会让扫描件去抽文字，结果是整卷 0 字。
    """
    data = build_pdf(text="", pages=1)
    got = doc_probe.probe_pdf(data, "扫描件.pdf")
    assert got["pages"] == 1
    assert got["has_text_layer"] is False
    assert any("文字层" in note for note in got["notes"])


def test_probe_raises_readable_error_on_bad_file():
    """损坏文件要抛 RuntimeError，消息里指出怎么修。"""
    with pytest.raises(RuntimeError) as excinfo:
        doc_probe.probe_pdf(b"%PDF-1.4 broken", "坏了.pdf")
    message = str(excinfo.value)
    assert "无法读取这份 PDF" in message
    assert "pylopdf" in message


def test_pdf_to_images_produces_expected_pages_and_sizes():
    """渲染成图的张数与像素尺寸要正确。

    尺寸是按 A4 595×842 pt 在 zoom=2.0（144 dpi）下算出来的：
    595×2=1190、842×2=1684。**像素尺寸要精确**，它是版面的基座；
    但**不比 base64 长度**——PNG 编码大小随内容浮动，与正确性无关。
    """
    pylopdf = pytest.importorskip("pylopdf")
    data = build_pdf(text="Grade 8 Exam", pages=3)
    urls = ingest_llm.pdf_to_images(data, max_pages=10, zoom=2.0)
    assert len(urls) == 3

    for i, u in enumerate(urls):
        assert u.startswith("data:image/png;base64,")
        png = base64.b64decode(u.split(",", 1)[1])
        pix = pylopdf.Pixmap.from_bytes(png)
        assert (pix.width, pix.height, pix.channels) == (1190, 1684, 3), (
            f"第 {i+1} 页是 {pix.width}x{pix.height}x{pix.channels}，"
            f"应为 1190x1684x3")


def test_pdf_to_images_respects_max_pages():
    data = build_pdf(text="Grade 8 Exam", pages=5)
    urls = ingest_llm.pdf_to_images(data, max_pages=2)
    assert len(urls) == 2


def test_pdf_to_images_error_mentions_the_engine(monkeypatch):
    """引擎不可用时，`pdf_to_images` 要把原因讲清楚。"""
    def boom():
        raise ImportError("pylopdf 装不上")

    monkeypatch.setattr(pe, "_import_pylopdf", boom)
    with pytest.raises(RuntimeError) as excinfo:
        ingest_llm.pdf_to_images(build_pdf(text="x"), max_pages=1)
    assert "PDF 转图失败" in str(excinfo.value)


def test_native_page_images_keep_original_pixels():
    """内嵌位图要按页面取到原图，且像素与嵌入时一致。

    判据落在**解码后的像素**上，不是文件大小：pylopdf 会重编码 PNG
    （实测一份 4346×6142 的扫描页 15.6 MB → 8.7 MB），但像素与原始相同；
    JPEG 则连原始字节都不变。第一版按字节比，在这条上直接失败。

    **这条用开发脚本 `pdf_native_pages.py`**，它不在发布包里
    （`_DEV_ONLY_SCRIPTS`），所以包内环境会跳过。
    """
    pdf_native_pages = pytest.importorskip(
        "pdf_native_pages",
        reason="pdf_native_pages.py 是开发脚本，不随发布包分发")
    pylopdf = pytest.importorskip("pylopdf")

    data = build_pdf(text="scan", pages=1, embed_image=True)
    tmp = Path(tempfile.mkdtemp(prefix="native-", dir=_TMP))
    pdf = tmp / "scan.pdf"
    pdf.write_bytes(data)
    out = tmp / "out"

    assert pdf_native_pages.main([str(pdf), str(out)]) == 0
    raws = sorted(out.glob("raw_p*"))
    assert len(raws) == 1, f"应导出 1 张原图，实际 {len(raws)}"

    pix = pylopdf.Pixmap.from_bytes(raws[0].read_bytes())
    assert (pix.width, pix.height, pix.channels) == (8, 8, 3)
    expected = b"".join(
        (b"\x00\x00\x00" if (x + y) % 2 else b"\xff\xff\xff")
        for y in range(8) for x in range(8))
    assert bytes(memoryview(pix).cast("B")) == expected, (
        "取到的内嵌图像素与嵌入时不一致")


def test_split_export_produces_expected_pages_and_sizes():
    """整页出图的张数、尺寸与 pages.json 都要正确。

    A4 595×842 pt @150 dpi 精确值是 1239.58×1754.17，pylopdf 向下取整为
    **1239×1754**。这里不写「允许差 1 px」，而是钉死这个值——取整方向变了
    会直接影响 `pdf_split_pages` 的坐标反推。
    """
    pdf_split_pages = pytest.importorskip(
        "pdf_split_pages",
        reason="pdf_split_pages 依赖 scripts/ 目录，包内需相对路径")

    data = build_pdf(text="Grade 8 Exam", pages=2)
    tmp = Path(tempfile.mkdtemp(prefix="split-", dir=_TMP))
    pdf = tmp / "卷.pdf"
    pdf.write_bytes(data)
    out = tmp / "out"

    records = pdf_split_pages.export_pages(pdf, out)
    assert len(records) == 2
    assert (out / "pages.json").is_file()
    for r in records:
        assert (r["width"], r["height"]) == (1239, 1754), (
            f"{r['path']} 是 {r['width']}x{r['height']}，应为 1239x1754")
        assert (out / r["path"]).is_file()
