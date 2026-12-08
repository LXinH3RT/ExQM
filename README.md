# ExQM

题目精加工与题库组卷的融合体：把「原件 → 精加工 → 结构化题目 → 事实题库 → 组卷 → 试卷导出」这条流水线固化成一套系统。

**FastAPI + Vue 3 + SQLite** · **单人本地部署** · **公式原生渲染**

[![Release](https://img.shields.io/github/v/release/LXinH3RT/ExQM?label=release)](https://github.com/LXinH3RT/ExQM/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

## 下载即用（免安装）

不想装开发环境的话，直接下对应平台的包：

| 平台 | 下载 |
|---|---|
| Windows 10/11 (x64) | [ExQM-windows-x64.zip](https://github.com/LXinH3RT/ExQM/releases/latest) |
| macOS (Apple Silicon) | [ExQM-macos-arm64.zip](https://github.com/LXinH3RT/ExQM/releases/latest) |
| macOS (Intel) | [ExQM-macos-x64.zip](https://github.com/LXinH3RT/ExQM/releases/latest) |

解压到任意位置（路径可以有中文和空格），然后：

- **Windows**：双击 `启动.bat`
- **macOS**：双击 `ExQM.app`。首次若提示「无法验证开发者」，右键 → 打开 一次即可

浏览器会自动打开界面，**不会留下终端窗口**。不需要安装 Python、Node.js 或任何浏览器内核。

**题库存在包内的 `data/` 目录**，整个文件夹可以整体搬走，题库跟着走。
升级程序不会动 `data/`。

### 在线更新

界面 → 设置 → 版本与更新 → 检查更新。

程序会对比 GitHub 上的最新发布，**只下载变化的文件**（一次通常几百 KB
到 1 MB，而不是重下整包）。下载后逐文件校验 sha256，校验不通过则整次
作废、程序保持原样。替换完成后需要关闭程序再重新双击启动。

更新绝不触碰 `data/` 里的题库与题图。

---

以下是从源码运行的方式，适合想改代码或排查问题的人。


```
一份卷子的旅程：
  ① 原件精加工（切割、视觉识别、公式校对）
  ② 结构化导出为 bridge bundle
  ③ 导入事实题库：内容去重、来源归集、对纲校验
  ④ 人工审核入池；答案可先空着，日后再补
  ⑤ 选教材纲 + 单元范围 + 题型配额 → 组卷 → A4 PDF
```

## 设计要点

| 决策 | 说明 |
|---|---|
| **题目与来源分离** | `questions` 存题目本身；`question_sources` 存「这道题在哪份文档的哪个题号出现过」。一道题可以出现在多张卷子里。 |
| **题号属于出现，不属于题目** | 因此同一道题在 2025 卷是第 1 题、在 2026 卷是第 7 题，两者都保留。 |
| **答案存在来源行上** | 同一道题在不同卷子里的答案可能详略不同；两份都留，展示取期次最新的那份，不丢数据。 |
| **内容去重有边界** | 同学科同年级内按内容哈希合并；跨年级不合并（教学定位不同）。 |
| **自动覆盖看产生方式** | 文字层/公式转换的结果是确定的，可自动更新；OCR 结果不确定，一律转人工复核。 |
| **三层字段保护** | 内容按规则更新；答案「新空不覆盖旧非空」；审核状态与对纲结论永不覆盖。 |
| **重导按位置对齐** | 用文档内排列序对齐旧记录，而不是题号——题号本身可能正是本次要修正的对象。 |

完整设计见 `docs/数据模型与实施决策.md`（该文件是本地文件、不入公开仓库：
它按带真实教材名的语境记录决策过程。公开副本里没有它时，
[packages/schema/README.md](packages/schema/README.md) 与
[组卷指南](docs/组卷指南.md) 覆盖了同样的契约与判据）。

## 代码约定：不写注释

源码里**没有注释**——`#`、`//`、`/* */`、`<!-- -->`、`rem` 一律不出现，启动脚本、
GitHub Actions 工作流、以及内嵌在字符串里的 HTML/CSS/JS 片段也一视同仁。

留下来的只有三类：**docstring**（模块、类、函数的说明，Python 侧的唯一说明载体）、
shebang 与编码声明、以及 `# noqa` / `# type:` / `# pragma:` 这类工具会读的指令
（它们不是注释，删掉会改变工具行为）。

设计意图、踩过的坑、为什么不那么写，都在 `docs/` 里成篇说明，不贴着代码。三条理由：

| 理由 | 说明 |
|---|---|
| 注释会腐坏 | 代码改了、注释没改，读者会把过期说明当真——比没有更糟 |
| 难点本来不在行内 | 真正难的是契约与判据（schema、撞车矩阵、对纲规则、退出判据），它们需要成篇的上下文，一个函数头上写不下 |
| 跨文件约束写不进单文件 | 最容易写错的恰恰是「这边改了那边也要改」，这类约束只有文档放得下 |

改代码时如果某段逻辑「不写注释就看不懂」，该做的是重构成更直白的写法，
或者在 `docs/` 里补一节，而不是加一行注释。

## 三分钟跑起来

Windows 与 macOS 都支持（Linux 按同样的命令手动跑即可）。

1. 安装 Python 3.10+ 与 Node.js 18+
2. 后端依赖：

```bash
python -m venv .venv

# Windows
.venv/Scripts/python -m pip install -r apps/api/requirements.txt

# macOS / Linux
.venv/bin/python -m pip install -r apps/api/requirements.txt
```

3. 前端构建（**先于启动**，后端会直接挂载 `apps/web/dist` 提供页面）：

```bash
cd apps/web
pnpm install
pnpm build
```

仓库里带的是 `pnpm-lock.yaml`，用 pnpm 才能复现同一套依赖版本。
**请用 pnpm 9**：pnpm 10 起默认不提升传递依赖，会让 `pnpm build` 报
`Cannot find package 'esbuild'`（看着像没装上，其实是链接缺失）。

> macOS 注意：系统自带的 `python3` 是 3.9，而代码用了 PEP 604 的
> `int | None` 写法，在 3.9 上导入即报错。先 `brew install python@3.12`
> 再用它建 `.venv`。

4. 双击启动脚本，它会后台起服务并在浏览器里打开 GUI：

| 平台 | 脚本 |
|---|---|
| Windows | `start.bat`（或桌面快捷方式） |
| macOS | `start.command`（源码目录里还没有 `ExQM.app`，它由打包脚本生成；首次先 `chmod +x start.command`） |

两者都只拉起 `launcher.py` 就返回。**重复双击不会启动第二份**：启动器有
单实例锁，并且会先问服务「有没有页面在用」，有就什么都不做、不抢焦点。

也可以手动起服务：

```bash
# Windows
.venv/Scripts/python -m uvicorn app.main:app --app-dir apps/api --port 8100

# macOS / Linux
.venv/bin/python -m uvicorn app.main:app --app-dir apps/api --port 8100
```

然后访问 http://localhost:8100 。

### 启动脚本做了什么

两个平台的脚本都只拉起 `launcher.py` 就返回，**不做轮询**。`launcher.py` 负责：

1. 服务没在跑就后台启动它（Windows 用 `pythonw` 无窗口，macOS 用 `nohup` 脱离终端）；
2. 等 `/api/health` 通过——不等就开浏览器，用户会先看到「连接失败」；
3. 在浏览器里打开 GUI，并**以服务端日志里出现 `/assets/` 请求**为成功判据。

第 3 点的判据不是随便选的：只看首页 `GET /` 会把坏的情况当好的——
进程被降权时出现过「首页 200、JS/CSS 一个都不请求」的残缺状态，窗口标题
是「无标题」、页面空白。看静态资源请求才能区分。

另外每次打开用的 URL 都带一个一次性参数。同一个 URL 交给已经运行的浏览器
时，浏览器只会切换标签页、**不发任何网络请求**，页面还是更新前那份 JS——
这会让「更新了但界面没变」看起来像更新失败。

### 服务什么时候退出

**关掉浏览器里本程序的页面，服务会在几秒内自己退出。** 页面每 5 秒发一次
心跳（`POST /api/session/ping`），关闭时再发一个告别
（`POST /api/session/goodbye`）；服务收到告别后等 5 秒，没有新的心跳就走
正常收摊流程并释放端口。所以用完直接关标签页即可，不需要去任务管理器里找进程。

那 5 秒宽限期不是随便定的：`pagehide` 在**刷新**和**关闭**时都会触发，
页面自己区分不了这两种情况。能区分的是「之后有没有下一次心跳」——
刷新会在 1 秒内重新打卡，关闭不会。所以刷新不会被误杀。

**窗口最小化不算关闭。** 心跳不看你有没有在看屏幕。这一点在 macOS 上
尤其重要：最小化窗口后浏览器会把后台页面的定时器降到约 60 秒一次，
所以另有一条 120 秒的兜底超时，专门应付「发不出告别的意外掉线」
（崩溃、断电、强杀进程）。两条路各管一头：

| 情况 | 服务多久后退出 |
|---|---|
| 关掉页面 / 标签页 | 约 5 秒（告别 + 宽限期） |
| 最小化窗口、切到别的应用 | **不退出**（心跳继续，只是变稀疏） |
| 页面崩溃 / 断电 / 强杀进程 | 约 120 秒（兜底超时） |
| 刷新页面 | 不退出（宽限期内重新打卡，告别被撤销） |

判据是**页面的心跳**而不是「有没有人在请求接口」：`agent/` 里的脚本与
Agent 在页面关掉之后可能还在跑，按请求判断会导致服务永远不退。

四种情况例外（服务常驻）：

- 手动 `uvicorn ...` 或 `python -m app.main` 起的服务——只有经启动脚本
  拉起的服务才装心跳判据；
- 设了 `EXQM_KEEP_ALIVE=1`：强行保留服务，用于长时间跑后台任务或排查
  「服务为什么自己退了」；
- 浏览器里还开着别的本程序标签页；
- 正在做在线更新：更新期间禁止退出（见 `updater._hold_session_exit`），
  否则关个标签页就会把文件替换拦腰截断。

### 桌面快捷方式

**Windows**：右键 `start.bat` → 发送到 → 桌面快捷方式，再把图标换成 `exqm.ico`。

**macOS**：免安装包里双击 `ExQM.app` 即可；可拖到 Dock 当普通 App 用。
**不需要 `chmod`**——`.app` 的权限位在 zip 里就写好了。
若提示无法验证开发者，右键 → 打开 一次即可放行。

源码目录里没有 `ExQM.app`（它由 `scripts/build_release.py` 生成），
开发时直接跑 `start.command`。

启动日志在 `data/service.log`。若浏览器没自动打开，日志里会写明原因
（例如端口被占、浏览器拒绝默认配置），也可以直接访问上面那个地址。

> **服务只监听 `127.0.0.1`，仅本机可访问，且非本机来源一律 403。** 本系统没有
> 账号体系，题库、题图与 LLM 的 API key 都在同一台机器上，因此不对外监听，
> 也不提供任何「放开监听」的开关。
> 访问控制有三层（绑定范围、Host 白名单防 DNS rebinding、写请求 Origin 校验），
> 代码在 `apps/api/app/security.py`。
>
> 多台电脑各自建库时，跨机共享题库走**文件**：在「资料库」页导出 bundle，
> 拷到另一台再导入（同题自动去重、只补来源）。详见
> [本地部署 · 在电脑之间搬运题库](docs/本地部署.md#在电脑之间搬运题库)。

## 目录结构

```
apps/api         FastAPI 后端（三表模型、身份判定、对纲校验、组卷、PDF、在线更新）
apps/web         Vue 3 前端（题库/补答案/组卷/资料库/待审核/导入/设置）
packages/schema  两套拆解产物 schema，Agent 与 API 共用
agent/           本地 Agent 拆解手册与提示词（随包分发）
docs/            设计文档与使用教程（随包分发）
scripts/         桥接与调试脚本；打包脚本与依赖抓取器
  import_bundle.py   校验并导入一个 bundle（随包分发）
  import_catalogs.py 批量导入纲（随包分发）
  docx_to_bundle.py  docx → bundle 机械转换（随包分发）
  doc_to_bundle.py   doc → bundle 机械转换（随包分发）
  word_common.py     两种格式共用的切题层（随包分发）
  word_numbering.py  Word 自动编号 → 题号（随包分发）
  omml2latex.py      OMML → LaTeX（随包分发，被 docx_to_bundle 依赖）
  ole_formula.py     取 OLE 里的 Equation Native 流（随包分发）
  mtef.py            MTEF → LaTeX（随包分发）
  wmf_render.py      WMF/EMF → PNG，仅 Windows 有效（随包分发）
  annotate_bundle.py 按题号补知识点（随包分发）
  revsheaf_prep.py   检测本机 RevSheaf 并做拆解前处理（可选，没装就跳过）
  pdf_split_pages.py PDF → 逐页整页图，拼版试卷会自动切开（随包分发）
  attach_pages.py    把整页图附进已拆好的 bundle（随包分发）
  build_release.py   打免安装包（含 manifest 与代码包分层）
  verify_package.py  解压即用回归测试（真跑启动脚本）
  verify_updater.py  在线更新端到端验证（本地伪造 GitHub）
  fetch_deps.py      按目标平台抓 wheel（不经过 pip）
  requirements-pack.txt  打包用的钉死版本清单
  pack/<平台>/       包内启动脚本模板
seed/            空目录，只放一份说明。**不再随仓库分发任何教材纲或题目**
data/            私有数据（gitignored）：数据库、题图库、收件箱
.github/workflows/release.yml   打 tag 自动构建三平台产物并发版
```

`docs/数据模型与实施决策.md` 是本地文件（gitignored）：它记录了带真实教材名的
决策过程，不入公开仓库；公开副本里没有它时，其余文档仍足以接手。

### 文档索引

| 想做什么 | 看哪份 |
|---|---|
| 装起来、跑起来、日常怎么用 | [docs/本地部署.md](docs/本地部署.md) |
| 填组卷参数、导出 PDF | [docs/组卷指南.md](docs/组卷指南.md) |
| 把课本教辅交给本地 Agent 拆解（免费） | [docs/Agent拆解指南.md](docs/Agent拆解指南.md) |
| 有 Word 电子稿时怎么无损转公式 | [docs/Word拆解指南.md](docs/Word拆解指南.md) |
| 用内置视觉模型在网页里拆 PDF | [docs/API拆解指南.md](docs/API拆解指南.md) |
| 拆解产物的字段与枚举 | [packages/schema/README.md](packages/schema/README.md) |
| 面向 Agent 的拆解手册 | [agent/AGENTS.md](agent/AGENTS.md) |
| 改代码前的约定 | [AGENTS.md](AGENTS.md) |

## 打包与发版

### 本地打包

```bash
# 先构建前端（后端直接挂载 apps/web/dist）
cd apps/web && pnpm install && pnpm build && cd ../..

# 打本平台的包
python scripts/build_release.py --target win-amd64      # Windows
python scripts/build_release.py --target macos-arm64    # macOS (Apple Silicon)
python scripts/build_release.py --target macos-x64      # macOS (Intel)
```

产物在 `dist/`：

| 文件 | 用途 |
|---|---|
| `ExQM-<版本>-<平台>.zip` | 完整包，约 34 MB，给用户下载 |
| `ExQM-<版本>-<平台>-code.zip` | 只含代码层，约 1.2 MB，在线更新用 |
| `ExQM-<版本>-<平台>.manifest.json` | 逐文件 sha256 与分层信息 |

三个平台的包**必须在对应平台上构建**：包内自带解释器，是目标平台的
二进制。但依赖 wheel 可以跨平台抓——`fetch_deps.py` 按目标平台标签挑
wheel，所以在 Windows 上也能给 macOS 抓全套依赖（然后在 Mac 上构建）。
自检也必须在目标平台执行，跨平台时会跳过并明确报告。

### 发版

```bash
# 1. 改 apps/api/app/version.py 的 __version__
# 2. 在 CHANGELOG.md 顶部补一节 ## <版本号>，写清用户能感知的变化
# 3. 提交后打 tag 并推送（把示例里的版本号换成刚改的那个）
git tag v1.1.7
git push origin main
git push origin v1.1.7
```

`CHANGELOG.md` 里对应版本的那一节会**原样成为 Release 页面的正文**
（下载表格由工作流追加在后面）。所以它必须写给用户看：说清「哪里坏了、
现在怎么样」，不要写内部重构。CI 会检查该版本一节是否存在且非空，
缺失时直接失败——否则发出来的 Release 只有下载链接，用户不知道更新了什么。

GitHub Actions 会在三个 runner 上分别构建、真跑一次冒烟测试（起服务、
取首页与静态资源、验版本接口、确认空库、检查原生依赖），然后汇总发到
一个 Release。

打包完成后还有一道**解压即用回归测试**（`scripts/verify_package.py`）：
解压产物、把可执行位抹掉模拟最坏解压器、再真跑 `start.command` /
`start.bat`。加这道检查是因为 v1.0.1 的 macOS 包在真机上双击失败，
而当时的冒烟测试自己起 uvicorn、绕过了启动脚本，所以那个问题没能被拦住。

它同时校验包里**该有什么、不该有什么**：必须有 `agent/AGENTS.md`、
`docs/`、`scripts/import_bundle.py`（否则界面上的指引是空头支票），
不得有开发工具、根 `AGENTS.md`、以及 `seed/` 下的教材纲。

发版前还有一道**内容守卫** job（`guard`），在三个平台并行构建之前先跑：
仓库里不得再出现教材纲或试题内容，`fixtures/synth.py` 里不得出现真实
出版社名，`agent/AGENTS.md` 的「免安装包」一节里不得出现 `.venv`。

### 版本号

唯一来源是 `apps/api/app/version.py` 的 `__version__`。打包脚本、后端、
前端「设置」页都从它读，**不要在其他地方再写一遍**。

## 开发

```bash
# 后端测试（独立临时库，不碰开发数据）
.venv/Scripts/python -m pytest apps/api/tests -q      # Windows
.venv/bin/python -m pytest apps/api/tests -q          # macOS / Linux

# 前端开发（热更新，代理 /api 到 8100）
cd apps/web && pnpm dev

# docx OMML → LaTeX 转换器的自检（57 项，纯 Node，不需要浏览器）
node scripts/omml2latex_selftest.mjs
```

`apps/api/tests` 里有若干条**文本契约**测试：它们读源码文件、断言某个写法存在
或不存在（例如「`launcher.py` 不许出现 `pkill`」「`heartbeat.js` 的 `ping()`
不许判断 `visibilityState`」）。这类测试守着「别又把某个坑加回来」，因为那些
失效模式不会报错、只会静默不生效。改这几处代码时会看到它们拦人，先读完测试的
docstring 再改。

改代码前请先读 [AGENTS.md](AGENTS.md) 的「代码注释约定」：**源码里不写注释**，
说明一律进 `docs/`。提交前确认 `git diff` 里没有恢复出注释块。

## 版权与数据边界（重要）

- 本仓库**不附带任何教材纲、教辅内容或试题**。`seed/` 是空的（只留一份说明），
  运行时不依赖它有任何文件。
- 为什么会这样：早先版本随仓库与发布包分发过若干册教材的目录级拆解与样例题。
  那些内容来自受版权保护的课本，随代码分发等于把教学内容连同分发渠道一起
  带了出去。现已全部移除，历史提交也一并清理。
- 纲（单元目录 + 知识点）需要**你自己用合法持有的课本**建，见下面的「教材纲」。
- 导入的教辅题目、拆解产物、题图全部存在本地 `data/`（gitignored），不会上传。
- 请仅对合法拥有的资料做个人使用用途的处理。

### 许可证

本项目自有代码采用 [MIT 许可证](LICENSE)，可自由使用、修改、再分发。

发布包里还带着第三方组件，它们各自适用自己的许可证。**这些组件全部是宽松
协议（MIT / BSD / Apache-2.0 / MPL-2.0 / PSF-2.0），不含任何强著佐权组件**，
因此产物可以无条件商用与再分发。

PDF 处理从 1.2.0 起改用 [pylopdf](https://pypi.org/project/pylopdf/)（MIT），
取代了此前的 PyMuPDF（AGPL-3.0）。完整清单见
[THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md)。

## Roadmap

- [x] 三表数据模型（题目 / 来源 / 批次）
- [x] 身份判定与撞车矩阵（含三层字段保护）
- [x] KaTeX 公式渲染（前端 + 打印视图 + PDF）
- [x] 答案回填（解析、三级匹配、暂存区）
- [x] 导入批次历史
- [x] docx 拆解链路（OMML → LaTeX、题图抽取、知识点标注）
- [x] bundle 导出（题图内嵌，可拷到另一台电脑导入）
- [x] 包内自带 Agent 拆解手册与用户脚本（1.1.0）
- [x] 移除仓库内教材纲与试题内容，改由用户自建（1.1.0）
- [x] docx 拆解链路补测试守卫（护栏覆盖到每个踩过的坑）
- [x] Word 表格内容还原为结构化表格（含格内公式与图片）
- [x] 按大题标题判定多选/单选，不再只数选项个数
- [x] 审核时对照原卷：PDF 逐页出图、按题号定位（1.1.6）
- [x] 资料库搜索与筛选（年级/学期/考学年份/版别年份）、删除与替换书册
- [x] 若本机装了 RevSheaf，拆解前自动做 doc→docx、OLE→OMML、docx→PDF（1.1.7）
- [x] PDF 引擎换成 pylopdf（MIT），发布包不再含 AGPL 组件（1.1.8）
- [ ] 讲义/教辅全量支持
- [ ] 照片导入

## 已支持的处理链路

| 输入 | 路线 | 公式质量 | 说明 |
|---|---|---|---|
| Word（docx） | 直读 OMML → LaTeX | 结构精确 | 首选，见 [Word 拆解指南](docs/Word拆解指南.md) |
| Word（doc，97-2003） | FIB/Piece Table + MTEF → LaTeX | 结构精确 | 与 docx 共用切题层；题号靠 `ilfo` 分组复原 |
| PDF（有文字层） | 文字层抽取 | 公式需另行处理 | 适合目录级建纲 |
| PDF（扫描件） | 整页渲染 + 视觉识别 | 不确定，重导转人工 | 兜底 |

**装了 RevSheaf 时**（可选，不影响没装的机器）：Word 文档会先转成 `.docx`、
MathType 旧式公式换成 Word 原生公式、并转出 PDF，然后才拆解。
这样一来 `.docx` 来源也能生成「对照原卷」用的整页图。
个别公式转换失败时会就地标成「〔公式待补〕」，待审核页有专门一栏集中列出，
照着原卷补那一处即可。详见 [Word 拆解指南](docs/Word拆解指南.md) 里的
「用 RevSheaf 做前处理」一节。

## 教材纲

**仓库不带任何现成的纲。** 纲是「一本课本的单元目录 + 每单元知识点清单」，
它是判定题目是否超纲的标尺，也是组卷时选范围的前提。它必须来自你自己
合法持有的课本。

首次启动后库里没有纲，组卷页会给出建纲入口。建纲有两条路：

**用本地 Agent 拆解（推荐，免费）**：把课本 PDF 交给 ZCode / Claude Code
这类本地编码 Agent，按包内 `agent/AGENTS.md` 的手册做目录级拆解，产物投到
`data/inbox/`。详细步骤见 [Agent拆解指南](docs/Agent拆解指南.md)。

**网页上传**：「导入」页选「方式二」，上传 PDF 由内置视觉模型拆解（需要
先在「设置」里填一个 LLM API key）。

**手动最小纲**：只有一两册、单元不多时，照
`packages/schema/catalog-bundle.schema.json` 手写一份
`{"book": {...}, "units": [...]}` 也能导入——不要求页码与课时。

导入后这本书会出现在「资料库」并标记为课本·纲。**纲的质量决定后面所有
卷子的超纲判定**，导入后建议点开目录检查一遍知识点。

> 早先版本随仓库与发布包带过人教版初中数学六册与小学一年级两册的纲。
> 那是受版权保护的课本内容，现已全部移除，历史提交也清理过。
