<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { api, ANSWER_STATUS_LABEL, DIFF_LABEL } from '../api.js'
import QuestionCard from '../components/QuestionCard.vue'

/**
 * 题库页：只做筛选与检索。
 *
 * 补答案相关的入口（「仅看待补答案」「补答案图」「确认 AI 答案」）已迁到
 * 「待审核 → 待补答案」。理由：补答案本质是审核动作，它要按**整份卷子**
 * 来看——第 3 题的答案要对着第 2、4 题的题干确认。散在题库页里按单题处理，
 * 补一份 25 题的卷子要在 5 个分页之间来回翻，还得自己记住哪些补过。
 */
const qtypes = ref([])
const textbooks = ref([])
const units = ref([])
const kps = ref([])
const batches = ref([])
const items = ref([])
const total = ref(0)
const err = ref('')
const loading = ref(false)

const f = reactive({
  textbook_id: '', unit_id: '', q_type: '', difficulty: '', kp: '',
  scope_status: '', status: '', answer_status: '', batch_id: '', q: '', page: 1,
})
const PAGE_SIZE = 20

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
  } catch (e) { err.value = e.message }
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

/** 当前筛选条件（去掉分页与目标状态，避免把目标当成筛选）。 */
function currentFilters() {
  const out = {}
  for (const [k, v] of Object.entries(f)) {
    if (k === 'page') continue
    if (v !== '' && v != null) out[k] = v
  }
  return out
}

/**
 * 批量把「当前筛选出的全部题目」改成某个审核/对纲状态。
 * 不是只改本页——本页只有 20 条，99 题要翻 5 页，逐页点没有意义。
 */
async function bulk(setStatus, label) {
  err.value = ''; bulkMsg.value = ''
  const filters = currentFilters()
  const noFilter = !Object.keys(filters).length
  if (noFilter && !confirm(
    `当前没有任何筛选条件，这会改到全库 ${total.value} 道题。\n确定继续？`)) return
  if (!confirm(`把当前筛选到的全部 ${total.value} 道题目${label}？`)) return
  bulkBusy.value = true
  try {
    const body = { ...filters }
    if (noFilter) body.all_scope = true      // 显式声明「我知道这是全库操作」
    if (setStatus) body.set_status = setStatus
    const r = await api.post('/api/questions/bulk', body)
    bulkMsg.value = `${label}：命中 ${r.matched} 题，实际变更 ${r.changed} 题`
    await load()
  } catch (e) { err.value = e.message }
  bulkBusy.value = false
}

/** 只动对纲结论，不动审核状态。 */
async function bulkScope(scope) {
  err.value = ''; bulkMsg.value = ''
  const filters = currentFilters()
  if (!confirm('把当前筛选到的全部题目标为「提优拓展」？')) return
  bulkBusy.value = true
  try {
    const body = { ...filters, set_scope_status: scope }
    if (!Object.keys(filters).length) body.all_scope = true
    const r = await api.post('/api/questions/bulk', body)
    bulkMsg.value = `标为提优：命中 ${r.matched} 题，实际变更 ${r.changed} 题`
    await load()
  } catch (e) { err.value = e.message }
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
            {{ b.book_title }}{{ b.source_file ? ' · ' + b.source_file : '' }}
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
