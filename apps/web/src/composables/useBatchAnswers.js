import { computed, ref, watch } from 'vue'
import { api } from '../api.js'
import { renderQuestion } from '../math.js'
import { useAsync } from './useAsync.js'

export function useBatchAnswers() {
  const { err, msg, busy: parsing, clear, fail } = useAsync()
  const batches = ref([])
  const selectedBatch = ref('')
  const batchDetail = ref(null)
  const rawText = ref('')
  const parseResult = ref(null)
  const staged = ref([])
  const answerDrafts = ref({})
  const onlyMissing = ref(true)

  function batchLabel(b) {
    const when = (b.doc_date || (b.imported_at || '').slice(0, 10) || '').trim()
    return when ? ' · ' + when : ''
  }

  async function loadBatchDetail() {
    batchDetail.value = null
    if (!selectedBatch.value) return
    try {
      batchDetail.value = await api.get(`/api/books/batches/${selectedBatch.value}/questions`)
    } catch (e) { fail(e) }
  }

  async function loadStaging() {
    try { staged.value = await api.get('/api/answers/staging') } catch { staged.value = [] }
  }

  async function load() {
    try {
      batches.value = await api.get('/api/books/batches')
      if (!selectedBatch.value && batches.value.length) {
        selectedBatch.value = (batches.value[0] || {}).id
      }
      await loadBatchDetail()
      await loadStaging()
    } catch (e) { fail(e) }
  }

  const batchMissing = computed(() => {
    if (!batchDetail.value) return []
    return batchDetail.value.items.filter((i) => i.answer_status !== 'present')
  })

  const shownItems = computed(() => {
    if (!batchDetail.value) return []
    return onlyMissing.value ? batchMissing.value : batchDetail.value.items
  })

  const itemView = computed(() => {
    const out = {}
    for (const it of shownItems.value) {
      out[it.source_id] = renderQuestion({
        stem: it.stem, options: it.options, images: it.images,
      })
    }
    return out
  })

  const batchProgress = computed(() => {
    const all = batchDetail.value?.items?.length || 0
    const done = all - batchMissing.value.length
    return all ? Math.round((done / all) * 100) : 0
  })

  async function parseOnly() {
    clear(); parseResult.value = null
    parsing.value = true
    try {
      parseResult.value = await api.post('/api/answers/parse', {
        text: rawText.value,
        batch_id: Number(selectedBatch.value) || null,
      })
    } catch (e) { fail(e) }
    parsing.value = false
  }

  async function applyAll() {
    clear()
    parsing.value = true
    try {
      const out = await api.post('/api/answers/parse-apply', {
        text: rawText.value,
        batch_id: Number(selectedBatch.value) || null,
      })
      parseResult.value = { applied: out.applied, staged: out.staged, mode: 'applied' }
      msg.value = `已写入 ${(out.applied || []).length} 条，暂存 ${(out.staged || []).length} 条`
      rawText.value = ''
      await loadBatchDetail()
      await loadStaging()
    } catch (e) { fail(e) }
    parsing.value = false
  }

  async function rematch() {
    clear()
    try {
      await api.post('/api/answers/staging/rematch')
      await loadStaging()
      await loadBatchDetail()
    } catch (e) { fail(e) }
  }

  function editAnswer(it) {
    answerDrafts.value[it.source_id] = {
      answer: it.answer || '',
      answer_status: 'present',
    }
  }

  async function saveAnswer(it) {
    const d = answerDrafts.value[it.source_id]
    if (!d || !d.answer.trim()) { err.value = '答案不能为空'; return }
    clear()
    try {
      await api.patch(`/api/questions/${it.question_id}`, {
        answer: d.answer,
        answer_status: d.answer_status || 'present',
      })
      delete answerDrafts.value[it.source_id]
      msg.value = `第 ${it.question_no || '?'} 题答案已保存`
      await loadBatchDetail()
    } catch (e) { fail(e) }
  }

  async function uploadAnswerImage(it, ev) {
    const file = ev.target.files?.[0]
    if (!file) { return }
    const dataUrl = await new Promise((resolve) => {
      const reader = new FileReader()
      reader.onload = () => resolve(reader.result)
      reader.readAsDataURL(file)
    })
    clear()
    try {
      await api.patch(`/api/questions/${it.question_id}`, {
        answer_image: dataUrl, answer_status: 'present',
      })
      await loadBatchDetail()
    } catch (e) { fail(e) }
    ev.target.value = ''
  }

  watch(() => selectedBatch.value, loadBatchDetail)

  return {
    err, msg, parsing, batches, selectedBatch, batchDetail, rawText,
    parseResult, staged, answerDrafts, onlyMissing,
    batchLabel, batchMissing, shownItems, itemView, batchProgress,
    load, parseOnly, applyAll, rematch, editAnswer, saveAnswer,
    uploadAnswerImage,
  }
}
