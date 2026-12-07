# 第三方组件与许可证

本项目的**自有代码**采用 [MIT 许可证](LICENSE)。但免安装发布包里还带着
若干第三方组件，它们各自适用自己的许可证——**这些许可证约束的是你如何使用
本项目的产物，而不是本项目自身代码的授权方式**。

如果你打算把本项目的产物用于商业用途，请先读**「需要特别留意的一项」**。

## 需要特别留意的一项

### PyMuPDF — AGPL-3.0-or-later

| 项 | 说明 |
|---|---|
| 版本 | 1.25.5 |
| 许可证 | GNU Affero General Public License v3.0 或更高版本 |
| 用途 | 读取 PDF：页面渲染成图、读文字层、提取内嵌图、合并页图 |
| 影响面 | **整个分发包** |
| 商业授权 | 可向 Artifex Software 购买，购买后不受 AGPL 约束 |

PyMuPDF 与它底层的 MuPDF 由 Artifex Software 双授权发行：开源版是 AGPL，
另一条路是商业授权（<https://pymupdf.io/licensing>）。

AGPL 要求：**你分发或通过网络提供服务时，必须把整个作品的完整源码以 AGPL
公开**。它比 GPL 更严格的一点是「网络使用也算分发」——把本项目部署成服务器
供他人通过网络使用，同样触发源码公开义务，即使你没有把文件交给对方。

因此下面这些场景需要购买商业授权、或按 AGPL 公开源码：

- 把本项目的产物打包成商业软件对外销售；
- 部署成在线服务（SaaS）供他人使用；
- 在公司内部大规模部署，且要求代码保密。

下面这些场景通常不受影响（但**不构成法律意见**，自行判断或咨询律师）：

- 个人、家庭自用；
- 单个班级、单个教师在自己电脑上使用；
- 学校内部作为教学工具使用，不对外提供网络服务。

> 真要做商业用途，AGPL 的边界（尤其「内部使用算不算分发」）请找律师确认。

**如果希望产物能无条件商用**，可以换掉这个依赖。本项目实际只用到它的
渲染、读文字、取内嵌图、按区域裁剪四类能力，已有宽松协议的替代方案，
实测渲染结果肉眼无差异、包体还能减小约 39 MB。可行性、工作量与风险见
[替换 PyMuPDF 可行性调研](docs/替换PyMuPDF可行性调研.md)。

## Python 依赖

除 PyMuPDF 外全部为宽松许可证，可自由商用与再分发。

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

## 关于本文件

本文件是许可证事实的汇总，**不是法律意见**。各组件的许可证以其官方发布为准：
若本文件与组件自带的许可证原文有冲突，以原文为准。

版本对应关系以 `scripts/requirements-pack.txt` 为准；升级依赖时请同步更新本文件。
