"""PDF 引擎薄封装：把 PyMuPDF 与 pylopdf 的差异收敛到这一层。

## 为什么要有这一层

本项目对 PDF 的全部需求只有九类操作：打开文档、取页面、渲染成图、读文字层、
变换矩阵、按区域裁剪、读页数、列出内嵌图、导出内嵌图。此前这些操作分散在五个
调用点上、各写各的 `fitz` 代码，于是换引擎意味着五处分别改，而五处里任何一处
改错都不会报错，只会让产出的图悄悄不对。

封装层把「用哪个引擎」变成一个环境变量，调用点只认这里的中性接口：

    with open_document(pdf) as doc:
        page = doc.page(0)
        pix = page.render(dpi=150)
        text = page.text()
        for img in page.images():
            ...

## 后端选择

`EXQM_PDF_ENGINE` 可选 `pylopdf` / `pymupdf`，默认 `pylopdf`。指定的那份
导入失败时自动改用另一份；两份都不可用才抛 `PdfEngineUnavailable`——**不静默
失败**。这条要求来自一次真实事故：`doc_probe` 早期把「引擎不可用」写成静默
返回空值，界面表现为「这份 PDF 没有文字层」，用户因此把能读的文件当成扫描件
送去视觉识别。

两个后端实测在真实试卷上产出目视无差：渲染画质 2.9%–3.3% 的逐点差异落在
抗锯齿层，拼版切分的切点位置差异不超过 1 px，内嵌图字节对 JPEG 完全相同、
对 PNG 重编码后像素完全相同。

## 三处刻意不抹平的差异

1. **出图像素尺寸差 1 px。** PyMuPDF 对每条边向上取整（842 pt @150 dpi →
   1755 px），pylopdf 向下取整（→ 1754 px）。调用点必需自己用
   `pix.width` 反推坐标（`pdf_split_pages` 就是这么做的），不能硬编码比例。
2. **文字层顺序可能不同。** 分栏或竖排页面上，两个引擎给出的行序不一致。
   只用于统计字数与关键词时没有影响；若要按行号定位就必须自己排版。
3. **`page.text()` 的空格码位可能不同。** 全角空格 PyMuPDF 给 `\\u2003`，
   pylopdf 有时给 `\\u2002`。不要拿它做逐字节比对。

## 坐标约定

`clip` 是**显示空间**的坐标矩形 `(x0, y0, x1, y1)`，单位 pt，原点在页面左上、
y 轴向下，与 `page.width` / `page.height` 同一坐标系。两个引擎在这里语义一致，
这也是当初选 pylopdf 而不是 pypdfium2 的主要理由（后者的 `crop` 是四边要裁掉的
边距，照搬会裁错甚至报 `Crop exceeds page dimensions`）。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterator, Sequence

BACKEND_ENV = "EXQM_PDF_ENGINE"
DEFAULT_BACKEND = "pylopdf"
KNOWN_BACKENDS = ("pylopdf", "pymupdf")


class PdfEngineError(RuntimeError):
    """引擎层面的失败：文件损坏、加密、超出限额等。"""


class PdfEngineUnavailable(PdfEngineError):
    """一份可用的引擎都没有装成。消息里必须写清怎么修。"""


def _import_backend(name: str) -> Any:
    if name == "pylopdf":
        import pylopdf
        return pylopdf
    import pymupdf
    return pymupdf


def available_backends() -> list[str]:
    """当前环境里能导入的后端名（按已知顺序）。"""
    out: list[str] = []
    for name in KNOWN_BACKENDS:
        try:
            _import_backend(name)
        except Exception:
            continue
        out.append(name)
    return out


def resolve_backend(preferred: str | None = None) -> str:
    """决定这一次用哪个后端。不可用时抛 `PdfEngineUnavailable`。

    优先级：显式参数 → 环境变量 → 默认值；指定的那份导入失败就退到另一份。
    这条回落是**并行期**的保险：装了 pylopdf 但某台机器上它加载不了，
    行为退回 PyMuPDF，而不是让整个导入页报错。
    """
    order: list[str] = []
    if preferred and preferred in KNOWN_BACKENDS:
        order.append(preferred)
    elif not preferred:
        env = os.environ.get(BACKEND_ENV, "").strip().lower()
        order.append(env if env in KNOWN_BACKENDS else DEFAULT_BACKEND)
    order.extend(n for n in KNOWN_BACKENDS if n not in order)

    reasons: list[str] = []
    for name in order:
        try:
            _import_backend(name)
        except Exception as e:
            reasons.append(f"{name}（{type(e).__name__}: {e}）")
            continue
        return name
    raise PdfEngineUnavailable(
        "读取 PDF 需要 pylopdf 或 PyMuPDF，但当前环境两个都不可用："
        + "；".join(reasons)
        + "。请在启动服务的环境里装好 pylopdf（pip install pylopdf）后重启；"
        "若只做拆解、不看原卷图，可以跳过这一步。"
    )


class Pixmap:
    """渲染结果的统一视图。

    只暴露调用点真正用到的五个几何属性加两种落盘方式。`samples` 是
    紧密打包的 RGB 字节（`stride == width * channels`，两个后端实测都成立），
    按 `y * stride + x * channels` 取像素即可，`pdf_split_pages` 的空白列
    判据就是这么做。
    """

    __slots__ = ("_raw", "_backend", "_samples")

    def __init__(self, backend: str, raw: Any) -> None:
        self._backend = backend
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
        if self._backend == "pylopdf":
            return int(self._raw.channels)
        return int(self._raw.n)

    @property
    def stride(self) -> int:
        return int(self._raw.stride)

    @property
    def samples(self) -> bytes:
        if self._samples is None:
            if self._backend == "pylopdf":
                self._samples = bytes(memoryview(self._raw).cast("B"))
            else:
                self._samples = bytes(self._raw.samples)
        return self._samples

    def save(self, path: str | Path) -> None:
        self._raw.save(str(path))

    def png_bytes(self) -> bytes:
        if self._backend == "pylopdf":
            return bytes(self._raw.to_bytes("png"))
        return bytes(self._raw.tobytes("png"))

    def __repr__(self) -> str:
        return (f"Pixmap({self.width}x{self.height}, "
                f"channels={self.channels}, backend={self._backend})")


class RawImage:
    """页面引用的一张内嵌位图原图。

    `data` 是**原始字节**，不是重新渲染的结果。扫描件必须走这条路而不是
    渲染页——扫描件本身的位图质量高于重新采样（见 `pdf_native_pages.py`）。

    一个容易被误判的点：`ext` 说明的是编码格式，不是像素格式。同一页上
    pylopdf 把 PNG 重编码得更小（15.6 MB → 8.7 MB），但解码后的像素与
    PyMuPDF 逐字节相同；JPEG 则连原始字节都完全一致。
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

    __slots__ = ("_doc", "_backend", "_raw", "_index")

    def __init__(self, doc: "Document", index: int, raw: Any) -> None:
        self._doc = doc
        self._backend = doc.backend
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
        """渲染成位图。`dpi` 与 `zoom` 二选一，`zoom` 按 72 dpi 为 1 倍换算。

        PyMuPDF 的 `dpi` 只收整数，传浮点会在内部 `set_dpi()` 里抛
        `TypeError: argument 2 of type 'int'`——错误信息完全看不出是
        分辨率参数的问题，所以这里统一取整。pylopdf 接受浮点没有损失。
        """
        if dpi is None:
            dpi = 72.0 * float(zoom if zoom is not None else 1.0)
        if self._backend == "pylopdf":
            raw = self._raw.pixmap(
                dpi=float(dpi),
                clip=None if clip is None else [float(v) for v in clip],
            )
        else:
            mupdf = _import_backend("pymupdf")
            box = None if clip is None else mupdf.Rect(*(float(v) for v in clip))
            raw = self._raw.get_pixmap(dpi=int(round(float(dpi))), clip=box)
        return Pixmap(self._backend, raw)

    def text(self) -> str:
        """文字层。扫描件会是空串或乱码，调用方据此判断能否走文字层。"""
        if self._backend == "pylopdf":
            return self._raw.text() or ""
        return self._raw.get_text() or ""

    def images(self) -> list[RawImage]:
        """本页引用的内嵌位图，按内容尺寸取原图字节。

        必须按**页面资源**取，不能按文档级对象取：文档级那份含 soft-mask
        与页面上根本没绘制的孤立对象（实测一份答题卡文档级报 7 个，
        而每页实际只引用 2 个）。
        """
        out: list[RawImage] = []
        if self._backend == "pylopdf":
            for image in self._raw.resources.images:
                encoded = image.extract()
                out.append(RawImage(image.width, image.height,
                                    encoded.format, encoded.data))
            return out
        for info in self._raw.get_images(full=True):
            found = self._doc._impl.extract_image(info[0])
            out.append(RawImage(found["width"], found["height"],
                                found["ext"], found["image"]))
        return out

    def __repr__(self) -> str:
        return f"Page({self._index}, {self.width:.1f}x{self.height:.1f}, {self._backend})"


class Document:
    """打开的 PDF。用 `open_document()` 构造，`with` 语句自动关闭。"""

    __slots__ = ("_impl", "_backend", "_source", "_closed")

    def __init__(self, impl: Any, backend: str, source: str) -> None:
        self._impl = impl
        self._backend = backend
        self._source = source
        self._closed = False

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def page_count(self) -> int:
        if self._backend == "pylopdf":
            return len(self._impl.pages)
        return int(self._impl.page_count)

    @property
    def title(self) -> str:
        """PDF 元数据里的 Title，没有就给空串（不是 None）。"""
        meta = self._impl.metadata or {}
        try:
            value = meta.get("title")
        except AttributeError:
            value = None
        return (value or "").strip()

    @property
    def toc(self) -> list[tuple[int, str, int]]:
        """书签大纲，`(层级, 标题, 页码)`，页码从 1 起。

        页码统一成 1 起是为了对上界面上显示的数；两个后端内部一个 0 起
        一个 1 起，这里抹平。无大小时给 -1，不抛异常。
        """
        if self._backend == "pylopdf":
            rows: list[tuple[int, str, int]] = []
            for entry in self._impl.outline.entries():
                page = entry.page
                rows.append((int(entry.level), entry.title,
                             -1 if page is None else int(page) + 1))
            return rows
        return [(int(lv), str(title), int(page))
                for lv, title, page in (self._impl.get_toc() or [])]

    def page(self, index: int) -> Page:
        if self._closed:
            raise PdfEngineError("文档已关闭")
        if index < 0 or index >= self.page_count:
            raise PdfEngineError(
                f"页码越界：{index}（文档共 {self.page_count} 页）")
        if self._backend == "pylopdf":
            return Page(self, index, self._impl.pages[index])
        return Page(self, index, self._impl.load_page(index))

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
        return (f"Document({Path(self._source).name!r}, "
                f"pages={self.page_count}, backend={self._backend})")


def open_document(source: str | Path | bytes | bytearray | memoryview, *,
                  preferred: str | None = None, password: str | None = None) -> Document:
    """打开一份 PDF。`source` 可以是路径，也可以是完整字节。

    传字节是为了导入接口——上传的文件不会先落盘再读。
    """
    backend = resolve_backend(preferred)
    impl_module = _import_backend(backend)

    is_bytes = isinstance(source, (bytes, bytearray, memoryview))
    if isinstance(source, memoryview):
        source = source.tobytes()
    label = "<bytes>" if is_bytes else str(source)

    try:
        if backend == "pylopdf":
            if isinstance(source, (str, Path)):
                impl = impl_module.open(str(source), password=password)
            else:
                impl = impl_module.open(bytes(source), password=password)
        else:
            if isinstance(source, (str, Path)):
                impl = impl_module.open(str(source))
            else:
                impl = impl_module.open(stream=bytes(source), filetype="pdf")
            if password and getattr(impl, "needs_pass", False):
                impl.authenticate(password)
    except Exception as e:
        raise PdfEngineError(
            f"用 {backend} 打开 {Path(label).name if label != '<bytes>' else 'PDF'} "
            f"失败（{type(e).__name__}: {e}）"
        ) from e

    return Document(impl, backend, label)
