<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { api } from '../api.js'

const form = reactive({ llm_provider: 'glm', llm_base_url: '', llm_api_key: '', llm_model: '', max_pages: 30 })
const err = ref('')
const ok = ref('')

async function load() {
  try { Object.assign(form, await api.get('/api/settings')) } catch (e) { err.value = e.message }
}
async function save() {
  err.value = ''; ok.value = ''
  try {
    Object.assign(form, await api.put('/api/settings', { ...form }))
    ok.value = '已保存'
  } catch (e) { err.value = e.message }
}

// ---------------------------------------------------------------- 版本与更新
const ver = ref(null)
const upd = ref(null)          // /api/update/check 的结果
const plan = ref(null)         // /api/update/plan 的结果（点了「更新」才取）
const prog = ref(null)         // /api/update/progress
const updErr = ref('')
const busy = ref('')           // '' | 'check' | 'plan' | 'apply'
const showNotes = ref(false)
let timer = null

const hasUpdate = computed(() => !!upd.value?.has_update)
const running = computed(() => !!prog.value?.running)
const doneStage = computed(() => prog.value?.stage === 'done')
const failedStage = computed(() => prog.value?.stage === 'failed')

function fmtSize(n) {
  if (!n && n !== 0) return '未知'
  if (n < 1024) return `${n} B`
  let v = n / 1024
  for (const u of ['KB', 'MB', 'GB']) {
    if (v < 1024 || u === 'GB') return `${v.toFixed(1)} ${u}`
    v /= 1024
  }
  return '未知'
}

async function loadVersion() {
  try { ver.value = await api.get('/api/version') } catch (e) { updErr.value = e.message }
}

async function checkUpdate() {
  busy.value = 'check'; updErr.value = ''; upd.value = null
  try {
    upd.value = await api.get('/api/update/check')
    if (upd.value.error && !upd.value.has_update) updErr.value = upd.value.error
  } catch (e) { updErr.value = e.message } finally { busy.value = '' }
}

async function startUpdate() {
  busy.value = 'apply'; updErr.value = ''
  try {
    // 先预览：让用户看到这次要下多少，而不是点完才发现是 90 MB
    plan.value = await api.get('/api/update/plan')
    if (!plan.value.files?.length && !plan.value.runtime_changed) {
      updErr.value = '已是最新版本，无需更新。'
      busy.value = ''
      return
    }
    await api.post('/api/update/apply', {})
    poll()
  } catch (e) {
    updErr.value = e.message
    busy.value = ''
  }
}

function poll() {
  stopPoll()
  timer = setInterval(async () => {
    try {
      prog.value = await api.get('/api/update/progress')
      if (!prog.value.running) {
        stopPoll(); busy.value = ''
        if (prog.value.stage === 'failed') updErr.value = prog.value.error || '更新失败'
      }
    } catch { stopPoll(); busy.value = '' }
  }, 800)
}
function stopPoll() { if (timer) { clearInterval(timer); timer = null } }

onMounted(async () => {
  await load(); await loadVersion(); await checkUpdate()
  // 上次更新完但还没重启：进度接口会保留 done 状态，这里补读一次
  try { prog.value = await api.get('/api/update/progress') } catch { /* 忽略 */ }
})
onUnmounted(stopPoll)
</script>

<template>
  <h2>设置</h2>
  <div class="card" style="max-width:560px">
    <h3>内置 LLM 拆解引擎（可选）</h3>
    <p class="muted">不配置也能正常使用：组卷、Agent 拆解、打印导出都不依赖它。配置后可在「AI 拆解」页直接上传 PDF 自动拆题。</p>
    <label class="f"><span>供应商</span>
      <select v-model="form.llm_provider">
        <option value="glm">智谱 GLM（视觉：glm-4v-plus）</option>
        <option value="deepseek">DeepSeek</option>
        <option value="openai">OpenAI</option>
        <option value="custom">自定义（OpenAI 兼容）</option>
      </select>
    </label>
    <label class="f"><span>Base URL（custom 时必填）</span><input v-model="form.llm_base_url" placeholder="https://..." /></label>
    <label class="f"><span>API Key</span><input type="password" v-model="form.llm_api_key" placeholder="已保存时显示掩码" /></label>
    <label class="f"><span>模型（留空用供应商默认）</span><input v-model="form.llm_model" /></label>
    <label class="f"><span>每次最多拆解页数</span><input type="number" v-model.number="form.max_pages" /></label>
    <div v-if="err" class="errbox">{{ err }}</div>
    <div class="btnrow">
      <button class="primary" @click="save">保存</button>
      <span v-if="ok" style="color:var(--ok)">{{ ok }}</span>
    </div>
  </div>

  <div class="card" style="max-width:560px">
    <h3>版本与更新</h3>
    <p class="muted" style="margin:4px 0">
      当前版本
      <strong>{{ ver ? ver.version : '…' }}</strong>
      <span v-if="ver"> · {{ ver.platform }}</span>
      <span v-if="ver && ver.build.python"> · Python {{ ver.build.python }}</span>
    </p>

    <div v-if="ver && !ver.packaged" class="muted" style="margin:8px 0">
      当前是源码运行，请用 <code>git pull</code> 更新。
    </div>

    <template v-if="ver && ver.packaged">
      <div class="btnrow" style="margin-top:8px">
        <button :disabled="busy !== '' || running" @click="checkUpdate">
          {{ busy === 'check' ? '检查中…' : '检查更新' }}
        </button>
        <button v-if="hasUpdate" class="primary" :disabled="busy !== '' || running" @click="startUpdate">
          {{ running ? '更新中…' : `更新到 ${upd.latest}` }}
        </button>
        <a v-if="upd && upd.page" :href="upd.page" target="_blank" rel="noopener noreferrer"
           style="align-self:center;font-size:13px">发布页</a>
      </div>

      <p v-if="upd && !hasUpdate && !updErr && !running && !doneStage" class="muted" style="margin:8px 0">
        已是最新版本。
      </p>

      <p v-if="running || doneStage" class="muted" style="margin:8px 0">
        <template v-if="prog && prog.total">
          {{ prog.done }} / {{ prog.total }}
        </template>
        {{ prog ? prog.message : '' }}
      </p>
      <progress v-if="running && prog && prog.total" :value="prog.done" :max="prog.total"
                style="width:100%;height:8px"></progress>

      <p v-if="doneStage" style="margin:8px 0;color:var(--ok)">
        文件已替换完成。<strong>请关闭本程序和浏览器页面，然后重新双击启动</strong>，
        新版本才会生效。
      </p>
      <p v-if="doneStage" class="muted" style="margin:4px 0;font-size:13px">
        关掉浏览器里本程序的页面后，后台服务会在几秒内自行退出，
        不必去任务管理器里找进程。最小化窗口不算关闭。
      </p>

      <div v-if="updErr" class="errbox">{{ updErr }}</div>

      <div v-if="plan && plan.files && plan.files.length" style="margin-top:8px">
        <p class="muted" style="margin:4px 0">
          本次将更新 {{ plan.files.length }} 个文件，共 {{ fmtSize(plan.download_bytes) }}。
          <span v-if="plan.runtime_changed">运行环境有变化，需要下载完整安装包。</span>
        </p>
        <details>
          <summary style="cursor:pointer;font-size:13px">查看文件清单</summary>
          <ul style="font-size:12px;max-height:180px;overflow:auto;margin:6px 0">
            <li v-for="f in plan.files" :key="f.path">
              <code>{{ f.path }}</code>
              <span class="muted">（{{ f.state === 'add' ? '新增' : '更新' }}，{{ fmtSize(f.size) }}）</span>
            </li>
          </ul>
        </details>
      </div>

      <div v-if="upd && upd.notes" style="margin-top:8px">
        <button style="font-size:13px" @click="showNotes = !showNotes">
          {{ showNotes ? '收起更新内容' : '查看更新内容' }}
        </button>
        <pre v-if="showNotes" class="muted"
             style="white-space:pre-wrap;font-size:12px;max-height:220px;overflow:auto;margin:6px 0">{{ upd.notes }}</pre>
      </div>

      <p class="muted" style="margin-top:10px;font-size:12px">
        更新只替换程序文件，<strong>不会动 data/ 里的题库与题图</strong>。
        更新前会逐文件校验 sha256，校验不通过则整次作废，程序保持原样。
      </p>
    </template>
  </div>

  <div class="card" style="max-width:560px">
    <h3>数据位置</h3>
    <p class="muted" style="margin:4px 0">
      数据库与资料：<code>data/</code>（不入 git）· Agent 投递箱：<code>data/inbox/</code> ·
      题图与原件库：<code>data/library/</code>
    </p>
  </div>
</template>
