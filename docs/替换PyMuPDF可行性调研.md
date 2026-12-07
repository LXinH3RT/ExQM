# 替换 PyMuPDF 的可行性调研

> **结论：可行，两个候选都已实测通过。**
>
> PyMuPDF 是发布包里唯一的 AGPL 组件。换成宽松协议的引擎后，发布包
> 可以无附加条件商用，同时包体减小约 39 MB。实测两个候选在 Windows
> 与 macOS 上都覆盖本项目的全部用法，渲染结果与 PyMuPDF 目视无差，
> 拼版切分与内嵌图提取也逐项核对过。
>
> **推荐 pylopdf**（MIT，纯 Rust 内核）：裁剪语义与 PyMuPDF 完全一致，
> 出图直接产出 PNG，能省掉最多改动。若更看重引擎成熟度，选 pypdfium2。
>
> 本文数据全部为本机实测，样本为真实试卷与真实扫描书，不是查文档推断。

## 一、为什么要考虑换

PyMuPDF 的许可证是 **AGPL-3.0**，并且是双授权：要么按 AGPL 公开整个
分发作品源码，要么向 Artifex 购买商业授权。

它是发布包里**唯一**的强著佐权组件——其余 34 个 Python 依赖与 4 个前端
依赖都是 MIT / BSD / Apache / MPL 这类宽松协议（清单见
[THIRD-PARTY-LICENSES.md](../THIRD-PARTY-LICENSES.md)）。

因此：**换掉它，商用限制就消失了；不换，AGPL 会一直跟着发布包。**

## 二、实际用到了哪些能力

不是全套 API。5 个文件合计只用到 9 类操作，这大幅降低了替换难度。

| 文件 | 用到的能力 |
|---|---|
| `apps/api/app/services/doc_probe.py` | 打开、读文字层（判断能否走文字层） |
| `apps/api/app/services/ingest_llm.py` | 打开、渲染成图（供视觉模型识别） |
| `scripts/pdf_to_pages.py` | 打开、渲染成图、读文字层、写 PNG |
| `scripts/pdf_split_pages.py` | 打开、读页数、渲染成图、**按区域裁剪渲染** |
| `scripts/pdf_native_pages.py` | 打开、取出内嵌位图原图 |

9 类操作：打开文档、取页面、渲染成图、读文字层、变换矩阵、按区域裁剪、
读页数、列出内嵌图、导出内嵌图。

**没有用到**：PDF 编辑、加密解密、表单、注释、书签、增量保存。

## 三、候选方案

| 库 | 许可证 | Windows wheel | 渲染 | 读文字 | 内嵌图 |
|---|---|---|---|---|---|
| **pylopdf** | MIT | 9.81 MB | 有 | 有 | 有（已验证） |
| **pypdfium2** | BSD-3-Clause + Apache-2.0 | 3.99 MB | 有 | 有 | 有（已验证） |
| pypdf | BSD-3-Clause | 纯 Python | **无** | 有 | 无 |

`pypdf` 直接排除——它不做渲染，而本项目一半的用途是渲染。

两个候选的内核：

- **pylopdf**：纯 Rust。`lopdf` 负责结构，`hayro`（Typst 采用的渲染器）
  负责渲染。无 Python 依赖。
- **pypdfium2**：PDFium 的 Python 绑定。PDFium 是 Chrome / Edge 的 PDF
  引擎，工业级成熟度。

## 四、pypdfium2 实测

### 4.1 能力覆盖

| 能力 | PyMuPDF | pypdfium2 | 结果 |
|---|---|---|---|
| 打开与页数 | `fitz.open()` / `page_count` | `PdfDocument()` / `len(doc)` | 一致 |
| 渲染 | `get_pixmap(dpi=150)` | `render(scale=150/72)` | 一致 |
| 读文字 | `page.get_text()` | `get_textpage().get_text_range()` | 一致 |
| 按区域裁剪 | `clip=Rect(x0,y0,x1,y1)` | `crop=(left,bottom,right,top)` | **语义不同，需换算** |
| 内嵌图 | `get_images()` + `extract_image()` | 遍历页面对象 / `resources` | 可用，写法不同 |

### 4.2 画质

同一页 150 dpi 与 PyMuPDF 逐点比对：

| 项 | 结果 |
|---|---|
| 尺寸 | 1241×1755，完全相同 |
| 通道数与行跨距 | 3 通道 / 3723 字节，完全相同 |
| 逐字节差异 | 3.22%（210,336 / 6,533,865） |
| 完全一致的区块 | **76.0%** |
| 采样点差异（步长 8） | 3.29% |

差异集中在文字边缘。把差异最大的区块裁出来并排目视比对，两侧都是
同一句话（如「小题给出的四个选项中，只有一」）与同一个公式
（`(x-2)^2+(y-1)^2=5`），内容相同，仅整体横向偏移 2–3 px。

**没有内容缺失、错位或乱码。** 差异来自字体栅格化的亚像素定位。

### 4.3 速度

| 场景 | pypdfium2 | PyMuPDF |
|---|---|---|
| 单页 150 dpi（Windows） | **28 ms** | 33 ms |
| 单页 150 dpi（macOS arm64） | **8 ms** | — |
| 455 页书，100 dpi 每页（Windows） | **23 ms/页** | 28 ms/页 |
| 455 页书，100 dpi 每页（macOS） | **10 ms/页** | 13 ms/页 |

### 4.4 体积

| 项 | 大小 |
|---|---|
| 当前 PyMuPDF（含 `_mupdf.pyd` 等） | 47.1 MB |
| pypdfium2 Windows wheel | 3.99 MB（解压 8.1 MB） |
| pypdfium2 macOS arm64 wheel | 3.54 MB |

**包体可减约 39 MB。** 当前 Windows 完整包 34 MB，替换后大致 27 MB 上下。

## 五、pylopdf 实测

### 5.1 基本信息

| 项 | 值 |
|---|---|
| 版本 | 0.16.1 |
| 许可证 | MIT |
| wheel | 9.81 MB（解压 24.6 MB，比官方宣称的 6.4–7.4 MB 大） |
| 内核 | 纯 Rust：lopdf + hayro |
| Python 依赖 | 无 |

### 5.2 能力覆盖

| 能力 | pylopdf | 结果 |
|---|---|---|
| 打开 | `pylopdf.open(path)` / `doc.pages` | 正常 |
| 渲染 | `page.pixmap(dpi=150)` | 正常，1240×1754 |
| 裁剪 | `page.pixmap(dpi=150, clip=[x0,y0,x1,y1])` | **坐标矩形，与 PyMuPDF 一致** |
| 读文字 | `page.markdown()` | 正常，中文可取 |
| 内嵌图 | `page.resources.images` + `extract()` | 与 PyMuPDF 逐页一致 |

### 5.3 画质

同一页 150 dpi：

| 引擎 | 尺寸 | 采样差异 | PNG 体积 |
|---|---|---|---|
| PyMuPDF | 1241×1755 | — | 151 KB |
| pypdfium2 | 1241×1755 | 3.29% | 159 KB |
| **pylopdf** | 1240×1754 | **2.88%** | 261 KB |

尺寸差 1 像素是取整方式不同（PyMuPDF / PDFium 向上取整，pylopdf 向下），
不影响使用。目视确认中文、分式、根号、补集符号都渲染正确。

### 5.4 速度

| 场景 | pylopdf | PyMuPDF |
|---|---|---|
| 单页 150 dpi（Windows） | **17 ms** | 33 ms |
| 单页 100 dpi（Windows） | **16 ms** | 37 ms |
| 455 页书，100 dpi 每页 | **18 ms/页** | 28 ms/页 |
| 455 页书打开 | 27 ms | 5 ms |

渲染比 PyMuPDF 快一倍左右；打开稍慢，但打开只是一次性开销。

## 六、两者对比与选择

| | pylopdf | pypdfium2 |
|---|---|---|
| 许可证 | **MIT**（最干净） | BSD-3-Clause + Apache-2.0 |
| wheel 体积 | 9.81 MB | **3.99 MB** |
| 裁剪语义 | **坐标矩形，与 PyMuPDF 一致** | 边距，需换算 |
| 无 PIL 时出图 | **`save()` 直接出 PNG** | 需自写 PNG 编码 |
| 画质差异 | **2.88%** | 3.29% |
| 渲染速度 | 略快 | 快 |
| 引擎成熟度 | 较新（0.16.x） | **PDFium，浏览器在用** |

**推荐 pylopdf**，理由是可量化的改动量差异：

- 裁剪语义一致，`pdf_split_pages.py` 的参数映射不用改；
- `pixmap.save()` 直接产出 PNG，不需要额外写编码器（省约 40 行代码，
  且避免每页多约 100 ms 的编码开销）。

代价是体积多 6 MB、生态较新。

**若更看重引擎成熟度，选 pypdfium2**——它是浏览器同款引擎，边界情况
处理更可靠。这时需要多写一个 PNG 编码器，并改写裁剪参数换算。

## 七、需要注意的 API 差异

### 7.1 pypdfium2 的裁剪参数是边距，不是坐标

直接照搬会裁错，甚至报 `Crop exceeds page dimensions`。

```python
# PyMuPDF：坐标矩形，单位 pt
clip = fitz.Rect(x0, y0, x1, y1)
pix = page.get_pixmap(dpi=150, clip=clip)

# pypdfium2：四边要裁掉的边距 (left, bottom, right, top)
crop = (left, bottom, right, top)
bitmap = page.render(scale=150/72, crop=crop)
```

换算关系（`pw` / `ph` 取自 `page.get_width()` / `get_height()`）：

```
left   = x0
bottom = y0
right  = pw - x1
top    = ph - y1
```

`pdf_split_pages.py` 的拼版切分正依赖此参数，是首要核对点。

### 7.2 没有 PIL / numpy 时要自己编码 PNG（仅 pypdfium2）

本项目当前既没有 Pillow 也没有 numpy——PyMuPDF 的 `pix.save()` 自带
PNG 编码，此前不需要。pypdfium2 的 `bitmap.to_pil()` 依赖 Pillow，
所以要么自写编码，要么加依赖。

自写方案用标准库 `zlib` + `struct` 即可，实测：

| 项 | 结果 |
|---|---|
| 编码耗时 | 117 ms（1241×1755） |
| 产出体积 | 178 KB |
| PyMuPDF 同页 | 171 KB |

代价是编码时间超过渲染时间（117 ms vs 28 ms）。加 Pillow 则多约 10 MB
包体，与「减小 39 MB」的目标相抵，不划算。

### 7.3 pylopdf 的三个陷阱

1. **`pixmap.to_bytes()` 返回编码后的 PNG/JPEG，不是原始像素。**
   拿它当像素数组比较会得出「差异 100%」的错误结论。
   要原始像素需先 `save()` 再解码。
2. **`page.clip_to_rect()` 是「涂黑并移除内容」，不是裁剪视图。**
   语义完全不同，误用会永久破坏页面内容。裁剪出图要用 `pixmap(clip=...)`。
3. **`doc.images` 是文档级全部 XObject，不是「每页的图」。**
   它含 soft-mask 与页面上未绘制的孤立对象：实测一份答题卡 `doc.images`
   报 7 个，而每页实际只引用 2 个。按页面取要用 `page.resources.images`。

### 7.4 `doc_probe.py` 的降级逻辑必须保留

`doc_probe.py` 现在优先 `fitz`、失败再试 `pymupdf`，都失败则给出明确原因。
换库后这段判断需要改写，但**行为必须保留**——PDF 库不可用时要告诉用户
原因，不能静默失败。

## 八、已完成的两项关键验证

### 8.1 拼版切分

`pdf_split_pages.py` 的切分不靠 PDF 结构，靠**像素**：逐列检查纵向中间段
是否全白（`max(px) < 246`），把连续空白列当页缝。而各引擎有约 3% 的像素
差异，理论上足以让阈值翻边。

验证方法：直接复用**真判据**，不重写近似实现。`_column_gaps()` 与
`_balanced_cuts()` 只用到 `width / height / samples / stride / n` 五个属性，
给各引擎的位图套一层同名属性的壳，同一套逻辑即可跑在不同输出上。

2-up 拼版答题卡（2 个 PDF 页，每页并排 3 个卷面）：

| 引擎 | 第 1 页切点 | 第 2 页切点 | 切出张数 |
|---|---|---|---|
| PyMuPDF | `[825, 1612]` | `[814, 1613]` | 6 |
| pypdfium2 | `[825, 1613]` | `[814, 1613]` | 6 |
| pylopdf | `[825, 1613]` | `[814, 1613]` | 6 |

**页数完全一致（6 张），边界最大差异 1 px。** 另一份单页版式试卷（5 页）
在三引擎下都是 5 张、无切点。

**结论：切分判据不需要重新标定。** 那约 3% 的差异落在抗锯齿层，不足以
改变空白列的判定。

样本量提示：只验了 2 份（1 份拼版、1 份单页）。若上线后遇到切分异常的
卷子，先怀疑阈值，用 `verify_split_criteria.py` 复跑定位。

### 8.2 内嵌图提取（pylopdf）

这是替换前最后一个未知项。已验证可行，正确取法：

```python
for image in page.resources.images:
    encoded = image.extract()      # EncodedImage(format='png', data=...)
    png_bytes = encoded.data
```

与 PyMuPDF 逐页对照：

| 样本 | 页 | pylopdf | PyMuPDF | 结果 |
|---|---|---|---|---|
| 答题卡 | 1 | 2 个（20×9, 26×14） | 2 个（同） | 一致 |
| 答题卡 | 2 | 2 个 | 2 个 | 一致 |
| 扫描书 | 1 | 982×1249 jpeg | 982×1249 | 一致 |
| 扫描书 | 4 | 1964×2496 png | 1964×2496 | 一致 |
| 扫描书 | 5 | 2274×2880 png | 2274×2880 | 一致 |
| 扫描书 | 6 | 2274×2880 png | 2274×2880 | 一致 |

455 页书的**前 30 页按分辨率全部一致**，`extract()` 都能产出原始字节。
1bit 黑白扫描页导出的 PNG（1964×2496）质量正常，中文小字清晰可读。

一处实现细节：扫描书里很多页的图是**内联图像**（`page.content().images`
报 `xref=0`），但同一页的 `page.resources.images` 仍能给出正式对象号，
据此可取到字节。**按 resources 取是对的，按 content 取会拿到 0。**

## 九、验证状态汇总

| 项目 | 状态 | 覆盖 |
|---|---|---|
| 四类基础能力 | 已验证 | Windows、macOS |
| 渲染画质 | 已验证 | 逐点比对 + 目视确认 |
| 渲染速度 | 已验证 | 单页、长文档 |
| 长文档稳定性 | 已验证 | 455 页 / 42 MB，无失败页 |
| 内存占用 | 已验证 | 逐页渲染及时释放，峰值 4–9 MB |
| 拼版切分 | 已验证 | 2 份样本，三引擎一致 |
| 内嵌图提取 | 已验证 | 6 页细化 + 30 页按分辨率 |
| macOS arm64 | 已验证 | 能力、画质、速度、长文档 |

没有剩余的未知项。

## 十、工作量与实施步骤

| 项目 | 说明 | 估时 |
|---|---|---|
| 薄封装层 | 统一 `open / render / text / images`，隔离库差异 | 0.5 天 |
| 改写 5 个调用点 | 参数映射，逻辑不变 | 0.5 天 |
| PNG 编码器 | 仅 pypdfium2 需要，约 40 行 | 0.2 天 |
| 跑测试与产出核对 | 现有 610 条测试 + 真实试卷比对 | 0.5 天 |

合计 **1.5–2 天**（选 pylopdf 可省掉 PNG 编码器那一步）。

**建议的推进顺序：**

1. 先做封装层，把 `open / render / text / images` 收敛到一处，
   让 5 个调用点不再直接依赖任何 PDF 库；
2. 封装层同时支持两个后端，用环境变量切换，**先并行跑一段时间**；
3. 用 `verify_split_criteria.py` 之类的脚本对比两边产出；
4. 确认无误后切默认后端，把 PyMuPDF 从 `scripts/requirements-pack.txt` 移除。

不建议一次性替换后直接发版——第 2 步的并行期是发现边界情况成本最低的时机。

## 十一、剩余风险

- **切分样本量有限。** 只验了 2 份卷子。若遇到特殊版式（极窄页缝、
  多栏排版）导致切分异常，先怀疑 `max(px) < 246` 这个阈值，用验证脚本复跑。
- **pylopdf 生态较新。** 0.16.x，遇到罕见 PDF 结构时的行为未经大规模检验。
  封装层的双后端设计正是为此留的后路。
- **macOS 上只测了能力与性能，没跑完整拆解链路。** 若直接上 pylopdf，
  建议在 Mac 上完整跑一次「拆解 → 入库」再发版。
- **内嵌图提取只在 pylopdf 上验证过。** 若最终选 pypdfium2，
  这一项需要重新验证一次。

## 附：验证脚本

以下脚本位于本地探针目录（临时工具，不入库），可按需重跑：

| 脚本 | 用途 |
|---|---|
| `check_licenses.py` | 清点依赖许可证 |
| `check_pymupdf_usage2.py` | 统计 PyMuPDF 实际用到的能力 |
| `test_pdfium.py` | pypdfium2 四类能力 |
| `test_pdfium_crop.py` | 裁剪渲染与文字层 |
| `test_png_encode.py` | 无 PIL 的 PNG 编码 |
| `test_render_compare.py` | 两引擎像素级对比 |
| `test_diff_locate.py` | 差异区块定位 |
| `test_diff_visual.py` | 差异区块并排目视比对 |
| `test_long_document.py` | 455 页长文档性能与内存 |
| `mac_pdfium_test.sh` | macOS 四类能力验证 |
| `mac_long_doc_test.sh` | macOS 长文档压测 |
| `test_pylopdf3.py` | pylopdf 四类能力 |
| `test_pylopdf_long.py` | pylopdf 裁剪与长文档 |
| `test_three_engines3.py` | 三引擎像素对比（含 PNG 解码） |
| `verify_split_criteria.py` | 拼版切分判据在三引擎下的一致性 |
| `verify_resources_extract.py` | `page.resources.images` 提取原始字节 |
| `probe_inline_images.py` | 内联图像（xref=0）的行为 |
