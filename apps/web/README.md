# exqm-web

ExQM 的 Vue 3 前端。构建产物 `dist/` 由后端（`apps/api`）直接挂载，**不入 git**：
它由打包脚本或 `pnpm build` 生成，体积大且每次构建都变。

## 构建

```bash
pnpm install
pnpm build
```

**必须用 pnpm 9。** pnpm 10 起默认不把传递依赖提升到 `node_modules` 顶层，
而 vite 内部用裸 ESM `import('esbuild')`，顶层找不到就抛
`Cannot find package 'esbuild'`——看着像依赖没装上，其实是链接缺失。
pnpm 11 还会把 `@rollup/rollup-*` 留成未链接状态。

不要用 `npm install`：仓库里带的是 `pnpm-lock.yaml`，用 pnpm 才能复现同一套
依赖版本。混用两种包管理器会在 `node_modules` 里留下两套不同的树。

## 开发

```bash
pnpm dev
```

dev server 起在 5173，把 `/api` 代理到 `127.0.0.1:8100`。后端要另外起着
（`python -m app.main`），否则接口全部 502。

dev 模式下有一条行为差异：`build-guard.js` 会跳过构建指纹比对
（`import.meta.env.DEV`），否则源码直跑时指纹永远对不上，页面会被刷成死循环。

## 目录

```
src/main.js            入口：挂载路由、启动心跳与构建比对
src/App.vue            外壳（导航 + 视图容器）
src/router.js          hash 路由（服务端不需要 SPA 回落）
src/api.js             统一请求封装 + rangeText 等展示辅助
src/heartbeat.js       会话心跳：页面开着就打卡，卸载时发告别
src/build-guard.js     构建指纹比对：页面过期时自动重载一次
src/math.js            公式渲染与题图占位替换（前端唯一实现）
src/lib/ommlToLatex.ts OMML → LaTeX 的 TypeScript 移植（与 scripts/omml2latex.py 对齐）
src/components/        题目卡片（QuestionCard）与原卷查看器（PageViewer）
src/views/             题库 / 补答案 / 组卷 / 资料库 / 待审核 / 导入 / 设置
src/style.css          全局样式（Vue 组件内另有 scoped 样式）
```

## 代码约定

**不写注释。** 说明写进本文件、`docs/` 与根 `README.md`。理由见根
[AGENTS.md](../../AGENTS.md) 的「代码注释约定」。
