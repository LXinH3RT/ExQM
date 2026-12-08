"""PDF 引擎封装：把 pylopdf 的用法与五个调用点隔离开。

## 为什么要有这一层

本项目对 PDF 的全部需求只有九类操作：打开文档、取页面、渲染成图、读文字层、
变换矩阵、按区域裁剪、读页数、列出内嵌图、导出内嵌图。这些操作此前分散在
五个调用点上、各写各的库调用，于是换引擎意味着五处分别改，而五处里任何一处
改错都不会报错，只会让产出的图悄悄不对。

封装层存在的作用是：调用点只认这里的中性接口，不认 pylopdf。

    with open_document(pdf) as doc:
        page = doc.page(0)
        pix = page.render(dpi=150)
        text = page.text()
        for img in page.images():
            ...

## 为什么只剩一个引擎

PDF 引擎曾用 PyMuPDF，但它是 AGPL-3.0 双授权：要么公开整个分发作品的源码，
要么购买商业授权。换成 MIT 的 pylopdf 之后，发布包可以无条件商用。
调研与实测数据见 `docs/替换PyMuPDF可行性调研.md`。

**没有可切换的后端，也没有回退引擎。** 曾经有过一个「双后端并存、用环境变量
切换」的并行期，后来按用户要求连开关一起删掉了——留着开关就是把 AGPL 组件
重新带进依赖树的风险敞口。代价是：pylopdf 上游把自己标为
`Development Status :: 7 - Inactive`，遇到它打不开的 PDF 时没有备用注解法，
只能换一份文件或等上游修复。

引擎不可用时抛 `PdfEngineUnavailable`——**不静默失败**。这条要求来自一次真实
事故：`doc_probe` 早期把「引擎不可用」写成静默返回空值，界面表现为「这份 PDF
没有文字层」，用户因此把能读的文件当成扫描件送去视觉识别。

## 两个必须自己记住的取整行为

1. **出图像素尺寸向下取整。** 842 pt @150 dpi 应得 1754.17 px，pylopdf 给
   1754；595 pt @150 dpi 应得 1239.58 px，给 1239。调用点必须用 `pix.width`
   反推回 pt 坐标（`pdf_split_pages` 就是这么做的），不能按 dpi 硬算比例，
   否则裁剪会整体偏移约 1 px。
2. **`page.text()` 的全角空格码位不固定。** 同一页可能给 `\\u2003` 也可能给
   `\\u2002`。不要拿文字层做逐字节比对；统计字符数与关键词计数不受影响。

## 坐标约定

`clip` 是**显示空间**的坐标矩形 `(x0, y0, x1, y1)`，单位 pt，原点在页面左上、
y 轴向下，与 `page.width` / `page.height` 同一坐标系。这正是当初选 pylopdf
而不是 pypdfium2 的主要理由：后者的 `crop` 是四边要裁掉的边距，照搬会裁错
甚至报 `Crop exceeds page dimensions`。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Sequence

ENGINE_NAME = "pylopdf"


class PdfEngineError(RuntimeError):
    """引擎层面的失败：文件损坏、加密、超出限额等。"""


class PdfEngineUnavailable(PdfEngineError):
    """pylopdf 装不成或导入失败。消息里必须写清怎么修。"""


def _import_pylopdf() -> Any:
    """裸导入，不做任何转换。单独拆出来是为了让测试能替换它。

    直接把 `_engine` 整个换掉测不出「导入失败被翻译成可读错误」这条路——
    第一版测试就是这么写的，替换后 ImportError 原样冒出去，转换代码
    一行都没走到。
    """
    import pylopdf
    return pylopdf


def _engine() -> Any:
    """导入 pylopdf。失败时抛 `PdfEngineUnavailable`（带修复指引）。"""
    try:
        return _import_pylopdf()
    except Exception as e:
        raise PdfEngineUnavailable(
            "读取 PDF 需要 pylopdf，但当前环境不可用"
            f"（{type(e).__name__}: {e}）。"
            "请在启动服务的环境里装好 pylopdf（pip install pylopdf）后重启；"
            "若只做拆解、不看原卷图，可以跳过这一步。"
        ) from e
    return pylopdf


def engine_name() -> str:
    """当前 PDF 引擎名。只有一个实现，恒为 `pylopdf`。"""
    return ENGINE_NAME


def is_available() -> bool:
    """pylopdf 能否导入。供界面/自检判断是否要提示用户装依赖。"""
    try:
        _engine()
    except PdfEngineUnavailable:
        return False
    return True


class Pixmap:
    """渲染结果的统一视图。

    只暴露调用点真正用到的五个几何属性加两种落盘方式。`samples` 是
    紧密打包的 RGB 字节（`stride == width * channels`），按
    `y * stride + x * channels` 取像素即可，`pdf_split_pages` 的空白列
    判据就是这么做。
    """

    __slots__ = ("_raw", "_samples")

    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self._samples: bytes | None = None

    @property
    def width(self) -> int:
        return int(self._raw.width)

    @property
    def height(self) -> int:
        return int(self._raw.height)

    @property
    def channels(self) -> int:
        return int(self._raw.channels)

    @property
    def stride(self) -> int:
        return int(self._raw.stride)

    @property
    def samples(self) -> bytes:
        if self._samples is None:
            self._samples = bytes(memoryview(self._raw).cast("B"))
        return self._samples

    def save(self, path: str | Path) -> None:
        self._raw.save(str(path))

    def png_bytes(self) -> bytes:
        return bytes(self._raw.to_bytes("png"))

    def __repr__(self) -> str:
        return f"Pixmap({self.width}x{self.height}, channels={self.channels})"


class RawImage:
    """页面引用的一张内嵌位图原图。

    `data` 是**原始字节**，不是重新渲染的结果。扫描件必须走这条路而不是
    渲染页——扫描件本身的位图质量高于重新采样（见 `pdf_native_pages.py`）。

    一个容易被误判的点：`ext` 说明的是编码格式，不是像素格式。pylopdf 会把
    页面内的 PNG 重新编码（实测一份 4346×6142 的扫描页 15.6 MB → 8.7 MB），
    但解码后的像素与原图逐字节相同；JPEG 则连原始字节都不变。所以判断
    「取到的图对不对」要解码后比像素，不能比文件大小。
    """

    __slots__ = ("width", "height", "ext", "data")

    def __init__(self, width: int, height: int, ext: str, data: bytes) -> None:
        self.width = int(width)
        self.height = int(height)
        self.ext = str(ext)
        self.data = bytes(data)

    @property
    def pixels(self) -> int:
        return self.width * self.height

    def __repr__(self) -> str:
        return f"RawImage({self.width}x{self.height}, {self.ext}, {len(self.data)} B)"


class Page:
    """一页。索引从 0 起。"""

    __slots__ = ("_doc", "_raw", "_index")

    def __init__(self, doc: "Document", index: int, raw: Any) -> None:
        self._doc = doc
        self._raw = raw
        self._index = index

    @property
    def index(self) -> int:
        return self._index

    @property
    def width(self) -> float:
        return float(self._raw.rect.width)

    @property
    def height(self) -> float:
        return float(self._raw.rect.height)

    def render(self, *, dpi: float | None = None, zoom: float | None = None,
               clip: Sequence[float] | None = None) -> Pixmap:
        """渲染成位图。`dpi` 与 `zoom` 二选一，`zoom` 按 72 dpi 为 1 倍换算。"""
        if dpi is None:
            dpi = 72.0 * float(zoom if zoom is not None else 1.0)
        raw = self._raw.pixmap(
            dpi=float(dpi),
            clip=None if clip is None else [float(v) for v in clip],
        )
        return Pixmap(raw)

    def text(self) -> str:
        """文字层。扫描件会是空串或乱码，调用方据此判断能否走文字层。"""
        return self._raw.text() or ""

    def images(self) -> list[RawImage]:
        """本页引用的内嵌位图，按页面资源取原图字节。

        必须按**页面资源**取，不能按文档级对象取：文档级那份含 soft-mask
        与页面上根本没绘制的孤立对象（实测一份答题卡文档级报 7 个，
        而每页实际只引用 2 个），按它取会多出无关的图。
        """
        out: list[RawImage] = []
        for image in self._raw.resources.images:
            encoded = image.extract()
            out.append(RawImage(image.width, image.height,
                                encoded.format, encoded.data))
        return out

    def __repr__(self) -> str:
        return f"Page({self._index}, {self.width:.1f}x{self.height:.1f})"


class Document:
    """打开的 PDF。用 `open_document()` 构造，`with` 语句自动关闭。"""

    __slots__ = ("_impl", "_source", "_closed")

    def __init__(self, impl: Any, source: str) -> None:
        self._impl = impl
        self._source = source
        self._closed = False

    @property
    def page_count(self) -> int:
        return len(self._impl.pages)

    @property
    def title(self) -> str:
        """PDF 元数据里的 Title，没有就给空串（不是 None）。"""
        meta = self._impl.metadata or {}
        value = meta.get("title")
        return (value or "").strip()

    @property
    def toc(self) -> list[tuple[int, str, int]]:
        """书签大纲，`(层级, 标题, 页码)`，页码从 1 起。

        页码转成 1 起是为了对上界面上显示的数（pylopdf 内部是 0 起）。
        无目标页时给 -1，不抛异常。
        """
        rows: list[tuple[int, str, int]] = []
        for entry in self._impl.outline.entries():
            page = entry.page
            rows.append((int(entry.level), entry.title,
                         -1 if page is None else int(page) + 1))
        return rows

    def page(self, index: int) -> Page:
        if self._closed:
            raise PdfEngineError("文档已关闭")
        if index < 0 or index >= self.page_count:
            raise PdfEngineError(
                f"页码越界：{index}（文档共 {self.page_count} 页）")
        return Page(self, index, self._impl.pages[index])

    def __iter__(self) -> Iterator[Page]:
        for i in range(self.page_count):
            yield self.page(i)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._impl.close()
        except Exception:
            pass

    @property
    def closed(self) -> bool:
        return self._closed

    def __enter__(self) -> "Document":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"Document({Path(self._source).name!r}, pages={self.page_count})"


def open_document(source: str | Path | bytes | bytearray | memoryview, *,
                  password: str | None = None) -> Document:
    """打开一份 PDF。`source` 可以是路径，也可以是完整字节。

    传字节是为了导入接口——上传的文件不会先落盘再读。
    """
    pylopdf = _engine()

    if isinstance(source, memoryview):
        source = source.tobytes()
    is_bytes = isinstance(source, bytes | bytearray)
    label = "<bytes>" if is_bytes else str(source)

    try:
        if is_bytes:
            impl = pylopdf.open(bytes(source), password=password)
        else:
            impl = pylopdf.open(str(source), password=password)
    except Exception as e:
        shown = "PDF" if label == "<bytes>" else Path(label).name
        raise PdfEngineError(
            f"用 pylopdf 打开 {shown} 失败（{type(e).__name__}: {e}）"
        ) from e

    return Document(impl, label)
