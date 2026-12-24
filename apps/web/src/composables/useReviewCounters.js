import { ref } from 'vue'
import { api } from '../api.js'

export function useReviewCounters() {
  const counts = ref({
    draft: 0,
    formula_missing: 0,
    suspect: 0,
    pending_scope: 0,
    review: 0,
    quarantined: 0,
  })

  async function refreshCounts() {
    counts.value = await api.get('/api/questions/counts')
  }

  return { counts, refreshCounts }
}
