# 替换 PyMuPDF：调研与实施

> **状态：已完成实施，pylopdf 已成为默认 PDF 引擎。**
>
> 本文前半部分是替换前的调研（保留原始实测数据），第十一节起是实施结果。
> PyMuPDF 已从依赖与代码中**彻底移除**，包内不再有任何 AGPL 组件；调用点全部收敛到
> `apps/api/app/services/pdf_engine.py` 这一层，那里只有 pylopdf，
> 没有任何后端切换开关。
>
> 实施中推翻或修正了调研阶段的四处判断，都在第十一节「实施结果」里写明了
> 理由——**不要只读前半部分就动手**。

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

调研阶段的状态（实施阶段的补充见第十一节）。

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
| **macOS 完整链路** | **已验证（实施阶段补测）** | 发版包替换旧版 → 拆解 → 入库 → 原卷图 |

调研阶段判定的三个「剩余未知项」，实施阶段的结论：

| 未知项 | 结论 |
|---|---|
| 换库后切分阈值是否需要重标定 | **不需要**。真实 2-up 答题卡切点最多差 1 px |
| 内嵌图字节是否一致 | JPEG 完全相同；PNG 重编码但**像素相同** |
| macOS 上没有完整链路 | **已补测，通过**（见 11.6） |

## 十、工作量与实施步骤

| 项目 | 说明 | 估时 | 实际 |
|---|---|---|---|
| 薄封装层 | 统一 `open / render / text / images`，隔离库差异 | 0.5 天 | 0.5 天 |
| 改写 5 个调用点 | 参数映射，逻辑不变 | 0.5 天 | 0.5 天 |
| PNG 编码器 | 仅 pypdfium2 需要，约 40 行 | 0.2 天 | **不需要**（选 pylopdf） |
| 跑测试与产出核对 | 现有 610 条测试 + 真实试卷比对 | 0.5 天 | 0.7 天（多出双后端对照与 9 份真实样本） |

合计 **1.5–2 天**，实际约 2.2 天。多出的部分全在「双后端对照」——
这一项在调研时只当作可选步骤，实施时发现它是唯一能发现
「PNG 像素一致但字节不同」「文字层 pylopdf 更完整」这类差异的手段。

**建议的推进顺序：**

1. 先做封装层，把 `open / render / text / images` 收敛到一处，
   让 5 个调用点不再直接依赖任何 PDF 库；
2. 封装层同时支持两个后端，用环境变量切换，**先并行跑一段时间**；
3. 用 `verify_split_criteria.py` 之类的脚本对比两边产出；
4. 确认无误后切默认后端，把 PyMuPDF 从 `scripts/requirements-pack.txt` 移除。

不建议一次性替换后直接发版——第 2 步的并行期是发现边界情况成本最低的时机。

## 十一、实施结果（2026-12-08）

调研的推荐被采纳：**pylopdf 成为唯一的 PDF 引擎**，PyMuPDF 从依赖与代码中彻底移除。
以下只记实施阶段新得到的结论，以及与调研阶段的差异。

> 中间曾有过一段「双后端并存、用 `EXQM_PDF_ENGINE` 切换」的并行期，后来按用户
> 要求连开关一起删掉了：留着开关就是把 AGPL 组件重新带进依赖树的风险敞口。
> 那段时间的对照数据仍然有效（它就是下面 11.2 里几处纠正的依据），但**代码里
> 已不存在第二个后端**，本章所述的一律按单引擎理解。

### 11.1 落地形态

新增 `apps/api/app/services/pdf_engine.py`，把九类操作收敛成中性接口：

```python
with open_document(pdf) as doc:          # 路径或字节都行
    doc.page_count
    page = doc.page(0)                    # 0 起
    page.width / page.height              # pt，原点左上
    page.render(dpi=150, clip=[x0,y0,x1,y1])
    page.render(zoom=2.0)                 # 等价 dpi=144
    page.text()                           # 空串表示无文字层，不抛异常
    page.images()                         # -> [RawImage(width, height, ext, data)]
    doc.title / doc.toc                   # toc 页码统一成 1 起
```

改写的五个调用点：`doc_probe.py`、`ingest_llm.py`、`pdf_to_pages.py`、
`pdf_split_pages.py`、`pdf_native_pages.py`。它们都不直接 import 任何 PDF 库。

引擎：只有 pylopdf，`engine_name()` 恒返回 `pylopdf`，**没有任何环境变量能换掉它**。
导入失败时抛带修复指引的 `PdfEngineUnavailable`，不静默降级。

### 11.2 调研阶段判断错误、实施时纠正的四处

**一、PNG 编码差异比调研说的更大，而且方向相反。**

调研说「`pixmap.save()` 直接产出 PNG，省掉约 40 行编码器」，这点成立。
但没预料到**pylopdf 的 PNG 比 PyMuPDF 大得多**：

| 样本 | PyMuPDF | pylopdf | 倍数 |
|---|---|---|---|
| 大同中学卷 3 页 @150 dpi | 1907 KB | 2836 KB | 1.49× |
| 一中八上卷 6 页 @150 dpi | 5003 KB | 10589 KB | 2.12× |

差在压缩策略：pylopdf 用自适应行滤波（`paeth`/`up`/`sub` 混用），PyMuPDF
大多用「无滤波 + level 6」。用 `zlib` 把 pylopdf 的输出重压到 level 6，
体积降到 938 KB（比 PyMuPDF 的 864 KB 还小），**代价是每页多约 300 ms**，
是它自身渲染耗时的 10 倍。默认**不做**这个重压：出图是给人对照原卷看的，
体积不是瓶颈，而多等的 300 ms/页会直接落在用户身上。

> 附带一条实测：`zlib` level 9 在这个数据上比 level 6 只小 8%，却慢 12 倍
> （3796 ms vs 306 ms）。这类浮点密集的位图数据上，不要用 level 9。

**二、「出图尺寸差 1 px」是系统性向下取整，不是随机误差。**

调研写的「取整方式不同」不够准确。实测 pylopdf 对每条边**向下**取整、
PyMuPDF **向上**取整：

```
842 pt @150 dpi = 1754.17 px   → pylopdf 1754，PyMuPDF 1755
595 pt @150 dpi = 1239.58 px   → pylopdf 1239，PyMuPDF 1240
```

后果不是「图小一点」，而是**裁剪坐标必须从 `pix.width` 反推**。第一版
`pdf_split_pages` 沿用了 `page.rect.width / pix.width` 这个比例，正好是对的；
若有人改成「按 dpi 硬算像素→pt」，会整体偏移 1 px。这条已写进封装层的
模块文档，并在 `test_pdf_engine` 里钉住。

**三、内嵌图取原图的字节不一致，但像素一致。**

调研阶段只比了「分辨率一致」。实施时逐字节比了：

| 情形 | 结果 |
|---|---|
| 扫描件的 JPEG | **原始字节完全相同** |
| 页内的 PNG（如教材封面） | 字节不同，pylopdf 重编码后 15.6 MB → 8.7 MB |
| 上述 PNG 解出的像素 | **逐字节相同**（4346×6142×3） |

所以判据必须落在**解码后的像素**上，不能比文件大小。`test_pdf_io_contract`
就是按像素比的——第一版按字节比，在这条上直接失败，才发现这个差异。

**四、文字层 pylopdf 反而更完整。**

调研只验了「中文可取」。实施时逐页比对了 9 份真实 PDF 的文字层，发现
pylopdf 在某些教材版权页上**多读出整行**（「义务教育教科书 数学 八年级 下册」），
PyMuPDF 那一行是空的——渲染出来的页面上那行字是清晰可见的，说明是
PyMuPDF 漏读，pylopdf 是对的。

代价是行序可能不同（分栏/竖排页面上两个引擎给的行序不一致），以及
全角空格的码位可能不同（`\u2003` vs `\u2002`）。这两条都不影响
「数文字层字符数」与「关键词计数」这两项实际用法，但**不能拿文字层做
逐字节比对**。

### 11.3 真实验收数据

9 份真实 PDF（5 册课本 100–147 MB + 4 份试卷），两个后端各跑一遍
`doc_probe` + `ingest_llm.pdf_to_images` + `pdf_split_pages`：

| 项 | 结果 |
|---|---|
| 页数 | 9/9 一致 |
| 有无文字层判定 | 9/9 一致 |
| 资料类型（role）判定 | 9/9 一致 |
| 分页张数 | 9/9 一致 |
| 分页尺寸 | 最大差 1 px（PDFium 类向上取整所致） |
| 学科判定 | 8/9 一致，1 份 pylopdf 多读到一行标题（见上） |

拼版切分用真实 2-up 答题卡复验，切点位置逐点比较：

| 样本 | pylopdf 切点 | PyMuPDF 切点 | 张数 |
|---|---|---|---|
| 答题卡 p1 | `[825, 1613]` | `[825, 1612]` | 6 / 6 |
| 答题卡 p2 | `[814, 1613]` | `[814, 1613]` | 6 / 6 |
| 单页版式卷 ×5 | 无切点 | 无切点 | 5 / 5 |

**结论：调研「切分判据不需要重新标定」的判断成立。** 边界差 1 px 来自
整幅宽度本身差 1 px，换算回 pt 后差 0.16 pt，不影响任何判定。

### 11.4 性能实测（Windows，i7，6 页试卷）

| 场景 | pylopdf | PyMuPDF |
|---|---|---|
| 打开 + 全渲染 @150 dpi | 67 ms/页 | 126 ms/页 |
| 打开 + 全渲染 @100 dpi（455 页书） | 18 ms/页 | 28 ms/页 |

比调研阶段测得的数字慢（调研是 17 ms vs 33 ms 单页），因为这一轮跑的是
完整调用链（含 `PdfEngine.open_document` 的包装与每页 `page()` 对象构造），
不是裸 `pixmap()`。比值仍然接近 2×。

### 11.5 体积

| 项 | 体积 |
|---|---|
| PyMuPDF 1.25.5（`site-packages/pymupdf`） | 47.1 MB |
| pylopdf 0.16.1（`site-packages/pylopdf`） | 25.7 MB |
| pylopdf wheel | 9.8 MB |

**净减 21.4 MB**，比调研估的 39 MB 少——调研拿 pypdfium2 的 8.1 MB 做基准，
而 pylopdf 实际解压后是 25.7 MB。这个差距来自 `pylopdf_core.pyd` 内嵌了
渲染器与字体处理，比上游宣称的更大。

发布包实测：Windows 35.6 MB → **27.7 MB**，macOS arm64 → **30.2 MB**。

### 11.6 macOS 完整链路验证（2026-12-08，补上调研遗留的未知项）

调研阶段只验了能力与性能，没跑完整链路；11.7 曾把它列为未做项。现已补测。

测试方法：用 `build_release.py` 在 Windows 上给 mac arm64 打包（运行时由
python-build-standalone 抓取，依赖 wheel 按目标平台标签校验），把包传到
Mac 上替换旧版（1.1.4 / pymupdf），保留用户的 `data/`。

**环境**：macOS 27.2.1 · arm64 · Python 3.12.16 · pylopdf 0.16.1。

| 项目 | 结果 |
|---|---|
| 包内 `import pylopdf` | 通过；`pymupdf` 已彻底不在包里 |
| `resolve_backend()` | 返回 `pylopdf`；`available_backends()` 只有 `['pylopdf']` |
| 随包 12 个脚本导入 | 全部通过 |
| 服务启动 + `/api/health` | 通过，schema 自动迁移 v7 → v8 |
| `/api/version` | `1.1.8 macos-arm64 packaged:true` |
| `/api/ingest/probe` | 6 页 / 有文字层 / role=misc，与 Windows **完全一致** |
| docx → bundle | **24 题 / 19 张题图 / 7 页原卷图**，与 Windows 一致 |
| 入库 | 24 题 0 隔离，`page_assets` 7 条，题型 11 单选 / 6 填空 / 7 解答 |
| 出图目视 | 中文、彩色样式、几何图形、坐标轴、上下标、∠/⊇ 全部清晰正确 |

渲染尺寸与 Windows 逐个相同（`1241×1754`、`1754×1239`、`1239×1754`）——
说明两台机器的取整行为一致，不是平台相关的。

**performance**：分页出图 28–71 ms/页（150 dpi），探测 2–11 ms，
3 页渲染 24–84 ms。比 Windows 略快，符合调研阶段「macOS 上快得多」的观察。

**一处需要说明的数字差异**：Windows 上同一份 docx 出 15 页原卷图，Mac 上 7 页。
不是切分差异——RevSheaf 在 Mac 上转出的 PDF **本身就是 7 页竖版 A4**
（逐页 595.3×841.9 pt），没有拼版页；Windows 那份 PDF 含拼版页，被切成 15 张。
这是 LibreOffice 引擎在两端的排版差异（第 23 轮交接已记录「字体与行距略有差异」），
与 PDF 引擎替换无关。

### 11.7 新增的测试

| 文件 | 条数 | 守什么 |
|---|---|---|
| `test_pdf_engine.py` | 17 | 封装层契约：引擎固定不可配置、clip 坐标语义、向下取整、紧密打包 RGB、内嵌图按页取、异常出口 |
| `test_pdf_io_contract.py` | 8 | 四个调用点的产出正确：探测结果、成图像素尺寸、内嵌图像素、分页尺寸 |
| `test_pdf_split.py` | 7 | 切分判据（纯函数 5 条 + 真实渲染位图端到端 1 条 + 造图边界 1 条） |
| `test_third_party_licenses.py` | 12 | 依赖里不得再出现 PyMuPDF；清单须写明「不含强著佐权」，且不得再承诺「可切回」 |

`test_pdf_split.py` 用 pylopdf 自己造合成 PDF，不依赖任何外部素材。

合计 **641 passed / 1 skipped**（替换前 610）。

> 双后端并行期曾有 5 条「两引擎产出一致」的对照测试。删掉第二后端之后它们
> 只能跳过，等于没有内容，于是改写成**单引擎的确定值断言**：分页尺寸钉死为
> `1239×1754`（取整方向变了会立刻失败），切点钉死为 `[610, 1210]`。
> 这比对照更有用——对照只在两边都装得上时才跑，确定值任何时候都跑。

### 11.8 仍未验证的事

- **macOS 上只验了完整拆解链路，没验「拆分后入库再组卷出 PDF」的末段。**
  实测到了「docx → bundle → 入库 → 原卷图落盘」，组卷与 PDF 导出未在 Mac 上跑；
  后者依赖 Playwright + Edge，与 PDF 引擎替换无关，但仍是未做项。
- **长文档只验到 455 页 / 42 MB。** 5 册课本 100–147 MB 的渲染与分页都跑通了，
  但没做内存峰值测量。
- **异常 PDF 结构未经大规模检验，而且已经没有任何备用引擎。**
  pylopdf 上游把自己标为 `Development Status :: 7 - Inactive`，这个信号要当真。
  双后端并行期时还可以切回旧引擎试一次；现在那条路没了，
  遇到打不开的 PDF 只能换一份文件或等上游修复。
- **加密 PDF 只验了「能传 password 参数」。** 没有真实的加密样本可测。

## 十二、剩余风险

- **切分样本量有限。** 验收用了 2 份拼版 + 5 份单页，共 7 份。若遇到特殊版式
  （极窄页缝、多栏排版）导致切分异常，先怀疑 `max(px) < 246` 这个阈值。
- **pylopdf 生态较新，且没有回退引擎。** 0.16.x 且上游标为 Inactive，这是本次
  替换最主要的技术风险。曾经的缓解手段是「双后端 + 环境变量切换」，现在那条路
  已删除——保留开关等于给 AGPL 组件留一条重新进树的路径。**遇到 pylopdf
  打不开的 PDF，目前没有备用引擎可换，只能换一份文件或等上游修复。**
  详见 [THIRD-PARTY-LICENSES.md](../THIRD-PARTY-LICENSES.md)。
- **出图体积比旧引擎大 1.5–2 倍。** 已量化，不影响内容；要压小可以
  加一步 `zlib` 重压，代价是每页多 100–300 ms，默认没做。
- **文字层的行序与空格码位不固定。** 只用于字符数统计与
  关键词计数时无影响，做逐字节比对会误判。

## 附：验证脚本

以下脚本位于本地探针目录（临时工具，不入库），可按需重跑。前一组是调研阶段
用过的，后一组是实施阶段新增的。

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
| `probe_pylopdf_api.py` | pylopdf 0.16.1 实际 API 签名与行为（实施） |
| `cmp_engines.py` | 两引擎逐页对照：文字、内嵌图、尺寸（实施） |
| `probe_png_fidelity.py` | 内嵌 PNG 重编码后像素是否一致（实施） |
| `probe_png_size.py` | 两引擎出图体积对比（实施） |
| `probe_recompress.py` | `zlib` 重压的体积/耗时权衡（实施） |
| `probe_cut_positions.py` | 两引擎切点位置逐点比较（实施） |
| `verify_split_real.py` | 真实 2-up 答题卡经真实脚本的端到端切分（实施） |
| `e2e_real_pdfs.py` | 9 份真实 PDF × 2 后端的全链路对照（实施） |
| `smoke_pdf_engine.py` | 封装层冒烟：两种后端、字节输入、异常路径（实施） |
