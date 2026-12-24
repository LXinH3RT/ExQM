<script setup>
import { defineAsyncComponent, onMounted, ref } from 'vue'
import { api } from '../api.js'
import { useAsync } from '../composables/useAsync.js'
import { useReviewCounters } from '../composables/useReviewCounters.js'

const QuarantineTab = defineAsyncComponent(() => import('../components/review/QuarantineTab.vue'))
const ContentReviewTab = defineAsyncComponent(() => import('../components/review/ContentReviewTab.vue'))
const MissingAnswerTab = defineAsyncComponent(() => import('../components/review/MissingAnswerTab.vue'))
const DraftTab = defineAsyncComponent(() => import('../components/review/DraftTab.vue'))
const FormulaMissingTab = defineAsyncComponent(() => import('../components/review/FormulaMissingTab.vue'))
const SuspectTab = defineAsyncComponent(() => import('../components/review/SuspectTab.vue'))
const PendingTab = defineAsyncComponent(() => import('../components/review/PendingTab.vue'))

const tab = ref('quarantine')
const qtypes = ref([])
const stagedCount = ref(0)
const { err, fail } = useAsync()
const { counts, refreshCounts } = useReviewCounters()

async function refresh() {
  try { await refreshCounts() } catch (e) { fail(e) }
}

async function changed() {
  await refresh()
}

function onStaged(n) {
  stagedCount.value = n
}

onMounted(async () => {
  try { qtypes.value = await api.get('/api/qtypes') } catch (e) { fail(e) }
  await refresh()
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
      待补答案<span v-if="stagedCount">（暂存 {{ stagedCount }}）</span>
    </button>
    <button :class="{ primary: tab === 'review' }" @click="tab = 'review'">内容变更待复核（{{ counts.review }}）</button>
  </div>
  <div v-if="err" class="errbox">{{ err }}</div>

  <QuarantineTab v-if="tab === 'quarantine'" :qtypes="qtypes" @changed="changed" />
  <ContentReviewTab v-else-if="tab === 'review'" @changed="changed" />
  <MissingAnswerTab v-else-if="tab === 'missing'" @changed="changed" @staged="onStaged" />
  <DraftTab v-else-if="tab === 'draft'" :qtypes="qtypes" @changed="changed" />
  <FormulaMissingTab v-else-if="tab === 'formula'" :qtypes="qtypes" @changed="changed" />
  <SuspectTab v-else-if="tab === 'suspect'" :qtypes="qtypes" :count="counts.suspect" @changed="changed" />
  <PendingTab v-else-if="tab === 'pending'" :qtypes="qtypes" @changed="changed" />
</template>
