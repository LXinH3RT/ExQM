# 替换 PyMuPDF 的可行性调研

> 目的：判断能否把 AGPL 的 PyMuPDF 换成宽松协议库，从而让发布包可以
> 无附加条件地商用。
>
> 结论：**可行，但不是零成本。** 工作量集中在 5 个文件的 API 改写与
> 一处语义差异（裁剪参数方向相反），估算 1–2 天，风险可控。
>
> 本文所有数据均为本机实测（Windows 11 / Python 3.12 / 真实试卷），
> 不是查文档得出的推断。

## 一、为什么要考虑换

PyMuPDF 是 **AGPL-3.0**，并且是双授权：要么按 AGPL 公开整个分发包源码，
要么向 Artifex 购买商业授权。它是发布包里**唯一**的强著佐权组件，
其余 33 个依赖都是 MIT / BSD / Apache。

换句话说：**换掉它，发布包的商用限制就消失了；不换，AGPL 就一直在。**

## 二、本项目到底用了 PyMuPDF 的哪些能力

不是全套，只有 5 类。先看清用法再谈替代——很多人以为要重写半个 PDF 引擎，
实际只用到渲染和读文字。

| 文件 | 用到的能力 |
|---|---|
| `apps/api/app/services/doc_probe.py` | 打开文档、读文字层（判断能否走文字层） |
| `apps/api/app/services/ingest_llm.py` | 打开、渲染成图（供视觉模型识别） |
| `scripts/pdf_to_pages.py` | 打开、渲染成图、读文字层、写 PNG |
| `scripts/pdf_split_pages.py` | 打开、读页数、渲染成图、**按区域裁剪渲染** |
| `scripts/pdf_native_pages.py` | 打开、取出内嵌位图原图 |

合计 9 类操作：打开文档、取页面、渲染成图、读文字层、变换矩阵、
按区域裁剪、读页数、列出内嵌图、导出内嵌图。

**没有用到**：PDF 编辑、加密解密、表单、注释、书签、增量保存。
这大大降低了替换难度。

## 三、候选方案

| 库 | 许可证 | Windows wheel | 渲染 | 读文字 | 取内嵌图 |
|---|---|---|---|---|---|
| **pypdfium2** | BSD-3-Clause + Apache-2.0 | 4.0 MB | 有 | 有 | 有 |
| **pylopdf** | MIT | 9.8 MB | 有 | 有（基础） | 未验证 |
| **pypdf** | BSD-3-Clause | 纯 Python | **无** | 有 | 无 |

`pypdf` 直接出局——它不做渲染，而本项目一半的用途是渲染。

`pylopdf` 是纯 Rust 内核（用 Typst 的 hayro 渲染器），MIT 协议很干净，
但目前生态较新（0.16.x），本项目没实测过它的中文/公式渲染质量。

**推荐 `pypdfium2`**：它是 PDFium（Chrome 与 Edge 的 PDF 引擎）的 Python
绑定，工业级成熟度，且已被大量项目使用。协议是 BSD-3-Clause + Apache-2.0，
商用无任何附加义务。

## 四、实测结果

### 4.1 四类能力全部覆盖

用真实试卷（`2027届快乐学习高三集训生入学测试卷`，2 页，1190×842 pt 横向拼版）测试：

| 能力 | PyMuPDF 写法 | pypdfium2 写法 | 结果 |
|---|---|---|---|
| 打开与页数 | `fitz.open()` / `doc.page_count` | `PdfDocument()` / `len(doc)` | 一致 |
| 渲染成图 | `page.get_pixmap(dpi=150)` | `page.render(scale=150/72)` | 一致 |
| 读文字层 | `page.get_text()` | `page.get_textpage().get_text_range()` | 一致 |
| 按区域裁剪 | `get_pixmap(dpi=150, clip=Rect(...))` | `render(scale=..., crop=(...))` | **语义不同，需换算** |
| 取内嵌图 | `page.get_images()` + `extract_image()` | 遍历 `page.get_objects()` 筛图像对象 | 能力具备，写法不同 |

### 4.2 渲染结果逐像素对比

同一页、同一 150 dpi：

| 项 | 结果 |
|---|---|
| 尺寸 | 1241×1755，两者完全相同 |
| 通道数与行跨距 | 3 通道 / 3723 字节，完全相同 |
| 像素差异 | **3.22%**（210,336 / 6,533,865 字节） |
| 差异最集中区块 | 53% |
| 完全一致的区块 | **76.0%** |

### 4.3 那 3.22% 是什么——已确认是亚像素位移

只看统计数字会误判，所以把差异最大的区块裁出来做了并排目视比对：

- 区块 (704,256)：两边都是「小题给出的四个选项中，只有一」，
  右侧文字整体向右偏约 2–3 px；
- 区块 (416,864)：两边都是 `(x-2)^2+(y-1)^2=5所截得` 与选项 `C. 2`，
  内容相同，同样是横向微移。

**没有内容缺失、错位或乱码。** 差异来自字体栅格化时的亚像素定位，
属于两个引擎的正常实现差异。

### 4.4 速度

| 引擎 | 单页 150 dpi 渲染 |
|---|---|
| pypdfium2 | **28 ms** |
| PyMuPDF | 33 ms |

pypdfium2 略快。

### 4.5 体积

| 项 | 大小 |
|---|---|
| 当前 PyMuPDF | 47.1 MB（含 `_mupdf.pyd` 等） |
| pypdfium2 wheel | 4.0 MB，解压后 8.1 MB |

**包体可减约 39 MB。** 现在 Windows 完整包 34 MB，换掉后大致能到 27 MB 上下。

## 五、两个需要注意的技术差异

### 5.1 裁剪参数方向相反（最容易踩的坑）

这是本次调研发现的最需要注意的一点，直接照搬会导致图裁错：

**PyMuPDF** 的 `clip` 是**坐标矩形**，单位 pt，左下原点：

```python
clip = fitz.Rect(x0, y0, x1, y1)
pix = page.get_pixmap(dpi=150, clip=clip)
```

**pypdfium2** 的 `crop` 是**四边要裁掉的边距**，不是坐标框：

```python
crop = (left, bottom, right, top)
bitmap = page.render(scale=150/72, crop=crop)
```

换算关系（`page_width` / `page_height` 取自 `page.get_width()`）：

```
left   = x0
bottom = y0
right  = page_width  - x1
top    = page_height - y1
```

我第一次按坐标矩形传参，直接报 `Crop exceeds page dimensions`。
`pdf_split_pages.py` 的拼版切分正是靠这个参数，**改写时这里是首要核对点**。

### 5.2 没有 PIL/numpy 时要自己编码 PNG

本项目当前**既没有 Pillow 也没有 numpy**（PyMuPDF 的 `pix.save()` 自带
PNG 编码，所以此前不需要）。

pypdfium2 的 `bitmap.to_pil()` 依赖 Pillow。两条路：

**路线 A（推荐）：自己写 PNG 编码。** PNG 结构很简单，用标准库
`zlib` + `struct` 即可，不需要新依赖。实测：

| 项 | 结果 |
|---|---|
| 编码耗时 | 117 ms（1241×1755） |
| 产出体积 | 178 KB |
| PyMuPDF 同页 | 171 KB |
| 尺寸一致性 | 完全一致 |

代价是每页多约 100 ms，相对 28 ms 的渲染时间，编码成为主要开销。
对本项目（一次拆解几十页）可接受。

**路线 B：加 Pillow 依赖。** 多约 10 MB 包体，换来 `to_pil()` 直接用。
不推荐——本来是为了减 39 MB，再加回 10 MB 不划算。

## 六、工作量估算

| 项目 | 说明 | 估时 |
|---|---|---|
| 写一层薄封装 | 统一 `open/render/text/images` 四个动作，隔离两个库的差异 | 0.5 天 |
| 改写 5 个调用点 | 主要是参数映射，逻辑不变 | 0.5 天 |
| PNG 编码器 | 约 40 行，标准库实现 | 0.2 天 |
| 跑测试并核对产出 | 现有 607 条测试 + 用真实试卷比对渲染 | 0.5 天 |

合计 **1.5–2 天**。

## 七、风险与未验证项

**要留意的：**

- **拼版切分的判据可能要重新校准。** `pdf_split_pages.py` 靠扫描空白列找
  版面分界，它读的是像素。渲染差异 3.22% 虽不影响肉眼看，但空白列的
  判定阈值是当初用 PyMuPDF 调的，换库后需要拿真实试卷重新验一遍切分结果。
  这是本次替换**最大的不确定项**。
- **内嵌图提取的写法差异较大。** PyMuPDF 用 xref，pypdfium2 遍历页面对象，
  需要额外处理「同一张图被多页引用」的去重。
- **`doc_probe.py` 的降级逻辑要保留。** 它现在优先 `fitz`、失败再试
  `pymupdf`，都失败则给明确原因。换库后这段判断要改写但**行为必须保留**——
  装不上 PDF 库时得告诉用户原因，不能静默失败。

**没验证的：**

- **Mac 上的表现没测。** pypdfium2 在 macOS 有 arm64 wheel，但本机只在
  Windows 上实测过。
- **pylopdf 没测。** 如果 pypdfium2 后续出问题，它是备选，但中文与公式
  渲染质量未知。
- **超长文档的性能没测。** 只在 2 页样本上测过，几百页扫描件的行为不明。

## 八、结论与建议

**换成 pypdfium2 是可行的**，四类能力全部覆盖，渲染质量肉眼无差异，
包体减小约 39 MB，速度还略快。

**建议的推进方式**（如果决定做）：

1. 先做**薄封装层**，把 `open/render/text/images` 收敛到一处，
   让 5 个调用点不再直接依赖任何 PDF 库；
2. 封装层同时支持两种后端，用环境变量切换，**先并行跑一段时间**；
3. 拿真实试卷对比两边产出（这次的对比脚本可以直接复用），
   确认拼版切分结果一致后再切默认后端；
4. 切默认后，把 PyMuPDF 从 `requirements-pack.txt` 移除。

**不建议一次性替换后直接发版**——拼版切分的判据需要重新验证，
那是本项目最依赖 PDF 引擎精细行为的地方。

## 附：本轮用于验证的脚本

都在 `D:\workspace\.tmp-probe\` 下（临时探针，不是项目代码）：

| 脚本 | 用途 |
|---|---|
| `check_licenses.py` | 清点依赖许可证 |
| `check_pymupdf_usage2.py` | 统计 PyMuPDF 实际用到的能力 |
| `test_pdfium.py` | 四类能力可用性验证 |
| `test_pdfium_crop.py` | 裁剪渲染与文字层 |
| `test_pdfium_images.py` | 内嵌图提取 |
| `test_png_encode.py` | 无 PIL 的 PNG 编码 |
| `test_render_compare.py` | 两个引擎的像素级对比 |
| `test_diff_locate.py` | 差异区块定位 |
| `test_diff_visual.py` | 差异区块并排目视比对 |
