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
const formulaMissing = ref([])

async function load() {
  try {
    formulaMissing.value = (await api.get(
      '/api/questions?formula_missing=true&page_size=200')).items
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
  <p v-if="!formulaMissing.length" class="muted">没有带待补公式的题目。</p>
  <template v-if="formulaMissing.length">
    <div class="warnbox" style="margin-bottom:10px">
      这些题里有<b>转换失败的公式</b>，已就地标成「〔公式待补〕」，其余内容都正常。
      拆 OLE 公式时个别结构（如向量箭头）会转坏，当时只把坏掉的那几条标出来，
      同一份卷子的其他公式照常转换——所以每份卷子可能只有一两处要补。
      点某题的「编辑」把占位符替换成正确公式即可，不必整题重拆。
    </div>
  </template>
  <QuestionCard v-for="q in formulaMissing" :key="q.id" :q="q" :qtypes="qtypes" @changed="changed" />
</template>
