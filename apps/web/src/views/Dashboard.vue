<script setup>
import { onMounted, ref } from 'vue'
import { useAsync } from '../composables/useAsync.js'
import { api } from '../api.js'

const stats = ref(null)
const papers = ref([])
const { err, fail } = useAsync()

onMounted(async () => {
  try {
    stats.value = await api.get('/api/stats')
    papers.value = (await api.get('/api/papers')).slice(0, 5)
  } catch (e) { fail(e) }
})
</script>

<template>
  <h2>首页</h2>
  <div v-if="err" class="errbox">{{ err }}</div>
  <template v-if="stats">
    <div class="grid cols4">
      <div class="card stat"><div class="num">{{ stats.books }}</div><div class="label">书册（含 {{ stats.textbooks }} 本课本纲）</div></div>
      <div class="card stat"><div class="num">{{ stats.questions }}</div><div class="label">题目（已确认 {{ stats.confirmed_questions }}）</div></div>
      <div class="card stat"><div class="num">{{ stats.draft_questions }}</div><div class="label">待审核题目</div></div>
      <div class="card stat"><div class="num">{{ stats.missing_answer_questions || 0 }}</div><div class="label">待补答案</div></div>
    </div>
    <div class="grid cols4">
      <div class="card stat"><div class="num">{{ stats.suspect_questions }}</div><div class="label">疑似超纲（对纲校验）</div></div>
      <div class="card stat"><div class="num">{{ stats.ai_draft_questions || 0 }}</div><div class="label">AI 生成答案（可入卷，标注待核）</div></div>
      <div class="card stat"><div class="num">{{ stats.papers }}</div><div class="label">已出卷子（组卷历史）</div></div>
      <div class="card stat"><div class="num">{{ Object.keys(stats.by_type || {}).length }}</div><div class="label">题型种类（单选/多选/填空/解答）</div></div>
    </div>
    <div class="card">
      <h3>科目分布</h3>
      <span v-for="(n, s) in stats.by_subject" :key="s" class="chip brand">{{ s }}：{{ n }} 题</span>
      <h3>题型分布</h3>
      <span v-for="(n, t) in stats.by_type" :key="t" class="chip">{{ t }} {{ n }}</span>
    </div>
    <div class="card">
      <h3>最近组卷</h3>
      <p v-if="!papers.length" class="muted">还没有出过卷子，去<a href="#/compose"> 组卷 </a>生成第一份。</p>
      <table v-else class="table">
        <tr><th>标题</th><th>题数</th><th>总分</th><th>限时</th></tr>
        <tr v-for="p in papers" :key="p.id">
          <td><router-link :to="`/papers/${p.id}`">{{ p.title }}</router-link></td>
          <td>{{ p.question_count }}</td><td>{{ p.total_score }}</td><td>{{ p.duration_minutes }} 分钟</td>
        </tr>
      </table>
    </div>
  </template>
</template>
