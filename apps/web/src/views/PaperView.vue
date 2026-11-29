<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { api, rangeText, DIFF_LABEL } from '../api.js'
import { renderQuestion, answerToHtml } from '../math.js'

const route = useRoute()
const paper = ref(null)
const err = ref('')
const showAns = ref({})
const shortage = ref(false)

/** 范围文案：优先用复选的章号列表，旧卷退回 from~to 区间。 */
const rangeLabel = computed(() => {
  const p = paper.value
  if (!p) return ''
  const word = p.grade >= 7 ? '章' : '单元'
  const seqs = (p.unit_seqs && p.unit_seqs.length)
    ? p.unit_seqs
    : (p.unit_from && p.unit_to ? [p.unit_from, p.unit_to] : [])
  return rangeText(seqs, word) || '全册'
})

const diffLabel = computed(() => {
  const p = paper.value
  if (!p) return ''
  if (p.difficulty_min == null || p.difficulty_max == null) return '不限难度'
  if (p.difficulty_min === 1 && p.difficulty_max === 5) return '不限难度'
  if (p.difficulty_min === p.difficulty_max) return `难度 ${DIFF_LABEL[p.difficulty_min]}`
  return `难度 ${DIFF_LABEL[p.difficulty_min]}~${DIFF_LABEL[p.difficulty_max]}`
})

const sections = computed(() => {
  if (!paper.value) return []
  const by = {}
  for (const it of paper.value.items) {
    (by[it.snapshot.q_type] ||= []).push(it)
  }
  return Object.entries(by).map(([t, items]) => ({ type: t, items }))
})
const scoreSum = computed(() => (paper.value ? paper.value.items.reduce((s, i) => s + i.score, 0) : 0))

/**
 * 卷中一题的渲染结果。
 *
 * 必须走 math.js 的 renderQuestion，不能直接输出 snapshot.stem：
 * 库里的 stem 是带 `$...$` 定界符的纯文本，`stem_html` 大多数为空
 * （只有 docx 拆解链路才产出 stem_html）。直接打印会看到
 * `\triangle ACB\cong ...` 这类原始 LaTeX，卷面完全不可用。
 * 同时它还会把 `[图]` 占位符换成真实题图，并给选项补 A/B/C/D 标号。
 *
 * 预计算成一张表：模板里每题要读三次（题干/选项/答案），
 * 直接调函数会让同一道题渲染三遍 KaTeX。
 */
const view = computed(() => {
  const out = {}
  for (const it of paper.value?.items || []) {
    const s = it.snapshot || {}
    const rq = renderQuestion({
      stem: s.stem, stem_html: s.stem_html, options: s.options, images: s.images,
    })
    const ans = (s.answer || '').trim()
    const status = s.answer_status || (ans ? 'present' : 'missing')
    const has = ans && (status === 'present' || status === 'ai_draft')
    out[it.id] = {
      ...rq,
      answerHtml: has ? answerToHtml(ans) : '略',
      hint: has ? (status === 'ai_draft' ? 'ai' : '') : 'missing',
      analysisHtml: s.analysis ? answerToHtml(s.analysis) : '',
    }
  }
  return out
})

async function replace(item) {
  err.value = ''
  try {
    await api.post(`/api/papers/${paper.value.id}/replace`, { paper_question_id: item.id })
    paper.value = await api.get(`/api/papers/${paper.value.id}`)
  } catch (e) { err.value = e.message }
}
function toggleAns(item) {
  showAns.value[item.id] = !showAns.value[item.id]
}

onMounted(async () => {
  try {
    paper.value = await api.get(`/api/papers/${route.params.id}`)
    // 生成时若配额不足，组卷页会带 ?shortage=1 过来。这里不弹 alert：
    // 卷子已经生成，提示要留在页面上让用户翻到就能看到。
    shortage.value = route.query.shortage === '1'
      || Boolean(paper.value.config?.shortage?.length)
  } catch (e) { err.value = e.message }
})
</script>

<template>
  <div v-if="err" class="errbox">{{ err }}</div>
  <template v-if="paper">
    <div class="btnrow" style="margin-bottom:12px">
      <a href="#/compose"><button>← 再组一卷</button></a>
      <a :href="`/api/papers/${paper.id}/export`"><button class="primary">下载 PDF（题目卷+答案卷）</button></a>
      <a :href="`/api/papers/${paper.id}/view`" target="_blank"><button>浏览器打印视图</button></a>
      <a href="#/papers"><button>← 组卷历史</button></a>
    </div>
    <div class="card">
      <h2 style="text-align:center">{{ paper.title }}</h2>
      <p class="muted" style="text-align:center">
        {{ paper.subject }} · 满分 {{ scoreSum }} 分 · 限时 {{ paper.duration_minutes }} 分钟
        · 范围：{{ rangeLabel }}
        · {{ diffLabel }}
        <span v-if="paper.include_extension"> · 含提优拓展</span>
      </p>
      <div v-if="paper.config && paper.config.shortage && paper.config.shortage.length" class="warnbox">
        配额不足提示：{{ paper.config.shortage.join('；') }}。可去题库补题，或在下面逐题替换。
      </div>
      <div class="btnrow" style="justify-content:center">
        <span>姓名：＿＿＿＿＿＿</span><span>班级：＿＿＿＿＿＿</span><span>评分：＿＿＿＿＿＿</span>
      </div>
    </div>

    <div v-for="sec in sections" :key="sec.type" class="card">
      <h3>{{ sec.type }}（共 {{ sec.items.length }} 题，{{ sec.items.reduce((s, i) => s + i.score, 0) }} 分）</h3>
      <div v-for="(it, idx) in sec.items" :key="it.id" style="margin-bottom:14px">
        <div class="paper-q">
          <span class="qno">{{ idx + 1 }}.</span>
          <div class="stem">
            <span v-html="view[it.id].stem"></span>
            <div v-if="view[it.id].options.length" class="q-opts">
              <span v-for="(o, i) in view[it.id].options" :key="i" class="q-opt">
                <b>{{ o.label }}</b><span v-html="o.html"></span>
              </span>
            </div>
          </div>
        </div>
        <div class="q-meta">
          <span class="chip">{{ it.score }} 分</span>
          <span v-if="it.snapshot.unit_name" class="chip">{{ it.snapshot.unit_name }}</span>
          <span v-for="kp in it.snapshot.knowledge_points" :key="kp" class="chip">{{ kp }}</span>
        </div>
        <div class="btnrow" style="margin-top:6px">
          <button @click="toggleAns(it)">看答案</button>
          <button @click="replace(it)">↻ 换一题</button>
        </div>
        <div v-if="showAns[it.id]" class="q-answer">
          <span class="cap">答案</span><span v-html="view[it.id].answerHtml"></span>
          <span v-if="view[it.id].hint === 'ai'" class="muted">（AI 生成，待核）</span>
          <template v-if="view[it.id].analysisHtml">
            <br /><span class="cap">解析</span><span v-html="view[it.id].analysisHtml"></span>
          </template>
        </div>
      </div>
    </div>
  </template>
</template>

<style scoped>
/* 与打印视图同构：题号与题面左右分栏，题面内公式由 KaTeX 排版 */
.paper-q {
  display: flex;
  gap: 6px;
  line-height: 1.95;
}
.paper-q .qno {
  flex: 0 0 auto;
  font-weight: 600;
}
.paper-q .stem {
  flex: 1 1 auto;
  word-break: break-word;
}
.q-opts {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 22px;
  margin: 4px 0 2px;
}
.q-opt {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.stem :deep(.qimg-inline) {
  display: inline-block;
  vertical-align: middle;
  margin: 4px 6px;
}
.stem :deep(.qimg-inline img) {
  max-width: 210px;
  max-height: 160px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
</style>
