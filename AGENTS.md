# tiku-studio / ExQM

面向中小学的题库与组卷系统（FastAPI + Vue 3 + SQLite），单人本地部署，公式原生渲染。
**服务只监听 127.0.0.1，且非本机来源一律 403；不要加任何「放开监听」的开关**——
理由见 `apps/api/app/security.py` 的模块说明。跨机共享题库走导出/导入 bundle 文件，
不走网络。

## 给本地编码 Agent

**本项目的完整说明、协作约定、当前进度、实测结论、环境坑与交接内容，
都在同目录的 `AgentsReadMe.md`，请先读它。**

该文件是本地文件（gitignored，不随仓库分发）。若你拿到的是公开仓库副本而没有这个文件，
请向用户索取，或直接阅读 `README.md`、`docs/` 与 `packages/schema/` 进入状态。

## 代码注释约定

**源码里不写注释。** `#`、`//`、`/* */`、`<!-- -->`、`rem` 一律不出现，
包括启动脚本、工作流与内嵌在字符串里的 HTML/CSS/JS 片段。

保留的只有三类：docstring（模块、类、函数的说明，Python 侧的唯一说明载体）、
shebang 与编码声明、以及 `# noqa` / `# type:` / `# pragma:` 这类会被工具读取的
指令——它们不是注释，删掉会改变工具行为。

设计意图、踩过的坑、为什么不那么写，全部写在 `docs/` 与 `AgentsReadMe.md` 里，
而不是贴着代码。理由：

- 注释与代码会脱节，脱节之后比没有更糟——读者会把过期的说明当真；
- 这套系统真正难的部分是**契约与判据**（schema、撞车矩阵、对纲规则、退出判据），
  它们本来就该在文档里成篇，而不是散落在几十个函数上方；
- 单文件内的注释解释不了跨文件的约束，而那些约束恰恰是最容易写错的。

改代码时若发现某段逻辑「不写注释就看不懂」，说明该重构的是一段逻辑，
或者该补的是文档里的一节。

## 公开副本也适用的最小约定

- 被要求执行「拆解课本 / 教辅 / 试卷」任务：先读 [agent/AGENTS.md](agent/AGENTS.md)，
  产物投递到 `data/inbox/`，用 `python scripts/import_bundle.py <file>` 校验入库。
- 改后端后跑：`.venv/Scripts/python -m pytest apps/api/tests -q`
- 改前端后跑：`cd apps/web && pnpm build`（**必须用 pnpm 9**，见 README）
- 日常启动：双击 `start.bat`（后台起服务并打开浏览器 GUI，日志在 `data/service.log`）。
- 两套拆解产物 schema 在 `packages/schema/`，Agent 模式与内置 LLM 模式共用。
- **版权红线**：任何 PDF / 扫描图 / 题图**永不入 git**。私人数据只进 gitignored 的 `data/`。
  只处理合法拥有的资料，仅作个人使用。
