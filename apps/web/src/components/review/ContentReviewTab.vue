<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../../api.js'
import { useAsync } from '../../composables/useAsync.js'

const emit = defineEmits(['changed'])
const { err, fail } = useAsync()
const reviewItems = ref([])

async function load() {
  try {
    reviewItems.value = await api.get('/api/answers/review')
  } catch (e) { fail(e) }
}

async function resolve(item, action) {
  err.value = ''
  try {
    await api.post(`/api/answers/review/${item.id}/resolve?action=${action}`)
    await load()
    emit('changed')
  } catch (e) { fail(e) }
}

onMounted(load)
</script>

<template>
  <div v-if="err" class="errbox">{{ err }}</div>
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
