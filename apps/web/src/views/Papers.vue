<script setup>
import { onMounted, ref } from 'vue'
import { api, rangeText } from '../api.js'

/**
 * 组卷历史：出过的每一份卷子的记录。
 *
 * 叫「历史」而不是「试卷」，是为了说清它的定位——这里不做编辑，
 * 只是回看与导出。卷面内容在生成时就固化成快照了（题库后续修改不影响
 * 已出的卷），所以这里能做的只有下载、重打、换单题、删除。
 */
const papers = ref([])
const err = ref('')

async function load() {
  try { papers.value = await api.get('/api/papers') } catch (e) { err.value = e.message }
}
async function remove(id) {
  if (!confirm('删除这份试卷记录？已导出的 PDF 不受影响。')) return
  try { await api.del(`/api/papers/${id}`); load() } catch (e) { err.value = e.message }
}

function rangeLabel(p) {
  const seqs = p.unit_seqs && p.unit_seqs.length
    ? p.unit_seqs
    : (p.unit_from && p.unit_to ? [p.unit_from, p.unit_to] : [])
  return rangeText(seqs, p.grade >= 7 ? '章' : '单元') || '全册'
}

function diffLabel(p) {
  if (p.difficulty_min == null || p.difficulty_max == null) return '不限'
  return p.difficulty_min === p.difficulty_max
    ? String(p.difficulty_min)
    : `${p.difficulty_min}–${p.difficulty_max}`
}

onMounted(load)
</script>

<template>
  <h2>组卷历史</h2>
  <div v-if="err" class="errbox">{{ err }}</div>
  <div class="card">
    <p v-if="!papers.length" class="muted">还没有出过卷子，去<a href="#/compose"> 组卷 </a>生成第一份。</p>
    <table v-else class="table">
      <tr>
        <th>卷名</th><th>范围</th><th>难度</th><th>题数</th>
        <th>总分</th><th>限时</th><th>操作</th>
      </tr>
      <tr v-for="p in papers" :key="p.id">
        <td><router-link :to="`/papers/${p.id}`">{{ p.title }}</router-link></td>
        <td class="muted">{{ rangeLabel(p) }}</td>
        <td class="muted">{{ diffLabel(p) }}</td>
        <td>{{ p.question_count }}</td>
        <td>{{ p.total_score }}</td>
        <td>{{ p.duration_minutes }} 分钟</td>
        <td class="btnrow">
          <a :href="`/api/papers/${p.id}/export`"><button>下载 PDF</button></a>
          <a :href="`/api/papers/${p.id}/view`" target="_blank"><button>打印视图</button></a>
          <button class="danger" @click="remove(p.id)">删除</button>
        </td>
      </tr>
    </table>
  </div>
</template>
