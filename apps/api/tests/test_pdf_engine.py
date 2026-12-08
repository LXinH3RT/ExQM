"""PDF 引擎封装层的契约。

## 这组测试守的是什么

`app.services.pdf_engine` 是五个调用点唯一碰 PDF 的地方，它们都不再直接
import 任何 PDF 库。封装层一旦漂移，症状全是**静默**的——出图尺寸变了、
切点移了 1 px、内嵌图变成空的——所以这里逐项钉住。

三类约束：

1. **行为正确**：页数与页面尺寸、紧密打包的 RGB、`clip` 的坐标语义、
   内嵌图按页面取而不是文档级取。
2. **失败必须说出来**：引擎缺失、文件损坏、页码越界都要抛带说明的异常。
   早期 `doc_probe` 把「引擎不可用」写成静默返回空值，界面显示
   「这份 PDF 没有文字层」，用户于是把能读的文件当扫描件送去视觉识别。
3. **只有一个引擎，且不可配置**。曾经有过「双后端 + 环境变量切换」的并行期，
   后来连开关一起删掉了：留着开关就是把 AGPL 组件重新带进依赖树的风险敞口。
   现在若有人把后端切换逻辑加回来，这几条会立刻报错。

合成 PDF 用 pylopdf 的 `create()`，不依赖真实素材。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="exqm-engine-")
os.environ.setdefault("TIKU_DB_PATH", str(Path(_TMP) / "test.db"))
os.environ.setdefault("TIKU_DATA_DIR", _TMP)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

from app.services import pdf_engine as pe  # noqa: E402


def _sample_pdf(pages: int = 2) -> bytes:
    """合成一份带实心方块的 PDF。"""
    pylopdf = pytest.importorskip("pylopdf")
    black = pylopdf.Color(red=0.0, green=0.0, blue=0.0)
    builder = pylopdf.create()
    for n in range(pages):
        with builder.page((400.0, 600.0)) as canvas:
            canvas.rect((40, 60, 360, 260), fill=black)
            canvas.rect((40, 320, 180, 540 + n), fill=black)
    doc = builder.finish()
    return doc.to_bytes()


@pytest.fixture(scope="module")
def sample_pdf() -> bytes:
    return _sample_pdf(2)


def test_engine_is_pylopdf_and_not_configurable():
    """引擎名固定为 pylopdf，且没有任何开关能换掉它。

    这条守的是替换的目的本身：PyMuPDF 是 AGPL-3.0，留在依赖树里就会让整个
    发布包受源码公开义务约束。一旦有人把「双后端 + 环境变量」加回来，
    这里会报出来。
    """
    assert pe.engine_name() == "pylopdf"
    assert pe.is_available() is True
    for gone in ("BACKEND_ENV", "KNOWN_BACKENDS", "resolve_backend",
                 "available_backends", "DEFAULT_BACKEND"):
        assert not hasattr(pe, gone), (
            f"封装层又长出 {gone} 了；后端切换逻辑一旦回来，"
            f"就有可能把 AGPL 组件重新带进依赖树")


def test_engine_env_var_has_no_effect(monkeypatch):
    """残留的 `EXQM_PDF_ENGINE` 环境变量不得影响行为。

    用户机器上可能还留着上一版设的 `EXQM_PDF_ENGINE=pymupdf`。删掉开关之后
    它必须是无害的：既不报错，也不改变引擎。
    """
    monkeypatch.setenv("EXQM_PDF_ENGINE", "pymupdf")
    assert pe.engine_name() == "pylopdf"
    monkeypatch.setenv("EXQM_PDF_ENGINE", "not-a-backend")
    assert pe.engine_name() == "pylopdf"


def test_pages_and_geometry(sample_pdf):
    """页数与页面矩形必须正确。

    接口文档里写的是「根式图形缺失」之外最常见的一类静默错误：几何读错
    会让 `pdf_split_pages` 的坐标反推整体偏移，图看起来还是「有」，只是错位。
    """
    with pe.open_document(sample_pdf) as doc:
        assert doc.page_count == 2
        for i in range(doc.page_count):
            page = doc.page(i)
            assert page.width == pytest.approx(400.0, abs=0.01)
            assert page.height == pytest.approx(600.0, abs=0.01)


def test_render_returns_packed_rgb(sample_pdf):
    """`samples` 必须是紧密打包的 RGB，`pdf_split_pages` 的空白判据依赖它。"""
    with pe.open_document(sample_pdf) as doc:
        pix = doc.page(0).render(dpi=72)
        assert pix.channels == 3, f"{pix.channels} 通道"
        assert pix.stride == pix.width * pix.channels, (
            f"stride {pix.stride} != {pix.width}×{pix.channels}，"
            "空白列判据会按错的行跨距取像素")
        assert len(pix.samples) == pix.stride * pix.height


def test_render_dpi_and_zoom_agree(sample_pdf):
    """`zoom=2` 与 `dpi=144` 是同一件事。"""
    with pe.open_document(sample_pdf) as doc:
        page = doc.page(0)
        a = page.render(dpi=144)
        b = page.render(zoom=2.0)
        assert (a.width, a.height) == (b.width, b.height)


def test_render_size_rounds_down():
    """出图像素尺寸向下取整，调用点必须靠 `pix.width` 反推坐标。

    用 A4（595×842 pt）在 150 dpi 下验收：精确值是 1239.58×1754.17，
    pylopdf 给 **1239×1754**（向下），而不是 1240×1755（向上）。
    差这 1 px，若调用点按 dpi 硬算比例反推 pt 坐标，裁剪就会整体偏移。

    **不能用 400×600 那种尺寸验**：600 pt @150 dpi 正好是 1250.00 pt，
    取整方向看不出来（第一版测试就是这么写错的，断言值凭直觉填了 1249）。
    """
    pylopdf = pytest.importorskip("pylopdf")
    black = pylopdf.Color(red=0.0, green=0.0, blue=0.0)
    builder = pylopdf.create()
    with builder.page((595.0, 842.0)) as canvas:
        canvas.rect((40, 60, 360, 260), fill=black)
    pdf = builder.finish().to_bytes()

    with pe.open_document(pdf) as doc:
        pix = doc.page(0).render(dpi=150)
        assert pix.width == 1239, (
            f"595pt@150dpi 精确 1239.58，应向下取整为 1239，实际 {pix.width}")
        assert pix.height == 1754, (
            f"842pt@150dpi 精确 1754.17，应向下取整为 1754，实际 {pix.height}")


def test_clip_is_a_coordinate_rect_not_margins(sample_pdf):
    """`clip` 是坐标矩形 `(x0, y0, x1, y1)`，原点左上、y 向下。

    这是当初选 pylopdf 而不是 pypdfium2 的主要理由：后者的 `crop` 是四边
    要裁掉的边距，照搬会裁错甚至报 `Crop exceeds page dimensions`。
    这里用「上下两半」验收方向——把 y 写反了不会报错，只会给出另一张图。
    """
    with pe.open_document(sample_pdf) as doc:
        page = doc.page(0)
        full = page.render(dpi=72)
        top_half = page.render(dpi=72, clip=[0, 0, page.width, page.height / 2])
        left_half = page.render(dpi=72, clip=[0, 0, page.width / 2, page.height])

        assert abs(top_half.width - full.width) <= 1
        assert abs(top_half.height - full.height / 2) <= 2, (
            f"上半高 {top_half.height}，整页 {full.height}")
        assert abs(left_half.height - full.height) <= 1
        assert abs(left_half.width - full.width / 2) <= 2, (
            f"左半宽 {left_half.width}，整页 {full.width}")


def test_clip_content_matches_the_rectified_region(sample_pdf):
    """裁上半与裁下半拿到的像素必须不同，且上半是那块靠上的内容。

    上一条只验尺寸，尺寸对了内容也可能整体偏移。这里比较两半的暗像素占比：
    合成页的上半是一整块实心矩形，下半只有窄条，占比差一个量级。
    """
    with pe.open_document(sample_pdf) as doc:
        page = doc.page(0)
        top = page.render(dpi=72, clip=[0, 0, page.width, page.height / 2])
        bottom = page.render(dpi=72,
                             clip=[0, page.height / 2, page.width, page.height])
        assert _dark_ratio(top) > _dark_ratio(bottom) + 0.15, (
            f"上半暗占比 {_dark_ratio(top):.2f} 不高于"
            f"下半 {_dark_ratio(bottom):.2f}，clip 的 y 方向可能反了")


def _dark_ratio(pix: pe.Pixmap) -> float:
    samples = pix.samples
    stride = pix.stride
    n = pix.channels
    dark = total = 0
    for y in range(0, pix.height, max(1, pix.height // 60)):
        for x in range(0, pix.width, max(1, pix.width // 60)):
            off = y * stride + x * n
            total += 1
            if max(samples[off:off + n]) < 128:
                dark += 1
    return dark / total if total else 0.0


def test_images_come_from_the_page_not_the_document(sample_pdf):
    """内嵌图必须按页面取。

    文档级那份 `doc.images` 含 soft-mask 与页面上根本没绘制的孤立对象
    （实测一份答题卡文档级报 7 个，而每页实际只引用 2 个），按它取会多出
    无关的图。合成的这两页没有内嵌图，所以都该是空列表——若有人改成
    文档级取法，这里会变成非空。
    """
    with pe.open_document(sample_pdf) as doc:
        for i in range(doc.page_count):
            assert doc.page(i).images() == []


def test_text_of_a_drawn_page_is_empty_but_does_not_raise(sample_pdf):
    """纯矢量页的文字层是空串，不是异常，也不是 None。"""
    with pe.open_document(sample_pdf) as doc:
        text = doc.page(0).text()
        assert isinstance(text, str)
        assert text == ""


def test_garbage_bytes_raise_with_a_readable_message():
    """损坏文件要抛 `PdfEngineError`，并且消息里有原因。"""
    with pytest.raises(pe.PdfEngineError) as excinfo:
        pe.open_document(b"this is not a pdf at all")
    assert "失败" in str(excinfo.value)


def test_page_range_is_checked():
    """越界页码要报错，不能静默返回别的页。"""
    pdf = _sample_pdf(1)
    with pe.open_document(pdf) as doc:
        with pytest.raises(pe.PdfEngineError):
            doc.page(5)
        with pytest.raises(pe.PdfEngineError):
            doc.page(-1)


def test_closed_document_refuses_access():
    """关掉的文档不能再读——否则拿到的是已释放的底层句柄。"""
    pdf = _sample_pdf(1)
    doc = pe.open_document(pdf)
    doc.close()
    assert doc.closed
    with pytest.raises(pe.PdfEngineError):
        doc.page(0)
    doc.close()


def test_document_is_a_context_manager(sample_pdf):
    with pe.open_document(sample_pdf) as doc:
        assert not doc.closed
    assert doc.closed


def test_toc_page_numbers_are_one_based(sample_pdf):
    """大纲页码统一成 1 起（pylopdf 内部是 0 起）。"""
    with pe.open_document(sample_pdf) as doc:
        for level, title, page in doc.toc:
            assert isinstance(title, str)
            assert level >= 1
            assert page == -1 or page >= 1


def test_missing_engine_message_tells_how_to_fix(monkeypatch):
    """引擎缺失时，错误消息必须写清怎么修。

    这条对应真实反馈：只报「PDF 解析失败」，用户无从判断是缺依赖还是
    文件坏了。

    替换的是 `_import_pylopdf` 而不是 `_engine`：后者整个换掉就没有
    转换逻辑可测了（第一版这么写，ImportError 原样冒出，测试失败）。
    """
    def boom():
        raise ImportError("pylopdf 不可用")

    monkeypatch.setattr(pe, "_import_pylopdf", boom)
    with pytest.raises(pe.PdfEngineUnavailable) as excinfo:
        pe.open_document(b"%PDF-1.4")
    message = str(excinfo.value)
    assert "pylopdf" in message
    assert "pip install" in message
    assert "ImportError" in message


def test_is_available_reports_false_when_import_fails(monkeypatch):
    """`is_available()` 要能把「导入不了」如实报成 False，而不是抛异常。

    界面与打包自检靠它判断要不要提示用户装依赖。
    """
    def boom():
        raise ImportError("pylopdf 不可用")

    monkeypatch.setattr(pe, "_import_pylopdf", boom)
    assert pe.is_available() is False
