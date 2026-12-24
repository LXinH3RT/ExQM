<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../../api.js'
import { useAsync } from '../../composables/useAsync.js'
import QuestionCard from '../QuestionCard.vue'

defineProps({
  qtypes: { type: Array, default: () => [] },
})
const emit = defineEmits(['changed'])
const { err, fail } = useAsync()
const pendingScope = ref([])

async function load() {
  try {
    pendingScope.value = (await api.get(
      '/api/questions?scope_status=pending&page_size=200')).items
  } catch (e) { fail(e) }
}

async function changed() {
  await load()
  emit('changed')
}

onMounted(load)
</script>

<template>
  <div v-if="err" class="errbox">{{ err }}</div>
  <p v-if="!pendingScope.length" class="muted">没有无纲可判的题目。</p>
  <template v-if="pendingScope.length">
    <div class="warnbox" style="margin-bottom:10px">
      这些题的知识点<b>没有任何教材纲可对照</b>（例如课本目录尚未拆解，或知识点写法
      在纲里找不到）。它们此前既不判「纲内」也不判「超纲」，<b>默默进不了组卷池</b>，
      在界面里看不到。补上对应课本的纲，或在下面把知识点改成纲内的写法，它们就能进池。
    </div>
  </template>
  <QuestionCard v-for="q in pendingScope" :key="q.id" :q="q" :qtypes="qtypes" @changed="changed" />
</template>
