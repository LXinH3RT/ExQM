<script setup>
import { onMounted, ref } from 'vue'
import { useAsync } from '../composables/useAsync.js'
import { api, rangeText } from '../api.js'
import { confirmAction } from '../composables/useConfirm.js'

const papers = ref([])
const { err, fail } = useAsync()

async function load() {
  try { papers.value = await api.get('/api/papers') } catch (e) { fail(e) }
}
async function remove(id) {
  if (!confirmAction('删除这份试卷记录？已导出的 PDF 不受影响。')) return
  try { await api.del(`/api/papers/${id}`); load() } catch (e) { fail(e) }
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
