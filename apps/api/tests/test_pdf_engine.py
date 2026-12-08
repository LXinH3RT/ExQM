"""PDF 引擎封装层的契约。

## 这组测试守的是什么

`app.services.pdf_engine` 是替换 PyMuPDF 的唯一入口：五个调用点都不再
直接 import 任何 PDF 库。它一旦漂移，症状全是**静默**的——出图尺寸变了、
切点移了 1 px、内嵌图变成空的——所以这里逐项钉住。

三类约束：

1. **两个后端给出同样的结果**（页数、页面尺寸、内嵌图尺寸、切点）。
   这是「并行期」的判据：只要两边一致，切默认后端就不会改变用户看到的东西。
2. **失败必须说出来**。引擎缺失、文件损坏、页码越界都要抛带说明的异常。
   早期 `doc_probe` 把「引擎不可用」写成静默返回空值，界面显示
   「这份 PDF 没有文字层」，用户于是把能读的文件当扫描件送去视觉识别。
3. **默认后端是 pylopdf**。这是替换的目的——PyMuPDF 是 AGPL，而
   pylopdf 是 MIT。默认值被谁改回去，这条会立刻报错。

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
    """合成一份带实心方块与一张内嵌图的 PDF。"""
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


def _backends() -> list[str]:
    got = pe.available_backends()
    return got


def _comparable_backends() -> list[str]:
    """做「两后端产出必须一致」这类对照时用；不足两个就跳过。

    **发布包里只带 pylopdf**——PyMuPDF 是 AGPL，不能随包分发。所以对照
    测试在源码仓库里跑（两个后端都在），在发布包环境里跳过。这不是
    「跳过就算了」：对照的结论已经落在源码仓库的那一次运行里，
    包内要验的是「默认后端是 pylopdf」与「pylopdf 自身行为正确」，
    这两项在包内照常执行（见同目录其它测试）。
    """
    got = pe.available_backends()
    if len(got) < 2:
        pytest.skip(f"只有 {got} 一个后端可用，无法做双后端对照")
    return got


def test_default_backend_is_the_permissive_one():
    """默认后端必须是 pylopdf（MIT），不能是 PyMuPDF（AGPL）。

    这条防的是「有人图省事把默认值改回去」。改回去意味着发布包重新带上
    AGPL 组件——那正是这次替换要消掉的东西。
    """
    assert pe.DEFAULT_BACKEND == "pylopdf"
    assert pe.BACKEND_ENV == "EXQM_PDF_ENGINE"


def test_resolve_returns_an_importable_backend():
    got = pe.resolve_backend()
    assert got in pe.KNOWN_BACKENDS
    assert got in pe.available_backends()


def test_env_var_switches_backend(monkeypatch):
    """环境变量能切后端，这是并行期对比两边产出的唯一开关。"""
    for backend in pe.available_backends():
        monkeypatch.setenv(pe.BACKEND_ENV, backend)
        assert pe.resolve_backend() == backend


def test_unknown_env_value_falls_back_to_default(monkeypatch):
    """写错值不能崩，按默认处理。"""
    monkeypatch.setenv(pe.BACKEND_ENV, "not-a-backend")
    assert pe.resolve_backend() == pe.DEFAULT_BACKEND


def test_both_backends_report_the_same_page_geometry(sample_pdf):
    """页数与页面尺寸必须一致。

    尺寸差 1 px 是已知的取整差异（PyMuPDF 向上、pylopdf 向下），但那是
    **渲染后**的像素；这里比的是 pt 单位的页面矩形，必须完全相同。
    页面矩形一旦不同，`pdf_split_pages` 的坐标反推会整体偏移。
    """
    seen: dict[str, list[tuple[float, float]]] = {}
    for backend in _comparable_backends():
        with pe.open_document(sample_pdf, preferred=backend) as doc:
            seen[backend] = [(round(doc.page(i).width, 3),
                              round(doc.page(i).height, 3))
                             for i in range(doc.page_count)]
    values = list(seen.values())
    assert all(v == values[0] for v in values), f"页面尺寸不一致：{seen}"


def test_render_returns_packed_rgb(sample_pdf):
    """`samples` 必须是紧密打包的 RGB，`pdf_split_pages` 的空白判据依赖它。"""
    for backend in _comparable_backends():
        with pe.open_document(sample_pdf, preferred=backend) as doc:
            pix = doc.page(0).render(dpi=72)
            assert pix.channels == 3, f"{backend}: {pix.channels} 通道"
            assert pix.stride == pix.width * pix.channels, (
                f"{backend}: stride {pix.stride} != {pix.width}×{pix.channels}，"
                "空白列判据会按错的行跨距取像素")
            assert len(pix.samples) == pix.stride * pix.height


def test_render_dpi_and_zoom_agree(sample_pdf):
    """`zoom=2` 与 `dpi=144` 是同一件事。"""
    for backend in _backends():
        with pe.open_document(sample_pdf, preferred=backend) as doc:
            page = doc.page(0)
            a = page.render(dpi=144)
            b = page.render(zoom=2.0)
            assert (a.width, a.height) == (b.width, b.height), backend


def test_clip_is_a_coordinate_rect_not_margins(sample_pdf):
    """`clip` 是坐标矩形 `(x0, y0, x1, y1)`，原点左上、y 向下。

    这是当初选 pylopdf 而不是 pypdfium2 的主要理由：后者的 `crop` 是四边
    要裁掉的边距，照搬会裁错甚至报 `Crop exceeds page dimensions`。
    这里用「上下两半」验收方向——把 y 写反了不会报错，只会给出另一张图。
    """
    for backend in _backends():
        with pe.open_document(sample_pdf, preferred=backend) as doc:
            page = doc.page(0)
            full = page.render(dpi=72)
            top_half = page.render(dpi=72, clip=[0, 0, page.width, page.height / 2])
            left_half = page.render(dpi=72, clip=[0, 0, page.width / 2, page.height])

            assert abs(top_half.width - full.width) <= 1, backend
            assert abs(top_half.height - full.height / 2) <= 2, (
                f"{backend}: 上半高 {top_half.height}，整页 {full.height}")
            assert abs(left_half.height - full.height) <= 1, backend
            assert abs(left_half.width - full.width / 2) <= 2, (
                f"{backend}: 左半宽 {left_half.width}，整页 {full.width}")


def test_clip_content_matches_the_rectified_region(sample_pdf):
    """裁上半与裁下半拿到的像素必须不同，且上半是那块靠上的内容。

    上一条只验尺寸，尺寸对了内容也可能整体偏移。这里比较两半的暗像素占比：
    合成页的上半是一整块实心矩形，下半只有窄条，占比差一个量级。
    """
    for backend in _backends():
        with pe.open_document(sample_pdf, preferred=backend) as doc:
            page = doc.page(0)
            top = page.render(dpi=72, clip=[0, 0, page.width, page.height / 2])
            bottom = page.render(dpi=72,
                                 clip=[0, page.height / 2, page.width, page.height])
            assert _dark_ratio(top) > _dark_ratio(bottom) + 0.15, (
                f"{backend}: 上半暗占比 {_dark_ratio(top):.2f} 不高于"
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

    文档级那份含 soft-mask 与页面上根本没绘制的孤立对象（实测一份答题卡
    文档级报 7 个，而每页实际只引用 2 个），按它取会多出无关的图。
    合成的这两页没有内嵌图，所以两边都该是空列表——若哪天有人改成
    文档级取法，这里会变成非空。
    """
    for backend in _backends():
        with pe.open_document(sample_pdf, preferred=backend) as doc:
            for i in range(doc.page_count):
                assert doc.page(i).images() == [], backend


def test_text_of_a_drawn_page_is_empty_but_does_not_raise(sample_pdf):
    """纯矢量页的文字层是空串，不是异常，也不是 None。"""
    for backend in _backends():
        with pe.open_document(sample_pdf, preferred=backend) as doc:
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
    """大纲页码统一成 1 起。两个后端内部一个 0 起一个 1 起，这里抹平。"""
    for backend in _backends():
        with pe.open_document(sample_pdf, preferred=backend) as doc:
            for level, title, page in doc.toc:
                assert isinstance(title, str)
                assert level >= 1
                assert page == -1 or page >= 1


def test_missing_engine_message_tells_how_to_fix(monkeypatch):
    """一份引擎都没有时，错误消息必须写清怎么修。

    这条对应真实反馈：只报「PDF 解析失败」，用户无从判断是缺依赖还是
    文件坏了。
    """
    def boom(name):
        raise ImportError(f"{name} 不可用")

    monkeypatch.setattr(pe, "_import_backend", boom)
    with pytest.raises(pe.PdfEngineUnavailable) as excinfo:
        pe.resolve_backend("pylopdf")
    message = str(excinfo.value)
    assert "pylopdf" in message
    assert "pip install" in message
