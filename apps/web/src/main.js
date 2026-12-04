import { createApp } from 'vue'
import App from './App.vue'
import router from './router.js'
import { checkBuild } from './build-guard.js'
import { startHeartbeat } from './heartbeat.js'
import 'katex/dist/katex.min.css'
import './style.css'

createApp(App).use(router).mount('#app')

// 挂载之后再比对：页面已经能看了，万一要重新加载也不会是白屏。
// 具体理由见 build-guard.js——它解决的是「更新后界面还是旧的」。
checkBuild()

// 告诉服务端「页面开着」。服务端据此决定自己什么时候退出，
// 这样关掉浏览器 GUI 就等于关掉后台服务。
startHeartbeat()
