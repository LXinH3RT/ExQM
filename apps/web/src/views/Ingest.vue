<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useAsync } from '../composables/useAsync.js'
import { api, ROLE_LABEL } from '../api.js'

const settings = ref(null)
const bundle = ref(null)
const busy = ref(false)
const probing = ref(false)
const probe = ref(null)
const probeErr = ref('')
const { err, fail } = useAsync()

const form = reactive({
  file: null, subject: '数学', grade: 8, semester: '上册', publisher: '',
  edition_year: new Date().getFullYear(), role: 'paper', title: '',
})

function stageOf(g) {
  if (6 < g && g <= 9) return '初中'
  return '高中'
}

const gradeLabel = computed(() => `${form.grade} 年级 · ${stageOf(form.grade)}`)

async function loadSettings() {
  try { settings.value = await api.get('/api/settings') } catch (e) { fail(e) }
}

async function onFile(ev) {
  const file = ev.target.files?.[0]
  form.file = file || null
  probe.value = null; probeErr.value = ''; bundle.value = null
  if (!file) return
  if (!form.title) form.title = file.name.replace(/\.pdf$/i, '')
  await runProbe()
}

async function runProbe() {
  if (!form.file) return
  probing.value = true; probeErr.value = ''
  try {
    const fd = new FormData()
    fd.append('file', form.file)
    const r = await api.postForm('/api/ingest/probe', fd)
    probe.value = r
    applyProbe(r)
  } catch (e) {
    probeErr.value = e.message
  }
  probing.value = false
}

function applyProbe(r) {
  if (!r) return
  if (r.title) form.title = r.title
  if (r.subject) form.subject = r.subject
  if (r.grade) form.grade = r.grade
  if (r.semester) form.semester = r.semester
  if (r.publisher) form.publisher = r.publisher
  if (r.edition_year) form.edition_year = r.edition_year
  if (r.role) form.role = r.role
}

const evidence = computed(() => probe.value?.evidence || {})

async function parse() {
  err.value = ''; bundle.value = null
  if (!form.file) { err.value = '请先选择 PDF 文件'; return }
  busy.value = true
  try {
    const fd = new FormData()
    fd.append('file', form.file)
    for (const k of ['subject', 'semester', 'publisher', 'role']) fd.append(k, form[k])
    fd.append('grade', String(form.grade))
    fd.append('edition_year', String(form.edition_year))
    if (form.title) fd.append('title', form.title)
    bundle.value = await api.postForm('/api/ingest/parse', fd)
  } catch (e) { fail(e) }
  busy.value = false
}

async function commit() {
  err.value = ''
  try {
    const r = await api.post('/api/ingest/import', bundle.value)
    alert(`导入成功：新增 ${r.questions_new} 题，更新 ${r.questions_updated} 题（进入待审核队列）`)
    bundle.value = null
  } catch (e) { fail(e) }
}

onMounted(loadSettings)
</script>

<template>
  <h2>导入</h2>
  <div class="card">
    <h3>方式一：本地 Agent 拆解</h3>
    <p style="margin:6px 0">
      1.在本地创建一个课本/教辅拆解skill或者agent（这一步可以直接告诉AI让它参考agent/AGENTS.md中的内容进行创建）。
      2.在agent软件（workbuddy、deepseek harness等）中新建会话并启用上一步中创建好的agent预设，如果使用的是skill那么直接执行下一步。
      3.把教材/教辅文件导入会话中，告诉它“拆解一下课本教材进行建纲”。
      4.把第3步中agent拆解产生的.JSON文件导入进资料库中，这里有两种方式，可以<b>任选其一</b>：
    </p>
    <ol style="margin:8px 0 10px 20px;line-height:1.9">
      <li>
        <b>GUI上传</b>：打开 <a href="#/books">资料库</a> 页，点击“选择文件”即可。
      </li>
      <li>
        <b>手动上传</b>：把 JSON 拷到程序目录的 <code>data/inbox/</code>，
        再回「资料库」页，点击「校验并导入」。
      </li>
    </ol>
  </div>

  <div class="card">
    <h3>方式二：内置视觉模型拆解（实验性）</h3>
    <div v-if="settings && !settings.llm_api_key" class="warnbox">
      尚未配置 LLM API key。请先到 <a href="#/settings">设置</a> 填写（智谱 GLM / DeepSeek / OpenAI 兼容接口均可）。
    </div>

    <label class="f"><span>PDF 文件（选好后自动读取元信息）</span>
      <input type="file" accept="application/pdf" @change="onFile" />
    </label>
    <div v-if="probing" class="muted">正在读取文档信息…</div>
    <div v-if="probeErr" class="warnbox">
      自动读取失败：{{ probeErr }}<br />
      下面的元信息请手动填写，不影响拆解。
    </div>

    <div v-if="probe" class="card" style="background:#f7fafc;margin:10px 0">
      <div class="q-meta">
        <span class="chip brand">自动识别</span>
        <span class="chip">共 {{ probe.pages }} 页</span>
        <span class="chip" :class="probe.has_text_layer ? 'ok' : 'bad'">
          {{ probe.has_text_layer ? '有文字层' : '扫描件（无文字层）' }}
        </span>
        <span v-if="probe.toc_entries" class="chip">内嵌大纲 {{ probe.toc_entries }} 条</span>
      </div>
      <table class="table" style="margin-top:6px">
        <tr><th>项</th><th>读到</th><th>依据</th></tr>
        <tr v-for="(label, key) in { title: '标题', subject: '科目', grade: '年级', semester: '学期', publisher: '版本', edition_year: '版别年份', role: '资料类型' }"
            :key="key">
          <td>{{ label }}</td>
          <td>
            <template v-if="key === 'role'">{{ ROLE_LABEL[probe[key]] || probe[key] || '—' }}</template>
            <template v-else>{{ probe[key] ?? '—' }}</template>
          </td>
          <td class="muted">{{ evidence[key] || '未读到' }}</td>
        </tr>
      </table>
      <div v-for="n in probe.notes" :key="n" class="muted" style="margin-top:4px">· {{ n }}</div>
      <div class="muted" style="margin-top:6px">
        以上为自动推测，<b>请核对下面的表单</b>；填错了会导致整批题进错册或全判超纲。
      </div>
    </div>

    <div class="grid cols3">
      <label class="f"><span>资料类型</span>
        <select v-model="form.role">
          <option value="textbook">课本（建纲，作为对纲标尺）</option>
          <option value="paper">试卷（有题号的成卷）</option>
          <option value="misc">散题（教辅、讲义、自制资料）</option>
        </select>
      </label>
      <label class="f"><span>科目</span>
        <select v-model="form.subject">
          <option>数学</option><option>语文</option><option>英语</option>
          <option>物理</option><option>化学</option><option>生物</option>
          <option>历史</option><option>地理</option><option>政治</option>
        </select>
      </label>
      <label class="f"><span>年级</span>
        <select v-model.number="form.grade">
          <option v-for="g in 12" :key="g" :value="g">{{ g }} 年级</option>
        </select>
      </label>
      <label class="f"><span>学期</span>
        <select v-model="form.semester">
          <option>上册</option><option>下册</option><option>全一册</option>
        </select>
      </label>
      <label class="f"><span>出版社/版本</span>
        <input v-model="form.publisher" placeholder="如：人教版" />
      </label>
      <label class="f"><span>版别年份</span>
        <input type="number" v-model.number="form.edition_year" />
      </label>
      <label class="f"><span>标题（留空用文件名）</span><input v-model="form.title" /></label>
    </div>
    <div class="muted" style="margin-top:4px">当前学段：{{ gradeLabel }}</div>

    <div v-if="err" class="errbox">{{ err }}</div>
    <div class="btnrow">
      <button class="primary" :disabled="busy || (settings && !settings.llm_api_key)" @click="parse">
        {{ busy ? '拆解中…（可能需要几分钟）' : '开始拆解' }}
      </button>    
    </div>

    <template v-if="bundle">
      <h3>拆解预览：{{ bundle.book?.title }}（{{ (bundle.questions || []).length }} 题）</h3>
      <div v-for="(q, i) in (bundle.questions || []).slice(0, 10)" :key="i"
           class="q-answer" style="background:#f6f8fb;border-left-color:#b9c4d6">
        <b>{{ i + 1 }}. [{{ q.q_type }}·难度{{ q.difficulty }}]</b> {{ q.stem }}
        <div class="muted">答案：{{ q.answer }} ｜ 考点：{{ (q.knowledge_points || []).join('、') }}</div>
      </div>
      <p v-if="(bundle.questions || []).length > 10" class="muted">…仅显示前 10 题，导入后可在题库查看全部。</p>
      <button class="primary" @click="commit">确认无误，导入题库</button>
    </template>
  </div>
</template>
