<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, ANSWER_STATUS_LABEL } from '../api.js'

const batches = ref([])
const selectedBatch = ref('')
const batchDetail = ref(null)
const rawText = ref('')
const parsing = ref(false)
const err = ref('')
const result = ref(null)
const staged = ref([])

async function loadBatches() {
  batches.value = await api.get('/api/books/batches')
  if (!selectedBatch.value && batches.value.length) {
    const paper = batches.value.find((b) => b.doc_kind === 'paper')
    selectedBatch.value = paper ? paper.id : batches.value[0].id
  }
  await loadBatchDetail()
}

async function loadBatchDetail() {
  batchDetail.value = null
  if (!selectedBatch.value) return
  batchDetail.value = await api.get(`/api/books/batches/${selectedBatch.value}/questions`)
}

async function loadStaging() {
  staged.value = await api.get('/api/answers/staging')
}

async function parseOnly() {
  err.value = ''; result.value = null; parsing.value = true
  try {
    result.value = await api.post('/api/answers/parse', {
      text: rawText.value,
      batch_id: Number(selectedBatch.value) || null,
    })
  } catch (e) { err.value = e.message }
  parsing.value = false
}

async function applyAll() {
  err.value = ''; parsing.value = true
  try {
    const out = await api.post('/api/answers/parse-apply', {
      text: rawText.value,
      batch_id: Number(selectedBatch.value) || null,
    })
    result.value = { applied: out.applied, staged: out.staged, mode: 'applied' }
    await loadBatchDetail()
    await loadStaging()
  } catch (e) { err.value = e.message }
  parsing.value = false
}

async function rematch() {
  try {
    await api.post('/api/answers/staging/rematch')
    await loadStaging()
    await loadBatchDetail()
  } catch (e) { err.value = e.message }
}

const missingInBatch = computed(() => {
  if (!batchDetail.value) return []
  return batchDetail.value.items.filter((i) => i.answer_status !== 'present')
})

onMounted(async () => { await loadBatches(); await loadStaging() })
</script>

<template>
  <h2>补答案</h2>

  <div class="card">
    <h3>① 选择要补答案的文档</h3>
    <div class="grid cols2">
      <label class="f"><span>导入批次（按源文件）</span>
        <select v-model="selectedBatch" @change="loadBatchDetail">
          <option value="">—</option>
          <option v-for="b in batches" :key="b.id" :value="b.id">
            {{ b.book_title }}{{ b.source_file ? ' · ' + b.source_file : '' }}（{{ b.question_count }} 题）
          </option>
        </select>
      </label>
      <div class="f" v-if="batchDetail">
        <span>本批状态</span>
        <div class="muted">
          共 {{ batchDetail.items.length }} 题，
          待补 {{ missingInBatch.length }} 题
          <template v-if="batchDetail.batch.doc_date"> · 期次 {{ batchDetail.batch.doc_date }}</template>
        </div>
      </div>
    </div>
    <div v-if="batchDetail" class="muted" style="max-height:160px;overflow:auto;margin-top:8px">
      <div v-for="it in batchDetail.items" :key="it.source_id" style="padding:2px 0">
        <b>{{ it.question_no || '（无题号）' }}</b>
        <span :class="it.answer_status === 'present' ? 'ok' : 'bad'" class="chip">
          {{ ANSWER_STATUS_LABEL[it.answer_status] }}
        </span>
        <span class="muted">{{ (it.stem || '').slice(0, 48) }}</span>
      </div>
    </div>
  </div>

  <div class="card">
    <h3>② 粘贴答案清单</h3>
    <p class="muted" style="margin-top:0">
      支持「1.B 2.C 3.D」「1．A」换行写法、区间「1-5 BACDA」、「3. 解：…」解答文本。
      只有题号能精确匹配的会自动落库；其余进入下方暂存区，不会丢弃。
    </p>
    <textarea v-model="rawText" rows="8" style="width:100%"
              placeholder="1.B&#10;2.C&#10;3. 解：原式=2ab，代入得 -2"></textarea>
    <div class="btnrow">
      <button @click="parseOnly" :disabled="parsing || !rawText.trim()">先预览匹配</button>
      <button class="primary" @click="applyAll" :disabled="parsing || !rawText.trim()">应用（仅精确匹配）</button>
    </div>
    <div v-if="err" class="errbox">{{ err }}</div>
  </div>

  <div class="card" v-if="result">
    <h3>匹配结果</h3>
    <template v-if="result.items">
      <div v-for="it in result.items" :key="it.question_no + it.raw" style="padding:4px 0;border-bottom:1px solid #f1f5f9">
        <span class="chip" :class="it.matched ? 'ok' : 'bad'">
          {{ it.matched ? '自动匹配' : '需确认' }}
        </span>
        <b>{{ it.question_no || '（无题号）' }}</b>
        <span class="muted">→ {{ it.answer }}</span>
        <div v-if="it.candidates && it.candidates.length" class="muted" style="font-size:12px">
          候选：{{ it.candidates[0].stem }}（{{ it.candidates[0].level }}，{{ it.candidates[0].confidence }}）
        </div>
      </div>
    </template>
    <template v-else>
      <div class="muted">已写入 {{ (result.applied || []).length }} 条，暂存 {{ (result.staged || []).length }} 条</div>
    </template>
  </div>

  <div class="card" v-if="staged.length">
    <h3>待匹配暂存区（{{ staged.length }}）</h3>
    <div class="btnrow"><button @click="rematch">重新匹配</button></div>
    <div v-for="s in staged" :key="s.id" style="padding:4px 0;border-bottom:1px solid #f1f5f9">
      <b>{{ s.question_no || '（无题号）' }}</b>
      <span class="muted">：{{ s.answer }}</span>
      <span class="warnbox" style="display:inline-block;margin-left:8px;padding:0 6px">{{ s.reason }}</span>
    </div>
  </div>
</template>
