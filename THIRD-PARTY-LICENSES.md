# 第三方组件与许可证

本项目的**自有代码**采用 [MIT 许可证](LICENSE)。免安装发布包里还带着若干第三方
组件，它们各自适用自己的许可证——**这些许可证约束的是你如何使用本项目的产物，
而不是本项目自身代码的授权方式**。

## 结论：不含任何强著佐权（copyleft）组件

此前发布包里唯一一项有商用限制的是 PyMuPDF（AGPL-3.0），现已替换为
**pylopdf（MIT）**。因此包内 35 个 Python 依赖与 4 个前端依赖**全部是宽松
协议**（MIT / BSD-3-Clause / Apache-2.0 / MPL-2.0 / PSF-2.0），可以自由商用
与再分发，不附带源码公开义务。

> 1.2.0 之前的版本仍含 PyMuPDF。若你拿到的是旧包，见文末「历史：为什么换掉了
> PyMuPDF」。

## PDF 引擎：pylopdf

| 项 | 说明 |
|---|---|
| 版本 | 0.16.1 |
| 许可证 | MIT |
| 内核 | 纯 Rust：`lopdf` 负责结构，`hayro` 负责渲染 |
| Python 依赖 | 无 |
| 用途 | 打开 PDF、页面渲染成图、读文字层、按区域裁剪、提取内嵌位图 |

pylopdf 的编译扩展内嵌了若干 Rust crate，随 wheel 分发的
`pylopdf-0.16.1.dist-info/licenses/` 目录里带有完整的第三方声明
（`NOTICE.md` 与 `LICENSES/`），包括：

| 组件 | 许可证 | 用途 |
|---|---|---|
| krilla | MIT 或 Apache-2.0 | OpenType 文本生成、字体子集化 |
| HarfRust | MIT | OpenType 字形排版 |
| zune-jpeg / jpeg-encoder | MIT 或 Apache-2.0（后者另含 IJG） | JPEG 编解码 |
| pdf-base14-metrics | MIT（字体度量数据为 APAFML） | Standard 14 字体宽度 |
| read-fonts（AGL） | MIT 或 Apache-2.0（字表数据 BSD-3-Clause） | 字形名反查 |
| unicode-linebreak / unicode-segmentation / unicode-bidi | Apache-2.0 / MIT | 断行、字素切分、双向文本 |
| self_cell | Apache-2.0 或 GPL-2.0（本项目按 Apache-2.0 使用） | 自引用渲染快照 |

上述都允许商业再分发。`NOTICE.md` 与各许可证原文随包分发，无需另行索取。

### 需要知道的实际取舍

- **成熟度较低。** 上游把自己的 Development Status 标为 `7 - Inactive`，
  版本号还在 0.16.x。此前项目用的是 PDFium 级别的工业级引擎。
- **因此保留了双后端。** `app/services/pdf_engine.py` 同时支持 pylopdf 与
  PyMuPDF，用环境变量 `EXQM_PDF_ENGINE` 切换。遇到 pylopdf 处理不了的
  罕见 PDF，临时切回 PyMuPDF 即可绕开（那时该机器上的 AGPL 义务又会出现，
  自行判断）。
- **出图体积更大。** 同一页 150 dpi 的 PNG，pylopdf 产出约为 PyMuPDF 的
  1.5–2 倍（实测 1907 KB → 2836 KB、5003 KB → 10589 KB）。内容像素一致，
  只是压缩策略不同；用 `zlib` 重压可降到与 PyMuPDF 相当，但代价是每页多
  100–300 ms，默认没有做。

## Python 依赖

全部为宽松许可证，可自由商用与再分发。

### MIT

| 组件 | 版本 |
|---|---|
| fastapi | 0.115.6 |
| pydantic | 2.9.2 |
| pydantic-core | 2.23.4 |
| annotated-types | 0.8.0 |
| typing-extensions | 4.16.0（PSF-2.0） |
| anyio | 4.16.0 |
| sniffio | 1.3.1 |
| h11 | 0.16.0 |
| pyyaml | 6.0.4 |
| httptools | 0.9.0 |
| watchfiles | 1.2.0 |
| uvloop | 0.23.0 |
| sqlalchemy | 2.0.36 |
| greenlet | 3.5.6 |
| jsonschema | 4.26.0 |
| jsonschema-specifications | 2025.9.1 |
| attrs | 26.1.0 |
| referencing | 0.37.0 |
| rpds-py | 2026.9.1 |
| six | 1.17.0 |
| pylopdf | 0.16.1 |

### BSD-3-Clause

| 组件 | 版本 |
|---|---|
| starlette | 0.41.3 |
| uvicorn | 0.54.0 |
| click | 8.5.1 |
| colorama | 0.4.6 |
| python-dotenv | 1.2.4 |
| websockets | 17.4.0 |
| httpx | 0.27.2 |
| httpcore | 1.0.9 |
| idna | 3.20 |
| webencodings | 0.6.1 |
| tinycss2 | 1.5.1 |

### Apache-2.0

| 组件 | 版本 |
|---|---|
| python-multipart | 0.0.34 |
| bleach | 6.4.0 |

### 其它

| 组件 | 版本 | 许可证 |
|---|---|---|
| certifi | 2026.11.20 | MPL-2.0 |
| typing-extensions | 4.16.0 | PSF-2.0 |

## 前端依赖

前端产物会打进发布包，因此一并列出。

| 组件 | 包名 | 版本 | 许可证 |
|---|---|---|---|
| Vue | `vue` | 3.5 | MIT |
| Vue Router | `vue-router` | 4.5 | MIT |
| KaTeX | `katex` | 0.16 | MIT |
| DOMPurify | `dompurify` | 3.1 | MPL-2.0 或 Apache-2.0（双选） |

## 运行时

| 组件 | 版本 | 许可证 |
|---|---|---|
| Python（CPython） | 3.12.16 | PSF-2.0 |

发布包内自带一份完整的 Python 运行时，其许可证文件随附于
`python/LICENSE.txt`。

## 每个依赖的许可证原文

各 Python 依赖的许可证原文随包分发，位于该组件对应的
`dist-info/licenses/`（或 `dist-info/LICENSE`）目录下，无需另行索取。

## 可选：RevSheaf

本项目**不分发** RevSheaf。若用户自行安装，本项目只调用它的命令行接口；
RevSheaf 与其自带的 LibreOffice 引擎适用各自的许可证，与本项目的 MIT 授权无关。

## 历史：为什么换掉了 PyMuPDF

1.2.0 之前，PDF 处理依赖 PyMuPDF 1.25.5，许可证是 **AGPL-3.0-or-later**。
它与底层 MuPDF 由 Artifex Software 双授权发行：要么按 AGPL 公开整个分发
作品的源码，要么购买商业授权。

AGPL 比 GPL 更严格的一点是「网络使用也算分发」——把本项目部署成服务器供
他人通过网络使用，同样触发源码公开义务，即使没有把文件交给对方。当时的
实际影响是：**把产物打包成商业软件、部署成在线服务，或在要求代码保密的
公司内部大规模部署，都需要先取得商业授权**。

替换的可行性、实测数据与工作量评估在
[替换 PyMuPDF 可行性调研](docs/替换PyMuPDF可行性调研.md)。替换后用到的
四类能力（渲染、读文字层、按区域裁剪、取内嵌位图）在两个引擎上逐项对照过：
渲染画质 2.9% 的逐点差异落在抗锯齿层，拼版切分切点最多差 1 px，内嵌位图
像素完全一致。

若要临时切回 PyMuPDF（例如某份 PDF 只有它能打开），设
`EXQM_PDF_ENGINE=pymupdf` 即可——那时 AGPL 义务随之重新适用。

## 关于本文件

本文件是许可证事实的汇总，**不是法律意见**。各组件的许可证以其官方发布为准：
若本文件与组件自带的许可证原文有冲突，以原文为准。

版本对应关系以 `scripts/requirements-pack.txt` 为准；升级依赖时请同步更新本文件。
