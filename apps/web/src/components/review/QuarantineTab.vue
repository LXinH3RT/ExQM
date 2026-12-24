<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../../api.js'
import { useAsync } from '../../composables/useAsync.js'

defineProps({
  qtypes: { type: Array, default: () => [] },
})
const emit = defineEmits(['changed'])
const { err, fail } = useAsync()
const quarantined = ref([])
const fixes = ref({})

async function load() {
  try {
    quarantined.value = await api.get('/api/answers/review?kind=bad_question')
  } catch (e) { fail(e) }
}

async function doResolve(item, action, body) {
  err.value = ''
  try {
    await api.post(`/api/answers/review/${item.id}/resolve?action=${action}`, body)
    delete fixes.value[item.id]
    await load()
    emit('changed')
  } catch (e) { fail(e) }
}

function editFix(item) {
  const inc = item.incoming || {}
  fixes.value[item.id] = {
    stem: inc.stem || '',
    q_type: inc.q_type || '',
    knowledge_points: (inc.knowledge_points || []).join('、'),
    options: (inc.options || []).join('\n'),
    question_no: inc.question_no || '',
  }
}

async function submitFix(item) {
  const f = { ...fixes.value[item.id] }
  f.knowledge_points = f.knowledge_points.split(/[、,，]/).map(s => s.trim()).filter(Boolean)
  f.options = f.options.split('\n').map(s => s.trim()).filter(Boolean)
  if (!f.options.length) delete f.options
  fixes.value[item.id] = f
  await doResolve(item, 'accept', { patch: f })
}

onMounted(load)
</script>

<template>
  <div v-if="err" class="errbox">{{ err }}</div>
  <p v-if="!quarantined.length" class="muted">没有未入库的题目。</p>
  <div v-for="it in quarantined" :key="it.id" class="card">
    <div class="q-meta">
      <span class="chip bad">未入库</span>
      <span v-if="it.question_no" class="chip">题号 {{ it.question_no }}</span>
      <span class="muted">{{ it.book_title }}</span>
    </div>
    <div class="warnbox" style="margin:8px 0">{{ it.note }}</div>

    <div v-if="!fixes[it.id]">
      <div style="margin:8px 0"><b>识别到的题面</b>：{{ it.incoming_stem || '（空）' }}</div>
      <div class="btnrow">
        <button class="primary" @click="editFix(it)">补全后入库</button>
        <button class="danger" @click="doResolve(it, 'reject')">丢弃这题</button>
      </div>
    </div>

    <div v-else>
      <label class="f"><span>题干（公式用 $...$ 定界）</span>
        <textarea v-model="fixes[it.id].stem" rows="3"></textarea>
      </label>
      <div class="grid cols2">
        <label class="f"><span>题型</span>
          <select v-model="fixes[it.id].q_type">
            <option value="">（请选择）</option>
            <option v-for="t in qtypes" :key="t" :value="t">{{ t }}</option>
          </select>
        </label>
        <label class="f"><span>题号（可空）</span>
          <input v-model="fixes[it.id].question_no" />
        </label>
      </div>
      <label class="f"><span>知识点（顿号分隔，必须与教材纲一致）</span>
        <input v-model="fixes[it.id].knowledge_points" />
      </label>
      <label class="f"><span>选项（一行一个，非选择题可留空）</span>
        <textarea v-model="fixes[it.id].options" rows="4"></textarea>
      </label>
      <div class="btnrow">
        <button class="primary" @click="submitFix(it)">保存并入库</button>
        <button @click="delete fixes[it.id]">取消</button>
      </div>
    </div>
  </div>
</template>
