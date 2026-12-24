<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useAsync } from '../composables/useAsync.js'
import { useRouter } from 'vue-router'
import { api, DIFF_LABEL } from '../api.js'

const router = useRouter()
const textbooks = ref([])
const units = ref([])
const typeStats = ref({})
const qtypes = ref([])
const { err, fail } = useAsync()
const busy = ref(false)
const statsLoading = ref(false)

const cfg = reactive({
  textbook_id: '',
  selectedUnits: [],
  title: '',
  total_score: 100,
  duration_minutes: 60,
  include_extension: false,
  difficulty_min: 1,
  difficulty_max: 5,
  seed: '',
  counts: {},
  per_type_score: {},
})

const textbook = computed(() => textbooks.value.find(b => b.id === Number(cfg.textbook_id)))
const unitWord = computed(() => ((textbook.value?.grade ?? 7) >= 7 ? '章' : '单元'))

const totalPicked = computed(() => (
  Object.values(cfg.counts).reduce((s, n) => s + (Number(n) > 0 ? Number(n) : 0), 0)
))
const totalAvailable = computed(() => (
  Object.values(typeStats.value).reduce((s, n) => s + Number(n || 0), 0)
))

let statsSeq = 0

async function loadStats() {
  if (!cfg.textbook_id || !cfg.selectedUnits.length) {
    typeStats.value = {}
    return
  }
  const mine = ++statsSeq
  statsLoading.value = true
  try {
    const p = new URLSearchParams({
      textbook_id: cfg.textbook_id,
      unit_ids: cfg.selectedUnits.join(','),
      include_extension: String(cfg.include_extension),
    })
    if (cfg.difficulty_min != null) p.set('difficulty_min', cfg.difficulty_min)
    if (cfg.difficulty_max != null) p.set('difficulty_max', cfg.difficulty_max)
    const r = await api.get(`/api/questions/type-stats?${p}`)
    if (mine !== statsSeq) return
    typeStats.value = (r && r.stats) || {}
  } catch (e) {
    if (mine === statsSeq) fail(e)
  } finally {
    if (mine === statsSeq) statsLoading.value = false
  }
}

let statsTimer = null

function loadStatsDebounced() {
  if (statsTimer) clearTimeout(statsTimer)
  statsTimer = setTimeout(loadStats, 300)
}

async function loadTextbook() {
  units.value = []
  cfg.selectedUnits = []
  typeStats.value = {}
  if (!cfg.textbook_id) return
  const detail = await api.get(`/api/books/${cfg.textbook_id}`)
  units.value = detail.units
  const withQ = units.value.filter(u => (u.question_count || 0) > 0).map(u => u.id)
  cfg.selectedUnits = withQ.length ? withQ : units.value.map(u => u.id)
  await loadStats()
}

watch(() => cfg.selectedUnits, loadStatsDebounced, { deep: true })
watch([() => cfg.include_extension], loadStatsDebounced)

function toggleUnit(u) {
  const i = cfg.selectedUnits.indexOf(u.id)
  if (i >= 0) cfg.selectedUnits.splice(i, 1)
  else cfg.selectedUnits.push(u.id)
}
function selectAll() { cfg.selectedUnits = units.value.map(u => u.id) }
function selectNone() { cfg.selectedUnits = [] }
function selectWithQuestions() {
  cfg.selectedUnits = units.value.filter(u => (u.question_count || 0) > 0).map(u => u.id)
}

function fillTemplate() {
  const plan = { 单选题: 10, 多选题: 2, 填空题: 6, 解答题: 4 }
  const out = {}
  for (const [t, want] of Object.entries(plan)) {
    const avail = Number(typeStats.value[t] || 0)
    const n = Math.min(want, avail)
    if (n > 0) out[t] = n
  }
  cfg.counts = out
}

function clearCounts() { cfg.counts = {} }

function fixDifficulty() {
  if (cfg.difficulty_min > cfg.difficulty_max) {
    const t = cfg.difficulty_min
    cfg.difficulty_min = cfg.difficulty_max
    cfg.difficulty_max = t
  }
}

const DIFF_MIN = 1
const DIFF_MAX = 5

const rangeFillStyle = computed(() => {
  const span = DIFF_MAX - DIFF_MIN
  const from = ((cfg.difficulty_min - DIFF_MIN) / span) * 100
  const to = ((cfg.difficulty_max - DIFF_MIN) / span) * 100
  return { left: `${from}%`, width: `${Math.max(to - from, 0)}%` }
})

function onMinInput(e) {
  const v = Number(e.target.value)
  cfg.difficulty_min = Math.min(v, cfg.difficulty_max)
  e.target.value = cfg.difficulty_min
}

function onMaxInput(e) {
  const v = Number(e.target.value)
  cfg.difficulty_max = Math.max(v, cfg.difficulty_min)
  e.target.value = cfg.difficulty_max
}

function onRangeSettled() {
  loadStatsDebounced()
}

async function generate() {
  err.value = ''
  if (!cfg.selectedUnits.length) { err.value = '请至少勾选一个单元'; return }
  if (totalPicked.value === 0) { err.value = '请填写至少一个题型的数量'; return }
  fixDifficulty()
  busy.value = true
  try {
    const body = {
      textbook_id: Number(cfg.textbook_id),
      unit_ids: [...cfg.selectedUnits],
      total_score: Number(cfg.total_score),
      duration_minutes: Number(cfg.duration_minutes),
      include_extension: cfg.include_extension,
      difficulty_min: cfg.difficulty_min,
      difficulty_max: cfg.difficulty_max,
      counts: Object.fromEntries(
        Object.entries(cfg.counts).filter(([, n]) => Number(n) > 0)),
      per_type_score: Object.fromEntries(
        Object.entries(cfg.per_type_score).filter(([, n]) => Number(n) > 0)),
    }
    if (cfg.title) body.title = cfg.title
    if (cfg.seed !== '' && cfg.seed != null) body.seed = Number(cfg.seed)
    const paper = await api.post('/api/papers', body)
    const warn = paper.config && paper.config.shortage && paper.config.shortage.length
    router.push(`/papers/${paper.id}${warn ? '?shortage=1' : ''}`)
  } catch (e) { fail(e) }
  busy.value = false
}

onMounted(async () => {
  qtypes.value = await api.get('/api/qtypes')
  textbooks.value = await api.get('/api/books/textbooks')
  if (textbooks.value.length) {
    const withQ = textbooks.value.find(b => (b.question_count || 0) > 0)
    cfg.textbook_id = (withQ || textbooks.value[0]).id
    await loadTextbook()
  }
})
</script>

<template>
  <h2>组卷</h2>
  <div v-if="!textbooks.length" class="card">
    <h3>还没有教材纲，暂时无法组卷</h3>
    <p>
      组卷要按「单元范围 + 不超纲」抽题，所以必须先把一本课本拆成
      <b>纲</b>（单元目录 + 知识点）。纲是判定超纲的标尺，没有它，
      导入的题目都会停在「待对纲」，也无法按单元组卷。
    </p>
    <p class="muted">
      程序不再自带任何教材纲——纲的内容要来自你自己手上的课本。
    </p>
    <ol style="margin:8px 0 12px 20px;line-height:1.9">
      <li>
        <a href="#/ingest">导入</a>页的「方式一：本地 Agent 拆解（推荐）」：
        把课本 PDF 交给本地编码 Agent，按 <code>agent/AGENTS.md</code> 的
        手册做目录级拆解，产物投到 <code>data/inbox/</code>。
      </li>
      <li>
        或「方式二」直接上传 PDF，由内置视觉模型拆解（需要先在
        <a href="#/settings">设置</a>里填一个 LLM API key）。
      </li>
      <li>回到<a href="#/books">资料库</a>页，对投递的产物点「校验并导入」。</li>
    </ol>
    <p class="muted">
      只有一两册、想手动填？用任意文本编辑器照
      <code>packages/schema/catalog-bundle.schema.json</code> 写一份最小
      的 <code>{"book": …, "units": […]}</code> 也能导入。
    </p>
  </div>

  <div class="card" v-if="textbooks.length">
    <h3>① 范围（对纲：只抽已学单元内、不超纲的题）</h3>
    <label class="f"><span>教材纲</span>
      <select v-model="cfg.textbook_id" @change="loadTextbook">
        <option v-for="b in textbooks" :key="b.id" :value="b.id">
          {{ b.title }}{{ b.question_count ? `（${b.question_count} 题）` : '（暂无题）' }}
        </option>
      </select>
    </label>

    <div class="f" style="margin-top:10px">
      <span>选{{ unitWord }}（可多选，允许不连续）</span>
      <div class="btnrow" style="margin:6px 0">
        <button @click="selectAll">全选</button>
        <button @click="selectWithQuestions">只选有题的</button>
        <button @click="selectNone">清空</button>
        <span class="muted">已选 {{ cfg.selectedUnits.length }} / {{ units.length }} 个{{ unitWord }}</span>
      </div>
      <div class="unitpick">
        <label v-for="u in units" :key="u.id" class="unitbox"
               :class="{ on: cfg.selectedUnits.includes(u.id), empty: !u.question_count }">
          <input type="checkbox" :checked="cfg.selectedUnits.includes(u.id)"
                 @change="toggleUnit(u)" style="width:auto" />
          <span class="seq">{{ u.seq }}</span>
          <span class="nm">{{ u.name }}</span>
          <span class="cnt">{{ u.question_count }} 题</span>
        </label>
      </div>
      <p v-if="!units.length" class="muted">这本纲还没有单元目录。</p>
    </div>

    <div class="f" style="margin-top:12px">
      <span>难度区间</span>
      <div class="dualrange">
        <div class="dualrange-track">
          <div class="dualrange-fill" :style="rangeFillStyle"></div>
        </div>
        <input
          class="dualrange-input"
          type="range"
          min="1"
          max="5"
          step="1"
          v-model.number="cfg.difficulty_min"
          @input="onMinInput"
          @change="onRangeSettled"
          aria-label="最低难度"
        />
        <input
          class="dualrange-input"
          type="range"
          min="1"
          max="5"
          step="1"
          v-model.number="cfg.difficulty_max"
          @input="onMaxInput"
          @change="onRangeSettled"
          aria-label="最高难度"
        />
      </div>
      <div class="dualrange-scale">
        <span v-for="d in [1,2,3,4,5]" :key="d"
              :class="{ on: d >= cfg.difficulty_min && d <= cfg.difficulty_max }">
          {{ d }} · {{ DIFF_LABEL[d] }}
        </span>
      </div>
      <div class="muted" style="margin-top:4px">
        已选：{{ DIFF_LABEL[cfg.difficulty_min] }} ~ {{ DIFF_LABEL[cfg.difficulty_max] }}
        <template v-if="cfg.difficulty_min === 1 && cfg.difficulty_max === 5">（不限）</template>
      </div>
    </div>

    <label class="f" style="display:flex;align-items:center;gap:8px;margin-top:8px">
      <input type="checkbox" v-model="cfg.include_extension" style="width:auto" />
      <span style="color:var(--ink)">包含提优拓展题（实验班等略超前于进度的题）</span>
    </label>
  </div>

  <div class="card" v-if="units.length">
    <h3>② 题型配额（留空 = 不出该题型）</h3>
    <div v-if="totalAvailable === 0 && !statsLoading" class="warnbox">
      当前范围里没有可用题目。可能的原因：<br />
      · 这一册还没有导入题目（换一册试试，下拉里标了每册题量）<br />
      · 题目还是「待审核」状态——去 <a href="#/review">待审核</a> 确认入池<br />
      · 难度区间筛掉了所有题，或勾选的单元本身没有题
    </div>
    <div class="btnrow" style="margin-bottom:8px">
      <button @click="fillTemplate">按可用量填常用配额</button>
      <button @click="clearCounts">清空配额</button>
      <span class="muted">已选 {{ totalPicked }} 题</span>
      <span class="muted">
        {{ statsLoading ? '统计中…' : `可选总量 ${totalAvailable} 题` }}
      </span>
    </div>
    <div class="grid cols4">
      <label v-for="t in qtypes" :key="t" class="f">
        <span>{{ t }}（可用 {{ typeStats[t] || 0 }} 题）</span>
        <input type="number" min="0" :max="typeStats[t] || 0"
               v-model.number="cfg.counts[t]" placeholder="0" />
      </label>
    </div>
    <p v-if="totalPicked > totalAvailable && totalAvailable > 0" class="warnbox">
      已选 {{ totalPicked }} 题，超过当前范围的可用量 {{ totalAvailable }} 题，
      生成时会按实际能抽到的数量出卷并提示缺口。
    </p>
    <details style="margin-top:6px">
      <summary>高级：自定义每题分值 / 随机种子（固定种子可复现同一张卷）</summary>
      <div class="grid cols4" style="margin-top:8px">
        <label v-for="t in qtypes" :key="'s' + t" class="f">
          <span>{{ t }} 每题分</span>
          <input type="number" step="0.5" min="0" v-model.number="cfg.per_type_score[t]" placeholder="默认" />
        </label>
      </div>
      <label class="f" style="max-width:220px"><span>随机种子</span><input type="number" v-model.number="cfg.seed" placeholder="留空随机" /></label>
    </details>
  </div>

  <div class="card" v-if="units.length">
    <h3>③ 卷面</h3>
    <div class="grid cols4">
      <label class="f"><span>卷名（留空自动生成）</span><input v-model="cfg.title" :placeholder="textbook ? `${textbook.grade}年级${textbook.subject}${textbook.semester}` : ''" /></label>
      <label class="f"><span>总分</span><input type="number" v-model.number="cfg.total_score" /></label>
      <label class="f"><span>限时（分钟）</span><input type="number" v-model.number="cfg.duration_minutes" /></label>
    </div>
    <div v-if="err" class="errbox">{{ err }}</div>
    <button class="primary" :disabled="busy || !cfg.textbook_id" @click="generate">
      {{ busy ? '生成中…' : '生成试卷 →' }}
    </button>
    <p class="muted" style="margin-bottom:0">
      默认规格：满分 {{ cfg.total_score }} 分 · 限时 {{ cfg.duration_minutes }} 分钟 · 只抽已确认题目 · 分值按题型自动配平。
    </p>
  </div>
</template>

<style scoped>
.unitpick {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 6px;
  max-height: 320px;
  overflow: auto;
  padding: 2px;
}
.unitbox {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  cursor: pointer;
  background: #fff;
  font-size: 13px;
}
.unitbox:hover { background: #f8fafc; }
.unitbox.on { border-color: #7aa7e0; background: #eef5ff; }
.unitbox.empty { opacity: 0.45; }
.unitbox .seq {
  flex: 0 0 auto;
  font-weight: 600;
  color: var(--brand, #2b6cb0);
}
.unitbox .nm {
  flex: 1 1 auto;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.unitbox .cnt { flex: 0 0 auto; color: #94a3b8; font-size: 12px; }

.dualrange {
  position: relative;
  height: 28px;
  margin: 2px 0 2px;
}
.dualrange-track {
  position: absolute;
  top: 11px;
  left: 0;
  right: 0;
  height: 6px;
  border-radius: 3px;
  background: var(--line, #e4e7ec);
}
.dualrange-fill {
  position: absolute;
  top: 0;
  height: 100%;
  border-radius: 3px;
  background: var(--brand, #2f6fed);
}
.dualrange-input {
  position: absolute;
  top: 0;
  left: 0;
  width: 100%;
  height: 28px;
  margin: 0;
  background: none;
  pointer-events: none;
  -webkit-appearance: none;
  appearance: none;
}
.dualrange-input::-webkit-slider-thumb {
  -webkit-appearance: none;
  appearance: none;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #fff;
  border: 2px solid var(--brand, #2f6fed);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.25);
  cursor: pointer;
  pointer-events: auto;
}
.dualrange-input::-moz-range-thumb {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: #fff;
  border: 2px solid var(--brand, #2f6fed);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.25);
  cursor: pointer;
  pointer-events: auto;
}
.dualrange-input::-moz-range-track {
  background: none;
  border: none;
}
.dualrange-input:focus-visible::-webkit-slider-thumb {
  outline: 2px solid var(--brand-soft, #e8f0fe);
}
.dualrange-scale {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #94a3b8;
  margin-top: 2px;
}
.dualrange-scale .on { color: var(--ink, #1f2430); font-weight: 600; }
</style>
