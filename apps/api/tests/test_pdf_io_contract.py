"""PDF 相关脚本与服务的端到端契约（换引擎后仍须成立）。

## 这组测试守的是什么

`doc_probe` / `ingest_llm.pdf_to_images` / `pdf_split_pages` / `pdf_native_pages`
四个调用点原本各写一份 `fitz` 代码。改成走 `pdf_engine` 之后，真正需要钉住的
不是「调用语法对不对」，而是**换引擎不改变行为**：

1. 探测出的元信息（页数、有无文字层、类型判定）两个引擎必须一致；
2. 渲染成图的张数与尺寸必须一致；
3. 内嵌图取到的尺寸必须一致；
4. 引擎不可用时要抛带说明的异常，不能静默返回空值。

第 4 条来自真实事故：早期 `doc_probe` 把「引擎不可用」写成静默返回空，
界面于是显示「这份 PDF 没有文字层」，用户把能读的文件当扫描件送去视觉识别。
"""
from __future__ import annotations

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
            (b"\x00\x00\x00" if (x + y) % 2 else b"\xff\xff\xff") * 1
            for y in range(h) for x in range(w))
        image_id_reserved = image_id
        objs[image_id_reserved] = (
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


def _each_backend():
    backends = pe.available_backends()
    if len(backends) < 2:
        pytest.skip(f"只有一个 PDF 后端可用：{backends}")
    return backends


def test_probe_agrees_across_engines():
    """同一份 PDF 在两个引擎下必须探测出同样的页数与文字层判定。"""
    data = build_pdf(text="Grade 8 Math Exam Paper 2026", pages=3)
    results = {}
    for backend in _each_backend():
        os.environ[pe.BACKEND_ENV] = backend
        try:
            results[backend] = doc_probe.probe_pdf(data, "卷子.pdf")
        finally:
            os.environ.pop(pe.BACKEND_ENV, None)

    values = list(results.values())
    assert values[0]["pages"] == values[1]["pages"] == 3
    assert values[0]["has_text_layer"] is True
    assert values[1]["has_text_layer"] is True
    assert values[0]["subject"] == values[1]["subject"]
    assert values[0]["grade"] == values[1]["grade"]
    assert values[0]["role"] == values[1]["role"]


def test_probe_reports_missing_text_layer():
    """没有文字层的页要判成「无文字层」，并在 notes 里说明。

    这条判据是用户判断「能不能走文字层」的唯一依据：判反了会让扫描件
    去抽文字，结果是整卷 0 字。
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
    assert "pylopdf" in message or "pymupdf" in message.lower()


def test_pdf_to_images_count_and_size_agree_across_engines():
    """渲染成图的张数与**像素尺寸**在两个引擎下必须一致。

    不比 base64 长度：两个引擎的 PNG 编码器不同，同一张图 pylopdf 约是
    PyMuPDF 的 1.5–2 倍大小（pylopdf 用自适应行滤波，在这类稀疏文字页上
    反而更难压缩）。这是**已知且已量化**的差异，不影响内容；要看画质
    一致性的判据是解码后的像素，见 `test_pdf_split` 与调研文档第八节。
    """
    import base64

    pylopdf = pytest.importorskip("pylopdf")
    data = build_pdf(text="Grade 8 Exam", pages=3)
    shapes = {}
    for backend in _each_backend():
        os.environ[pe.BACKEND_ENV] = backend
        try:
            urls = ingest_llm.pdf_to_images(data, max_pages=10, zoom=2.0)
        finally:
            os.environ.pop(pe.BACKEND_ENV, None)
        assert len(urls) == 3, f"{backend}: {len(urls)} 张"
        sizes = []
        for u in urls:
            assert u.startswith("data:image/png;base64,")
            png = base64.b64decode(u.split(",", 1)[1])
            pix = pylopdf.Pixmap.from_bytes(png)
            sizes.append((pix.width, pix.height, pix.channels))
        shapes[backend] = sizes

    values = list(shapes.values())
    for i in range(3):
        assert values[0][i] == values[1][i], (
            f"第 {i+1} 页的像素尺寸或通道数不一致：{shapes}")


def test_pdf_to_images_respects_max_pages():
    data = build_pdf(text="Grade 8 Exam", pages=5)
    urls = ingest_llm.pdf_to_images(data, max_pages=2)
    assert len(urls) == 2


def test_pdf_to_images_error_mentions_the_engine():
    """引擎全部不可用时，`pdf_to_images` 要把原因讲清楚。"""
    monkeypatch_backend = pe._import_backend

    def boom(name):
        raise ImportError(f"{name} 装不上")

    pe._import_backend = boom
    try:
        pe.resolve_backend.cache_clear() if hasattr(
            pe.resolve_backend, "cache_clear") else None
        with pytest.raises(RuntimeError) as excinfo:
            ingest_llm.pdf_to_images(build_pdf(text="x"), max_pages=1)
    finally:
        pe._import_backend = monkeypatch_backend
    assert "PDF 转图失败" in str(excinfo.value)


def test_native_page_images_agree_across_engines():
    """内嵌位图的**尺寸与像素**必须一致——扫描件取原图全靠这一项。

    不比字节长度：pylopdf 会重编码 PNG（实测一份 4346×6142 的扫描页
    15.6 MB → 8.7 MB），但解码后的像素与 PyMuPDF 逐字节相同。JPEG 则连
    原始字节都完全一致。所以判据落在**解码后的像素**上，不是文件大小。
    **这条用开发脚本 `pdf_native_pages.py`**，它不在发布包里（`_DEV_ONLY_SCRIPTS`），
    所以包内环境会跳过。包内要验的是「内嵌图能按页面取到原图」，
    那一条由 `test_pdf_engine` 的无图/有图用例覆盖。
    """
    pdf_native_pages = pytest.importorskip(
        "pdf_native_pages",
        reason="pdf_native_pages.py 是开发脚本，不随发布包分发")

    pylopdf = pytest.importorskip("pylopdf")
    data = build_pdf(text="scan", pages=1, embed_image=True)
    tmp = Path(tempfile.mkdtemp(prefix="native-", dir=_TMP))
    pdf = tmp / "scan.pdf"
    pdf.write_bytes(data)

    shapes = {}
    for backend in _each_backend():
        out = tmp / backend
        os.environ[pe.BACKEND_ENV] = backend
        try:
            code = pdf_native_pages.main([str(pdf), str(out)])
        finally:
            os.environ.pop(pe.BACKEND_ENV, None)
        assert code == 0
        raws = sorted(out.glob("raw_p*"))
        assert raws, f"{backend}: 没导出原图"
        facts = []
        for raw in raws:
            pix = pylopdf.Pixmap.from_bytes(raw.read_bytes())
            facts.append((pix.width, pix.height, pix.channels,
                          bytes(memoryview(pix).cast("B"))))
        shapes[backend] = facts

    values = list(shapes.values())
    assert values[0] == values[1], (
        "两个引擎取到的内嵌图不一致（尺寸或像素）："
        f"{[(w, h, c) for w, h, c, _ in values[0]]} vs "
        f"{[(w, h, c) for w, h, c, _ in values[1]]}")


def test_split_export_sizes_agree_across_engines():
    """整页出图的尺寸必须一致（高度允许 1 px 的取整差）。"""
    import pdf_split_pages

    data = build_pdf(text="Grade 8 Exam", pages=2)
    tmp = Path(tempfile.mkdtemp(prefix="split-", dir=_TMP))
    pdf = tmp / "卷.pdf"
    pdf.write_bytes(data)

    per_backend = {}
    for backend in _each_backend():
        out = tmp / backend
        os.environ[pe.BACKEND_ENV] = backend
        try:
            records = pdf_split_pages.export_pages(pdf, out)
        finally:
            os.environ.pop(pe.BACKEND_ENV, None)
        per_backend[backend] = [(r["width"], r["height"]) for r in records]
        assert len(records) == 2, f"{backend}: {len(records)} 张"
        assert (out / "pages.json").is_file()

    values = list(per_backend.values())
    for a, b in zip(values[0], values[1]):
        assert abs(a[0] - b[0]) <= 1, f"宽度差超 1 px：{per_backend}"
        assert abs(a[1] - b[1]) <= 1, f"高度差超 1 px：{per_backend}"
