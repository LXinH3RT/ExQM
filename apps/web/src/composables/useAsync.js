import { ref } from 'vue'

export function useAsync() {
  const err = ref('')
  const msg = ref('')
  const busy = ref(false)

  function clear() {
    err.value = ''
    msg.value = ''
  }

  function fail(e) {
    err.value = e && e.message ? String(e.message) : String(e || '')
  }

  async function run(fn, onError) {
    err.value = ''
    busy.value = true
    try {
      return await fn()
    } catch (e) {
      if (onError) onError(e)
      else fail(e)
      return undefined
    } finally {
      busy.value = false
    }
  }

  return { err, msg, busy, clear, fail, run }
}
