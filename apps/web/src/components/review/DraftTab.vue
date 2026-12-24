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
const drafts = ref([])

async function load() {
  try {
    drafts.value = (await api.get('/api/questions?status=draft&page_size=200')).items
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
  <p v-if="!drafts.length" class="muted">没有待确认的题目。</p>
  <QuestionCard v-for="q in drafts" :key="q.id" :q="q" :qtypes="qtypes" @changed="changed" />
</template>
