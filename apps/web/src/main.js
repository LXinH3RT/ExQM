import { createApp } from 'vue'
import App from './App.vue'
import router from './router.js'
import { checkBuild } from './build-guard.js'
import { startHeartbeat } from './heartbeat.js'
import 'katex/dist/katex.min.css'
import './style.css'

createApp(App).use(router).mount('#app')

checkBuild()

startHeartbeat()
