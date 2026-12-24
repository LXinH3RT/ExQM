<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useAsync } from '../composables/useAsync.js'
import { api, ANSWER_STATUS_LABEL, DIFF_LABEL } from '../api.js'
import { confirmAction } from '../composables/useConfirm.js'
import QuestionCard from '../components/QuestionCard.vue'

const qtypes = ref([])
const textbooks = ref([])
const units = ref([])
const kps = ref([])
const batches = ref([])
const items = ref([])
const total = ref(0)
const { err, fail } = useAsync()
const loading = ref(false)

const f = reactive({
  textbook_id: '', unit_id: '', q_type: '', difficulty: '', kp: '',
  scope_status: '', status: '', answer_status: '', batch_id: '', q: '', page: 1,
})
const PAGE_SIZE = 20

function batchLabel(b) {
  const when = (b.doc_date || (b.imported_at || '').slice(0, 10) || '').trim()
  const n = b.question_count ? `${b.question_count} 题` : ''
  return [when, n].filter(Boolean).map((x) => ' · ' + x).join('')
}

async function loadRefs() {
  qtypes.value = await api.get('/api/qtypes')
  textbooks.value = await api.get('/api/books/textbooks')
  batches.value = await api.get('/api/books/batches')
}
async function loadUnits() {
  units.value = []; kps.value = []
  if (!f.textbook_id) return
  const detail = await api.get(`/api/books/${f.textbook_id}`)
  units.value = detail.units
  kps.value = (await api.get(`/api/questions/knowledge-points?textbook_id=${f.textbook_id}`))
    .map((k) => ({ ...k, label: `${k.unit_seq}·${k.name}` }))
}
async function load() {
  loading.value = true; err.value = ''
  try {
    const p = new URLSearchParams()
    for (const [k, v] of Object.entries(f)) if (v !== '' && v != null) p.set(k, v)
    p.set('page_size', PAGE_SIZE)
    const data = await api.get(`/api/questions?${p}`)
    items.value = data.items; total.value = data.total
  } catch (e) { fail(e) }
  loading.value = false
}

const answerStats = computed(() => {
  const out = { present: 0, missing: 0, ai_draft: 0 }
  for (const x of items.value) {
    const k = x.answer_status || 'missing'
    if (k in out) out[k]++
  }
  return out
})

const bulkMsg = ref('')
const bulkBusy = ref(false)

function currentFilters() {
  const out = {}
  for (const [k, v] of Object.entries(f)) {
    if (k === 'page') continue
    if (v !== '' && v != null) out[k] = v
  }
  return out
}

function confirmScope(filters, label) {
  const noFilter = !Object.keys(filters).length
  if (noFilter) {
    if (!confirmAction(
      `当前没有任何筛选条件，这会改到全库 ${total.value} 道题。\n`
      + `确定要把全库题目${label}？\n\n这一步无法撤销。`)) return false
  }
  return confirmAction(`把当前筛选到的全部 ${total.value} 道题目${label}？`)
}

async function bulk(setStatus, label) {
  err.value = ''; bulkMsg.value = ''
  const filters = currentFilters()
  const noFilter = !Object.keys(filters).length
  if (!confirmScope(filters, label)) return
  bulkBusy.value = true
  try {
    const body = { ...filters }
    if (noFilter) body.all_scope = true
    if (setStatus) body.set_status = setStatus
    const r = await api.post('/api/questions/bulk', body)
    bulkMsg.value = `${label}：命中 ${r.matched} 题，实际变更 ${r.changed} 题`
    await load()
  } catch (e) { fail(e) }
  bulkBusy.value = false
}

async function bulkScope(scope) {
  err.value = ''; bulkMsg.value = ''
  const filters = currentFilters()
  if (!confirmScope(filters, '标为「提优拓展」')) return
  bulkBusy.value = true
  try {
    const body = { ...filters, set_scope_status: scope }
    if (!Object.keys(filters).length) body.all_scope = true
    const r = await api.post('/api/questions/bulk', body)
    bulkMsg.value = `标为提优：命中 ${r.matched} 题，实际变更 ${r.changed} 题`
    await load()
  } catch (e) { fail(e) }
  bulkBusy.value = false
}

function reset() {
  Object.assign(f, {
    textbook_id: '', unit_id: '', q_type: '', difficulty: '', kp: '',
    scope_status: '', status: '', answer_status: '', batch_id: '', q: '', page: 1,
  })
  loadUnits()
  load()
}

watch(() => f.textbook_id, loadUnits)
onMounted(async () => { await loadRefs(); await load() })
</script>

<template>
  <h2>题库</h2>
  <div class="card">
    <div class="grid cols3">
      <label class="f"><span>教材纲（课本）</span>
        <select v-model="f.textbook_id">
          <option value="">全部</option>
          <option v-for="b in textbooks" :key="b.id" :value="b.id">{{ b.title }}</option>
        </select>
      </label>
      <label class="f"><span>单元</span>
        <select v-model="f.unit_id">
          <option value="">全部</option>
          <option v-for="u in units" :key="u.id" :value="u.id">{{ u.seq }}. {{ u.name }}</option>
        </select>
      </label>
      <label class="f"><span>知识点</span>
        <select v-model="f.kp">
          <option value="">全部</option>
          <option v-for="k in kps" :key="k.name + k.unit_id" :value="k.name">{{ k.label }}</option>
        </select>
      </label>
      <label class="f"><span>来源文档</span>
        <select v-model="f.batch_id">
          <option value="">全部</option>
          <option v-for="b in batches" :key="b.id" :value="b.id">
            {{ b.book_title }}{{ batchLabel(b) }}
          </option>
        </select>
      </label>
      <label class="f"><span>题型</span>
        <select v-model="f.q_type"><option value="">全部</option><option v-for="t in qtypes" :key="t" :value="t">{{ t }}</option></select>
      </label>
      <label class="f"><span>难度</span>
        <select v-model="f.difficulty">
          <option value="">全部</option>
          <option v-for="d in [1,2,3,4,5]" :key="d" :value="d">{{ DIFF_LABEL[d] }}</option>
        </select>
      </label>
      <label class="f"><span>答案状态</span>
        <select v-model="f.answer_status">
          <option value="">全部</option>
          <option v-for="(label, key) in ANSWER_STATUS_LABEL" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <label class="f"><span>审核状态</span>
        <select v-model="f.status">
          <option value="">全部</option>
          <option value="confirmed">已确认</option>
          <option value="draft">待审核</option>
          <option value="rejected">已驳回</option>
        </select>
      </label>
      <label class="f"><span>对纲结论</span>
        <select v-model="f.scope_status">
          <option value="">全部</option>
          <option value="ok">范围内</option>
          <option value="extension">提优拓展</option>
          <option value="suspect">疑似超纲</option>
          <option value="pending">待对纲</option>
        </select>
      </label>
    </div>
    <label class="f"><span>搜索题干 / 答案</span><input v-model="f.q" placeholder="如：因式分解、△ABC" @keyup.enter="f.page = 1; load()" /></label>
    <div class="btnrow">
      <button class="primary" @click="f.page = 1; load()">查询</button>
      <button @click="reset">重置</button>
      <span class="muted">共 {{ total }} 题</span>
      <span v-if="answerStats.missing" class="muted">本页 {{ answerStats.missing }} 题待补答案</span>
      <a v-if="answerStats.missing || answerStats.ai_draft" href="#/review" class="muted">→ 去待审核补答案</a>
    </div>
    <div class="btnrow" style="margin-top:8px;border-top:1px dashed var(--line);padding-top:8px">
      <span class="muted">批量（作用于当前筛选出的全部 {{ total }} 题，不只是本页）：</span>
      <button :disabled="bulkBusy" @click="bulk('confirmed', '确认入池')">全部确认入池</button>
      <button :disabled="bulkBusy" @click="bulk('draft', '退回待审核')">全部退回待审核</button>
      <button :disabled="bulkBusy" @click="bulkScope('extension')">超纲的标为提优</button>
    </div>
  </div>

  <div v-if="bulkMsg" class="warnbox" style="background:#e7f7ec;border-color:#9bdcb0;color:#116632">{{ bulkMsg }}</div>

  <div v-if="err" class="errbox">{{ err }}</div>
  <div v-if="loading" class="muted">加载中…</div>
  <template v-for="q in items" :key="q.id">
    <QuestionCard :q="q" :qtypes="qtypes" :show-answer-tools="false" @changed="load" />
  </template>
  <div class="btnrow" v-if="total > PAGE_SIZE">
    <button :disabled="f.page <= 1" @click="f.page--; load()">上一页</button>
    <span class="muted">第 {{ f.page }} 页 / 共 {{ Math.ceil(total / PAGE_SIZE) }} 页</span>
    <button :disabled="f.page >= Math.ceil(total / PAGE_SIZE)" @click="f.page++; load()">下一页</button>
  </div>
</template>
