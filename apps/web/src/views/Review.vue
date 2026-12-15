<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { api, ANSWER_STATUS_LABEL } from '../api.js'
import { renderQuestion, stripMath } from '../math.js'
import QuestionCard from '../components/QuestionCard.vue'

const qtypes = ref([])
const drafts = ref([])
const formulaMissing = ref([])
const suspects = ref([])
const pendingScope = ref([])
const batches = ref([])
const reviewItems = ref([])
const quarantined = ref([])
const tab = ref('quarantine')
const err = ref('')
const msg = ref('')

const counts = ref({
  draft: 0,
  formula_missing: 0,
  suspect: 0,
  pending_scope: 0,
  review: 0,
  quarantined: 0,
})

const fixes = ref({})
const rescoping = ref(false)

function batchLabel(b) {
  const when = (b.doc_date || (b.imported_at || '').slice(0, 10) || '').trim()
  return when ? ' · ' + when : ''
}

const selectedBatch = ref('')
const batchDetail = ref(null)
const rawText = ref('')
const parsing = ref(false)
const parseResult = ref(null)
const staged = ref([])
const answerDrafts = ref({})
const onlyMissing = ref(true)

async function load() {
  err.value = ''
  try {
    counts.value = await api.get('/api/questions/counts')
        drafts.value = (await api.get('/api/questions?status=draft&page_size=200')).items
    formulaMissing.value = (await api.get(
      '/api/questions?formula_missing=true&page_size=200')).items
    suspects.value = (await api.get('/api/questions?scope_status=suspect&page_size=200')).items
    pendingScope.value = (await api.get(
      '/api/questions?scope_status=pending&page_size=200')).items
    reviewItems.value = await api.get('/api/answers/review')
    quarantined.value = await api.get('/api/answers/review?kind=bad_question')
    batches.value = await api.get('/api/books/batches')
    if (!selectedBatch.value && batches.value.length) {
      selectedBatch.value = (batches.value[0] || {}).id
    }
    await loadBatchDetail()
    await loadStaging()
  } catch (e) { err.value = e.message }
}

async function loadBatchDetail() {
  batchDetail.value = null
  if (!selectedBatch.value) return
  batchDetail.value = await api.get(`/api/books/batches/${selectedBatch.value}/questions`)
}

async function loadStaging() {
  try { staged.value = await api.get('/api/answers/staging') } catch { staged.value = [] }
}

const batchMissing = computed(() => {
  if (!batchDetail.value) return []
  return batchDetail.value.items.filter((i) => i.answer_status !== 'present')
})

const shownItems = computed(() => {
  if (!batchDetail.value) return []
  return onlyMissing.value ? batchMissing.value : batchDetail.value.items
})

const itemView = computed(() => {
  const out = {}
  for (const it of shownItems.value) {
    out[it.source_id] = renderQuestion({
      stem: it.stem, options: it.options, images: it.images,
    })
  }
  return out
})

const batchProgress = computed(() => {
  const all = batchDetail.value?.items?.length || 0
  const done = all - batchMissing.value.length
  return all ? Math.round((done / all) * 100) : 0
})

async function parseOnly() {
  err.value = ''; msg.value = ''; parseResult.value = null; parsing.value = true
  try {
    parseResult.value = await api.post('/api/answers/parse', {
      text: rawText.value,
      batch_id: Number(selectedBatch.value) || null,
    })
  } catch (e) { err.value = e.message }
  parsing.value = false
}

async function applyAll() {
  err.value = ''; msg.value = ''; parsing.value = true
  try {
    const out = await api.post('/api/answers/parse-apply', {
      text: rawText.value,
      batch_id: Number(selectedBatch.value) || null,
    })
    parseResult.value = { applied: out.applied, staged: out.staged, mode: 'applied' }
    msg.value = `已写入 ${(out.applied || []).length} 条，暂存 ${(out.staged || []).length} 条`
    rawText.value = ''
    await loadBatchDetail()
    await loadStaging()
  } catch (e) { err.value = e.message }
  parsing.value = false
}

async function rematch() {
  err.value = ''
  try {
    await api.post('/api/answers/staging/rematch')
    await loadStaging()
    await loadBatchDetail()
  } catch (e) { err.value = e.message }
}

function editAnswer(it) {
  answerDrafts.value[it.source_id] = {
    answer: it.answer || '',
    answer_status: 'present',
  }
}

async function saveAnswer(it) {
  const d = answerDrafts.value[it.source_id]
  if (!d || !d.answer.trim()) { err.value = '答案不能为空'; return }
  err.value = ''; msg.value = ''
  try {
    await api.patch(`/api/questions/${it.question_id}`, {
      answer: d.answer,
      answer_status: d.answer_status || 'present',
    })
    delete answerDrafts.value[it.source_id]
    msg.value = `第 ${it.question_no || '?'} 题答案已保存`
    await loadBatchDetail()
  } catch (e) { err.value = e.message }
}

async function uploadAnswerImage(it, ev) {
  const file = ev.target.files?.[0]
  if (!file) { return }
  const dataUrl = await new Promise((resolve) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result)
    reader.readAsDataURL(file)
  })
  err.value = ''
  try {
    await api.patch(`/api/questions/${it.question_id}`, {
      answer_image: dataUrl, answer_status: 'present',
    })
    await loadBatchDetail()
  } catch (e) { err.value = e.message }
  ev.target.value = ''
}


async function resolve(item, action) {
  err.value = ''
  try {
    const body = action === 'accept' && fixes.value[item.id]
      ? { patch: fixes.value[item.id] }
      : undefined
    const r = await api.post(`/api/answers/review/${item.id}/resolve?action=${action}`, body)
    delete fixes.value[item.id]
    if (r && r.rescope && r.rescope.from !== r.rescope.to) {
      msg.value = r.rescope.to === 'ok'
        ? `已采纳。对纲结论已刷新：${r.rescope.from} → ok，这道题现在可以进组卷池了。`
        : `已采纳。对纲结论已刷新：${r.rescope.from} → ${r.rescope.to}。${r.rescope.reason || ''}`
    } else {
      msg.value = '已采纳'
    }
    await load()
  } catch (e) { err.value = e.message }
}

async function rescope() {
  err.value = ''
  msg.value = ''
  rescoping.value = true
  try {
    const r = await api.post('/api/questions/rescope', {})
    msg.value = r.changed
      ? `已重判 ${r.changed} 道（共检查 ${r.matched} 道），转回纲内的题目已从这一栏移走。`
      : `检查了 ${r.matched} 道，没有需要改判的题。`
    await load()
  } catch (e) { err.value = e.message }
  finally { rescoping.value = false }
}

function editFix(item) {
  const inc = item.incoming || {}
  fixes.value[item.id] = {
    stem: inc.stem || '',
    q_type: inc.q_type || '',
    knowledge_points: (inc.knowledge_points || []).join('、'),
    options: (inc.options || []).join('\n'),
    question_no: inc.question_no || '',
  }
}

function submitFix(item) {
  const f = { ...fixes.value[item.id] }
  f.knowledge_points = f.knowledge_points.split(/[、,，]/).map(s => s.trim()).filter(Boolean)
  f.options = f.options.split('\n').map(s => s.trim()).filter(Boolean)
  if (!f.options.length) delete f.options
  fixes.value[item.id] = f
  return resolve(item, 'accept')
}

watch(() => selectedBatch.value, loadBatchDetail)

onMounted(async () => {
  qtypes.value = await api.get('/api/qtypes')
  await load()
})
</script>

<template>
  <h2>待审核</h2>
  <div class="warnbox">
    拆解产物一律先进入这里，<b>确认后</b>才会进入组卷池。缺题干/题型/知识点的题目
    <b>不会入库</b>，留在「未入库待补全」里；补全后才能采纳。
    答案可以按<b>整份卷子</b>粘贴补，也可以<b>逐题</b>补，两种粒度都在「待补答案」里。
  </div>
  <div class="btnrow" style="margin-bottom:12px">
    <button :class="{ primary: tab === 'quarantine' }" @click="tab = 'quarantine'">
      未入库待补全（{{ counts.quarantined }}）
    </button>
    <button :class="{ primary: tab === 'draft' }" @click="tab = 'draft'">待确认（{{ counts.draft }}）</button>
    <button :class="{ primary: tab === 'formula' }" @click="tab = 'formula'">
      公式待补（{{ counts.formula_missing }}）
    </button>
    <button :class="{ primary: tab === 'suspect' }" @click="tab = 'suspect'">疑似超纲（{{ counts.suspect }}）</button>
    <button :class="{ primary: tab === 'pending' }" @click="tab = 'pending'">无纲可判（{{ counts.pending_scope }}）</button>
    <button :class="{ primary: tab === 'missing' }" @click="tab = 'missing'">
      待补答案<span v-if="staged.length">（暂存 {{ staged.length }}）</span>
    </button>
    <button :class="{ primary: tab === 'review' }" @click="tab = 'review'">内容变更待复核（{{ counts.review }}）</button>
  </div>
  <div v-if="err" class="errbox">{{ err }}</div>
  <div v-if="msg" class="warnbox" style="background:#e7f7ec;border-color:#9bdcb0;color:#116632">{{ msg }}</div>

  <template v-if="tab === 'quarantine'">
    <p v-if="!quarantined.length" class="muted">没有未入库的题目。</p>
    <div v-for="it in quarantined" :key="it.id" class="card">
      <div class="q-meta">
        <span class="chip bad">未入库</span>
        <span v-if="it.question_no" class="chip">题号 {{ it.question_no }}</span>
        <span class="muted">{{ it.book_title }}</span>
      </div>
      <div class="warnbox" style="margin:8px 0">{{ it.note }}</div>

      <div v-if="!fixes[it.id]">
        <div style="margin:8px 0"><b>识别到的题面</b>：{{ it.incoming_stem || '（空）' }}</div>
        <div class="btnrow">
          <button class="primary" @click="editFix(it)">补全后入库</button>
          <button class="danger" @click="resolve(it, 'reject')">丢弃这题</button>
        </div>
      </div>

      <div v-else>
        <label class="f"><span>题干（公式用 $...$ 定界）</span>
          <textarea v-model="fixes[it.id].stem" rows="3"></textarea>
        </label>
        <div class="grid cols2">
          <label class="f"><span>题型</span>
            <select v-model="fixes[it.id].q_type">
              <option value="">（请选择）</option>
              <option v-for="t in qtypes" :key="t" :value="t">{{ t }}</option>
            </select>
          </label>
          <label class="f"><span>题号（可空）</span>
            <input v-model="fixes[it.id].question_no" />
          </label>
        </div>
        <label class="f"><span>知识点（顿号分隔，必须与教材纲一致）</span>
          <input v-model="fixes[it.id].knowledge_points" />
        </label>
        <label class="f"><span>选项（一行一个，非选择题可留空）</span>
          <textarea v-model="fixes[it.id].options" rows="4"></textarea>
        </label>
        <div class="btnrow">
          <button class="primary" @click="submitFix(it)">保存并入库</button>
          <button @click="delete fixes[it.id]">取消</button>
        </div>
      </div>
    </div>
  </template>

  <template v-if="tab === 'review'">
    <p v-if="!reviewItems.length" class="muted">没有待复核的内容变更。</p>
    <div v-for="it in reviewItems" :key="it.id" class="card">
      <div class="q-meta">
        <span class="chip bad">{{ it.kind }}</span>
        <span class="muted">{{ it.note }}</span>
      </div>
      <div style="margin:8px 0">
        <div><b>库中现有</b>：{{ it.current_stem }}</div>
        <div><b>新导入内容</b>：{{ it.incoming_stem }}</div>
      </div>
      <div class="btnrow">
        <button class="primary" @click="resolve(it, 'accept')">采用新内容</button>
        <button @click="resolve(it, 'reject')">保留旧内容</button>
      </div>
    </div>
  </template>

  <template v-if="tab === 'missing'">
    <div class="card">
      <h3>① 选一份卷子</h3>
      <div class="grid cols2">
        <label class="f"><span>导入批次</span>
          <select v-model="selectedBatch">
            <option value="">—</option>
            <option v-for="b in batches" :key="b.id" :value="b.id">
              {{ b.book_title }}{{ batchLabel(b) }}（{{ b.question_count }} 题）
            </option>
          </select>
        </label>
        <div class="f" v-if="batchDetail">
          <span>本批进度</span>
          <div class="muted">
            共 {{ batchDetail.items.length }} 题 · 待补 {{ batchMissing.length }} 题
            <template v-if="batchDetail.batch.doc_date"> · 期次 {{ batchDetail.batch.doc_date }}</template>
          </div>
          <div class="bar"><i :style="{ width: batchProgress + '%' }"></i></div>
          <div class="muted" style="font-size:12px">已完成 {{ batchProgress }}%</div>
        </div>
      </div>
      <p v-if="!batches.length" class="muted">还没有导入任何文档。先在「导入」或「资料库」里入库一份卷子。</p>
    </div>

    <div class="card" v-if="batchDetail">
      <h3>② 整份卷子：粘贴答案清单</h3>
      <p class="muted" style="margin-top:0">
        支持「1.B 2.C 3.D」、「1．A」换行写法、区间「1-5 BACDA」、「3. 解：…」解答文本。
        只有题号能精确匹配的会自动落库；其余进入下方暂存区，不会丢弃。
      </p>
      <textarea v-model="rawText" rows="7" style="width:100%"
                placeholder="1.B&#10;2.C&#10;3. 解：原式=2ab，代入得 -2"></textarea>
      <div class="btnrow">
        <button @click="parseOnly" :disabled="parsing || !rawText.trim()">先预览匹配</button>
        <button class="primary" @click="applyAll" :disabled="parsing || !rawText.trim()">
          应用（仅精确匹配）
        </button>
      </div>

      <div v-if="parseResult && parseResult.items" style="margin-top:10px">
        <div v-for="it in parseResult.items" :key="it.question_no + it.raw"
             style="padding:4px 0;border-bottom:1px solid #f1f5f9">
          <span class="chip" :class="it.matched ? 'ok' : 'bad'">
            {{ it.matched ? '自动匹配' : '需确认' }}
          </span>
          <b>{{ it.question_no || '（无题号）' }}</b>
          <span class="muted">→ {{ it.answer }}</span>
          <div v-if="it.candidates && it.candidates.length" class="muted" style="font-size:12px">
            候选：{{ stripMath(it.candidates[0].stem) }}（{{ it.candidates[0].level }}，{{ it.candidates[0].confidence }}）
          </div>
        </div>
      </div>
    </div>

    <div class="card" v-if="staged.length">
      <h3>③ 待匹配暂存区（{{ staged.length }}）</h3>
      <p class="muted" style="margin-top:0">
        这些答案在所选卷子里找不到对应题号，通常是题号识别有偏差。可重新匹配，
        或直接丢弃后改用下面的逐题补全。
      </p>
      <div class="btnrow"><button @click="rematch">重新匹配</button></div>
      <div v-for="s in staged" :key="s.id" style="padding:4px 0;border-bottom:1px solid #f1f5f9">
        <b>{{ s.question_no || '（无题号）' }}</b>
        <span class="muted">：{{ s.answer }}</span>
        <span class="warnbox" style="display:inline-block;margin-left:8px;padding:0 6px">{{ s.reason }}</span>
      </div>
    </div>

    <div class="card" v-if="batchDetail">
      <h3>④ 单题补答案</h3>
      <label class="f" style="display:flex;align-items:center;gap:8px;max-width:260px">
        <input type="checkbox" v-model="onlyMissing" style="width:auto" />
        <span style="color:var(--ink)">只看待补的题（{{ batchMissing.length }}）</span>
      </label>
      <p v-if="!shownItems.length" class="muted">这份卷子的答案已经齐了。</p>

      <div v-for="it in shownItems" :key="it.source_id"
           style="padding:8px 0;border-bottom:1px solid var(--line)">
        <div class="q-meta">
          <b>{{ it.question_no ? '第 ' + it.question_no + ' 题' : '（无题号）' }}</b>
          <span class="chip">{{ it.q_type || '—' }}</span>
          <span class="chip" :class="it.answer_status === 'present' ? 'ok' : 'bad'">
            {{ ANSWER_STATUS_LABEL[it.answer_status] || it.answer_status }}
          </span>
          <span v-if="it.difficulty" class="chip">难度 {{ it.difficulty }}</span>
        </div>
        <div class="stemprev" v-html="itemView[it.source_id].stem"></div>
        <div v-if="itemView[it.source_id].options.length" class="q-opts">
          <span v-for="(o, i) in itemView[it.source_id].options" :key="i" class="q-opt">
            <b>{{ o.label }}</b><span v-html="o.html"></span>
          </span>
        </div>

        <div v-if="it.answer" class="q-answer" style="margin:4px 0">
          <span class="cap">当前答案</span>{{ stripMath(it.answer).slice(0, 120) }}
        </div>

        <div v-if="!answerDrafts[it.source_id]" class="btnrow">
          <button @click="editAnswer(it)">{{ it.answer ? '修改答案' : '补答案' }}</button>
          <label class="btn-like">
            上传答案图
            <input type="file" accept="image/*" style="display:none"
                   @change="uploadAnswerImage(it, $event)" />
          </label>
          <a v-if="it.question_id" :href="`#/questions`" class="muted">在题库中查看完整题面</a>
        </div>

        <div v-else style="margin-top:6px">
          <label class="f"><span>答案（公式用 $...$ 定界）</span>
            <textarea v-model="answerDrafts[it.source_id].answer" rows="3"></textarea>
          </label>
          <label class="f" style="max-width:280px"><span>答案来源</span>
            <select v-model="answerDrafts[it.source_id].answer_status">
              <option value="present">人工确认（有答案）</option>
              <option value="ai_draft">AI 生成（卷面标注待核）</option>
            </select>
          </label>
          <div class="btnrow">
            <button class="primary" @click="saveAnswer(it)">保存答案</button>
            <button @click="delete answerDrafts[it.source_id]">取消</button>
          </div>
        </div>
      </div>
    </div>
  </template>

  <p v-if="tab === 'draft' && !drafts.length" class="muted">没有待确认的题目。</p>
  <p v-if="tab === 'formula' && !formulaMissing.length" class="muted">
    没有带待补公式的题目。
  </p>
  <p v-if="tab === 'suspect' && !suspects.length" class="muted">没有疑似超纲的题目。</p>
  <p v-if="tab === 'pending' && !pendingScope.length" class="muted">没有无纲可判的题目。</p>

  <template v-if="tab === 'pending' && pendingScope.length">
    <div class="warnbox" style="margin-bottom:10px">
      这些题的知识点<b>没有任何教材纲可对照</b>（例如课本目录尚未拆解，或知识点写法
      在纲里找不到）。它们此前既不判「纲内」也不判「超纲」，<b>默默进不了组卷池</b>，
      在界面里看不到。补上对应课本的纲，或在下面把知识点改成纲内的写法，它们就能进池。
    </div>
  </template>

  <template v-if="tab === 'formula' && formulaMissing.length">
    <div class="warnbox" style="margin-bottom:10px">
      这些题里有<b>转换失败的公式</b>，已就地标成「〔公式待补〕」，其余内容都正常。
      拆 OLE 公式时个别结构（如向量箭头）会转坏，当时只把坏掉的那几条标出来，
      同一份卷子的其他公式照常转换——所以每份卷子可能只有一两处要补。
      点某题的「编辑」把占位符替换成正确公式即可，不必整题重拆。
    </div>
  </template>

  <template v-if="tab === 'suspect' && suspects.length">
    <div class="warnbox" style="margin-bottom:10px">
      题目引用了<b>本学期之前</b>学过的知识点时，现在会判为「在纲内」（视为复习/综合题），
      不再需要逐条放行。这一栏里可能还留着按旧判据判出来的题——
      点下面的按钮用当前判据重新对一遍。
    </div>
    <div class="btnrow" style="margin-bottom:12px">
      <button class="primary" :disabled="rescoping" @click="rescope()">
        {{ rescoping ? '重判中…' : `重新对纲（${counts.suspect} 道）` }}
      </button>
    </div>
  </template>

  <template v-if="tab === 'draft'">
    <QuestionCard v-for="q in drafts" :key="q.id" :q="q" :qtypes="qtypes" @changed="load" />
  </template>
  <template v-else-if="tab === 'formula'">
    <QuestionCard v-for="q in formulaMissing" :key="q.id" :q="q" :qtypes="qtypes" @changed="load" />
  </template>
  <template v-else-if="tab === 'suspect'">
    <QuestionCard v-for="q in suspects" :key="q.id" :q="q" :qtypes="qtypes" @changed="load" />
  </template>
  <template v-else-if="tab === 'pending'">
    <QuestionCard v-for="q in pendingScope" :key="q.id" :q="q" :qtypes="qtypes" @changed="load" />
  </template>
</template>

<style scoped>
.stemprev {
  margin: 4px 0;
  line-height: 1.85;
}
.stemprev :deep(.qimg-inline) {
  display: inline-block;
  vertical-align: middle;
  margin: 4px 6px;
}
.stemprev :deep(.qimg-inline img) {
  max-width: 180px;
  max-height: 130px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.q-opts {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 20px;
  margin: 4px 0 6px;
}
.q-opt {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.q-opt :deep(.qimg-inline img) {
  max-width: 150px;
  max-height: 110px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.bar {
  height: 6px;
  background: #e8eef6;
  border-radius: 3px;
  overflow: hidden;
  margin: 4px 0 2px;
}
.bar > i {
  display: block;
  height: 100%;
  background: #4a90d9;
  transition: width 0.25s;
}
</style>
