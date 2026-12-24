<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../../api.js'
import { useAsync } from '../../composables/useAsync.js'
import QuestionCard from '../QuestionCard.vue'

defineProps({
  qtypes: { type: Array, default: () => [] },
  count: { type: Number, default: 0 },
})
const emit = defineEmits(['changed'])
const { err, msg, fail } = useAsync()
const suspects = ref([])
const rescoping = ref(false)

async function load() {
  try {
    suspects.value = (await api.get('/api/questions?scope_status=suspect&page_size=200')).items
  } catch (e) { fail(e) }
}

async function changed() {
  await load()
  emit('changed')
}

async function rescope() {
  err.value = ''
  msg.value = ''
  rescoping.value = true
  try {
    const r = await api.post('/api/questions/rescope', {})
    msg.value = r.changed
      ? `已重判 ${r.changed} 道（共检查 ${r.matched} 道），转回纲内的题目已从这一栏移走。`
      : `检查了 ${r.matched} 道，没有需要改判的题。`
    await load()
    emit('changed')
  } catch (e) { fail(e) }
  finally { rescoping.value = false }
}

onMounted(load)
</script>

<template>
  <div v-if="err" class="errbox">{{ err }}</div>
  <div v-if="msg" class="warnbox" style="background:#e7f7ec;border-color:#9bdcb0;color:#116632">{{ msg }}</div>
  <p v-if="!suspects.length" class="muted">没有疑似超纲的题目。</p>
  <template v-if="suspects.length">
    <div class="warnbox" style="margin-bottom:10px">
      题目引用了<b>本学期之前</b>学过的知识点时，现在会判为「在纲内」（视为复习/综合题），
      不再需要逐条放行。这一栏里可能还留着按旧判据判出来的题——
      点下面的按钮用当前判据重新对一遍。
    </div>
    <div class="btnrow" style="margin-bottom:12px">
      <button class="primary" :disabled="rescoping" @click="rescope()">
        {{ rescoping ? '重判中…' : `重新对纲（${count} 道）` }}
      </button>
    </div>
  </template>
  <QuestionCard v-for="q in suspects" :key="q.id" :q="q" :qtypes="qtypes" @changed="changed" />
</template>
