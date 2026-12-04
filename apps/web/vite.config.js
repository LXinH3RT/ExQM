import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

/**
 * 构建指纹。
 *
 * 每次构建都换一个值，同时写进 JS 常量 `__EXQM_BUILD__` 与 `dist/build.json`。
 * 前端启动时拿自己的常量去比服务端读到的 `build.json`：两者不一致，说明
 * **正在跑的这份 JS 不是磁盘上那份**。
 *
 * 为什么必须有这个比对：更新替换的只是磁盘文件，浏览器里那个页面还是旧的。
 * 而把同一个 URL 交给已在运行的浏览器实例时，浏览器只会切标签页、不一定
 * 重新加载；`StaticFiles` 默认也不发 `Cache-Control`，HTML 与 JS 都可能
 * 命中缓存。结果是用户盯着 1.1.0 的界面，骂 1.1.1 没修好——这个现象真实
 * 发生过，日志里能看到的证据是：更新重启之后，服务端一条 `GET /` 都没收到。
 *
 * 指纹只解决「同一份构建内部的一致性」，不做别的用途，所以用时间戳就够，
 * 不需要内容哈希。
 */
const BUILD_ID = process.env.EXQM_BUILD_ID || Date.now().toString(36)

function buildStamp() {
  return {
    name: 'exqm-build-stamp',
    apply: 'build',
    generateBundle() {
      this.emitFile({
        type: 'asset',
        fileName: 'build.json',
        source: JSON.stringify({ build: BUILD_ID }),
      })
    },
  }
}

export default defineConfig({
  plugins: [vue(), buildStamp()],
  define: {
    // 必须用 JSON.stringify：直接写进去会变成变量名而不是字符串字面量。
    // 前端代码里对这个常量做了 typeof 保护，源码直跑（未经 vite）时不会崩。
    __EXQM_BUILD__: JSON.stringify(BUILD_ID),
  },
  server: {
    port: 5173,
    proxy: { '/api': 'http://127.0.0.1:8100' },
  },
  build: { outDir: 'dist' },
})
