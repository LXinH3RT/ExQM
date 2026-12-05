import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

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
    __EXQM_BUILD__: JSON.stringify(BUILD_ID),
  },
  server: {
    port: 5173,
    proxy: { '/api': 'http://127.0.0.1:8100' },
  },
  build: { outDir: 'dist' },
})
