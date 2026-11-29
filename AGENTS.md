# tiku-studio / ExQM

面向中小学的题库与组卷系统（FastAPI + Vue 3 + SQLite），单人本地部署，公式原生渲染。
**服务只监听 127.0.0.1，且非本机来源一律 403；不要加任何「放开监听」的开关**——
理由见 `apps/api/app/security.py`。跨机共享题库走导出/导入 bundle 文件，不走网络。

## 给本地编码 Agent

**本项目的完整说明、协作约定、当前进度、实测结论、环境坑与交接内容，
都在同目录的 `AgentsReadMe.md`，请先读它。**

该文件是本地文件（gitignored，不随仓库分发）。若你拿到的是公开仓库副本而没有这个文件，
请向用户索取，或直接阅读 `README.md`、`docs/` 与 `packages/schema/` 进入状态。

## 公开副本也适用的最小约定

- 被要求执行「拆解课本 / 教辅 / 试卷」任务：先读 [agent/AGENTS.md](agent/AGENTS.md)，
  产物投递到 `data/inbox/`，用 `python scripts/import_bundle.py <file>` 校验入库。
- 改后端后跑：`.venv/Scripts/python -m pytest apps/api/tests -q`
- 改前端后跑：`cd apps/web && npm run build`
- 要产出免安装发行版：`.venv/Scripts/python scripts/build_portable.py`
  （产物在 `dist-portable/`，已 gitignore。加 `--with-browser` 才带浏览器内核）。
- 两套拆解产物 schema 在 `packages/schema/`，Agent 模式与内置 LLM 模式共用。
- **版权红线**：任何 PDF / 扫描图 / 题图**永不入 git**。私人数据只进 gitignored 的 `data/`。
  只处理合法拥有的资料，仅作个人使用。
