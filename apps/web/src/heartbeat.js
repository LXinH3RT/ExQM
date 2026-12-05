let interval = 5000
let timer = null
let stopped = false

async function ping() {
  if (stopped) return
  try {
    const r = await fetch('/api/session/ping', {
      method: 'POST',
      cache: 'no-store',
    })
    if (!r.ok) return
    const data = await r.json()
    if (data.watched === false) {
      stop()
      return
    }
    if (data.interval && data.interval * 1000 !== interval) {
      interval = data.interval * 1000
      restart()
    }
  } catch {
  }
}

function restart() {
  if (timer) clearInterval(timer)
  timer = setInterval(ping, interval)
}

function goodbye() {
  try {
    if (navigator.sendBeacon) {
      navigator.sendBeacon('/api/session/goodbye')
      return
    }
    fetch('/api/session/goodbye', { method: 'POST', keepalive: true })
  } catch {
  }
}

function resume() {
  if (!stopped) return
  stopped = false
  ping()
  restart()
}

export function startHeartbeat() {
  if (timer) return
  ping()
  restart()

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') ping()
  })

  window.addEventListener('pagehide', (e) => {
    if (e.persisted) return
    goodbye()
    stop()
  })
  window.addEventListener('pageshow', (e) => {
    if (e.persisted) resume()
  })
}

export function stopHeartbeat() {
  stop()
}

function stop() {
  stopped = true
  if (timer) { clearInterval(timer); timer = null }
}
