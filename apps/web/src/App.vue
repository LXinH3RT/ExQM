<script setup>
import { ref } from 'vue'
import { staleBuild } from './build-guard.js'

const open = ref(false)

/**
 * 页面加载的是哪一份前端产物。
 *
 * 正常情况下不会有这条提示：`build-guard.js` 发现前端与服务端指纹不一致
 * 时会自动重载一次。走到这里说明自动重载之后**仍然**不一致（浏览器缓存
 * 异常，或 dist 里有不止一份产物），只能让用户手动硬刷新。
 * 不写这条提示的话，用户面对的是一个看起来完全正常、但行为全是旧的界面。
 */
function forceReload() {
  location.reload(true)
}
const navs = [
  { path: '/', label: '首页' },
  { path: '/questions', label: '题库' },
  { path: '/compose', label: '组卷' },
  { path: '/papers', label: '组卷历史' },
  { path: '/books', label: '资料库' },
  { path: '/review', label: '待审核' },
  { path: '/ingest', label: '导入' },
  { path: '/settings', label: '设置' },
]
</script>

<template>
  <div class="layout">
    <aside class="sidebar" :class="{ open }" @click="open = false">
      <div class="logo">ExQM<small>题库 · 对纲 · 组卷</small></div>
      <nav class="nav">
        <router-link v-for="n in navs" :key="n.path" :to="n.path">{{ n.label }}</router-link>
      </nav>
    </aside>
    <div class="topbar">
      <button @click="open = !open">☰</button>
      <b>ExQM</b>
    </div>
    <main class="main" @click="open = false">
      <div v-if="staleBuild" class="errbox" style="margin-bottom:12px">
        当前页面不是最新版本（程序文件已更新，浏览器仍在用缓存的旧页面）。
        <b>请按 Ctrl+Shift+R（macOS 上 Cmd+Shift+R）强制刷新</b>，
        或
        <button style="margin-left:6px" @click="forceReload">重新加载</button>
      </div>
      <router-view />
    </main>
  </div>
</template>
