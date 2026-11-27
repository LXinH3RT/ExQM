<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api.js'
import QuestionCard from '../components/QuestionCard.vue'

const qtypes = ref([])
const drafts = ref([])
const suspects = ref([])
const missing = ref([])
const reviewItems = ref([])
const tab = ref('draft')
const err = ref('')

async function load() {
  err.value = ''
  try {
    drafts.value = (await api.get('/api/questions?status=draft&page_size=200')).items
    suspects.value = (await api.get('/api/questions?scope_status=suspect&page_size=200')).items
    missing.value = (await api.get('/api/questions?answer_status=missing&page_size=200')).items
    reviewItems.value = await api.get('/api/answers/review')
  } catch (e) { err.value = e.message }
}

async function resolve(item, action) {
  err.value = ''
  try {
    await api.post(`/api/answers/review/${item.id}/resolve?action=${action}`)
    await load()
  } catch (e) { err.value = e.message }
}

onMounted(async () => {
  qtypes.value = await api.get('/api/qtypes')
  await load()
})
</script>

<template>
  <h2>待审核</h2>
  <div class="warnbox">
    拆解产物一律先进入这里，<b>确认后</b>才会进入组卷池。除逐题审核外，重导时触发的高风险修订
    （公式/图片内容变更、OCR 来源）会进入下方的「内容变更待复核」，必须人工裁决。
  </div>
  <div class="btnrow" style="margin-bottom:12px">
    <button :class="{ primary: tab === 'draft' }" @click="tab = 'draft'">待确认（{{ drafts.length }}）</button>
    <button :class="{ primary: tab === 'suspect' }" @click="tab = 'suspect'">疑似超纲（{{ suspects.length }}）</button>
    <button :class="{ primary: tab === 'missing' }" @click="tab = 'missing'">待补答案（{{ missing.length }}）</button>
    <button :class="{ primary: tab === 'review' }" @click="tab = 'review'">内容变更待复核（{{ reviewItems.length }}）</button>
  </div>
  <div v-if="err" class="errbox">{{ err }}</div>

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

  <p v-if="tab === 'draft' && !drafts.length" class="muted">没有待确认的题目。</p>
  <p v-if="tab === 'suspect' && !suspects.length" class="muted">没有疑似超纲的题目。</p>
  <p v-if="tab === 'missing' && !missing.length" class="muted">没有待补答案的题目。</p>

  <template v-if="tab === 'draft'">
    <QuestionCard v-for="q in drafts" :key="q.id" :q="q" :qtypes="qtypes" @changed="load" />
  </template>
  <template v-else-if="tab === 'suspect'">
    <QuestionCard v-for="q in suspects" :key="q.id" :q="q" :qtypes="qtypes" @changed="load" />
  </template>
  <template v-else-if="tab === 'missing'">
    <QuestionCard v-for="q in missing" :key="q.id" :q="q" :qtypes="qtypes" @changed="load" />
  </template>
</template>
