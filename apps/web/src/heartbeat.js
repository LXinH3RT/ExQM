/**
 * 会话心跳：告诉服务端「页面还开着」。
 *
 * 服务端连续 30 秒收不到心跳就会退出自己（见 `apps/api/app/session.py`），
 * 这样用户关掉浏览器 GUI 之后不必再去任务管理器里杀进程——这是每次更新
 * 「重启才生效」能否走通的前提。
 *
 * ## 只用定时打卡，不监听 unload
 *
 * 直觉的做法是在 `beforeunload` 里发一个「我走了」。但那个事件区分不了
 * 「关闭标签页」和「刷新 / 站内跳转」，会把正在用的服务误关掉；而标签页
 * 崩溃、断电、强制结束进程时它根本不触发，又漏掉真正该退出的情况。
 *
 * 正向心跳没有这两个毛病：刷新和跳转之后页面仍在，几百毫秒内就重新打卡；
 * 关闭、崩溃、断电之后不再有心跳，服务自然超时退出。
 */

/** 打卡间隔（毫秒）。用服务端返回的值覆盖，确保两边一致。 */
let interval = 5000
let timer = null
let stopped = false

async function ping() {
  if (stopped || document.visibilityState === 'hidden') return
  try {
    const r = await fetch('/api/session/ping', {
      method: 'POST',
      // 心跳不该被任何中间层缓存，也不要带 body
      cache: 'no-store',
    })
    if (!r.ok) return
    const data = await r.json()
    // 服务端说不监控（开发直跑、跑测试、或用户设了 EXQM_KEEP_ALIVE），
    // 那就别再打了：白费请求，还会在日志里刷屏。
    if (data.watched === false) {
      stop()
      return
    }
    if (data.interval && data.interval * 1000 !== interval) {
      interval = data.interval * 1000
      restart()
    }
  } catch {
    // 服务端正在退出或暂时不可达：不处理，下一轮自然重试。
  }
}

function restart() {
  if (timer) clearInterval(timer)
  timer = setInterval(ping, interval)
}

export function startHeartbeat() {
  if (timer) return
  ping()          // 立刻打一次：别让服务在头 5 秒里以为没人
  restart()

  // 标签页重新可见时补一次。后台标签页的定时器会被浏览器降到 1 分钟
  // 一次，用户切回来时可能刚好卡在「服务端快超时」的时点上。
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') ping()
  })
}

export function stopHeartbeat() {
  stop()
}

function stop() {
  stopped = true
  if (timer) { clearInterval(timer); timer = null }
}
