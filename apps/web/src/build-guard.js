import { ref } from 'vue'


const MISMATCH_KEY = 'exqm.build.mismatch'

export const staleBuild = ref(false)

function ownBuild() {
  return typeof __EXQM_BUILD__ === 'string' ? __EXQM_BUILD__ : ''
}

function safeGet(key) {
  try { return sessionStorage.getItem(key) } catch { return null }
}

function safeSet(key, value) {
  try { sessionStorage.setItem(key, value) } catch {  }
}

function safeRemove(key) {
  try { sessionStorage.removeItem(key) } catch {  }
}

export async function checkBuild() {
  if (import.meta.env.DEV) return

  const mine = ownBuild()
  if (!mine) return

  let front = ''
  try {
    const r = await fetch('/api/version', { cache: 'no-store' })
    front = (await r.json()).front_build || ''
  } catch {
    return
  }
  if (!front) return

  if (front === mine) { safeRemove(MISMATCH_KEY); return }

  if (safeGet(MISMATCH_KEY) === front) {
    staleBuild.value = true
    return
  }
  safeSet(MISMATCH_KEY, front)

  const url = new URL(location.href)
  url.searchParams.set('b', front)
  location.replace(url.toString())
}
