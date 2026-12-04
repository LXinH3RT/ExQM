/**
 * 会话心跳：告诉服务端「页面还开着」。
 *
 * 服务端连续 120 秒收不到心跳就会退出自己（见 `apps/api/app/session.py`），
 * 这样用户关掉浏览器 GUI 之后不必再去任务管理器里杀进程——这是每次更新
 * 「重启才生效」能否走通的前提。
 *
 * ## 为什么用正向心跳，而不在关闭时发「我走了」
 *
 * 直觉的做法是在 `beforeunload` / `pagehide` 里发一个「再见」。问题是这些
 * 事件在单页应用里**区分不了「关闭」和「刷新 / 站内跳转」**，把前者当后者
 * 就是误杀；反过来标签页崩溃、断电、强制结束进程时它们根本不触发，又漏掉
 * 真正该退出的情况。
 *
 * 正向心跳没有这两个毛病：刷新和跳转之后页面仍在，几百毫秒内就重新打卡；
 * 关闭、崩溃、断电之后不再有心跳，服务自然超时退出。
 *
 * ## 窗口最小化 ≠ 页面关闭（macOS 上踩过）
 *
 * 早先的实现里 `ping()` 开头有一句「不可见就不打卡」：
 *
 *     if (stopped || document.visibilityState === 'hidden') return
 *
 * 在 macOS 上**最小化窗口也会变成 `hidden`**，于是心跳彻底停发；30 秒后
 * 服务退出，再点 Dock 里的窗口时页面已经连不上服务——从用户角度看就是
 * 「窗口自己弹出来了，但打不开」。而点 X 关闭走的是正常路径，反而没事。
 *
 * 所以 `ping()` **只看 `stopped`**，不看可见性。最小化、切到别的应用、
 * 被别的窗口盖住都算「还在用」。真正的「离开」由 `stop()` 表达，
 * 而它只在两种确定的情况下被调用：
 *
 *   - `pagehide` 且 `event.persisted === false`：页面真的被卸载了
 *     （关闭标签页、关闭窗口、导航离开）。`persisted === true` 是进了
 *     bfcache（往返缓存），页面之后还会回来，不能停。
 *   - 服务端明确说不监控（`watched: false`），此时没必要再打。
 */

/** 打卡间隔（毫秒）。用服务端返回的值覆盖，确保两边一致。 */
let interval = 5000
let timer = null
let stopped = false

async function ping() {
  // **不能在这里判断 document.visibilityState。** 窗口最小化也是 hidden，
  // 那会把「用户把窗口收进 Dock」当成「用户关掉了页面」。详见文件头。
  if (stopped) return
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

/**
 * 告诉服务端「页面要卸载了」。
 *
 * 服务端不会因此立刻退出——它只记一个时刻，5 秒内若有新的 ping 就撤销。
 * 这是「刷新」和「关闭」都能正确工作的关键：`pagehide` 区分不了这两者，
 * 但宽限期内有没有下一次打卡能区分。
 *
 * 用 `sendBeacon` 而不是 `fetch`：页面卸载时普通 fetch 会被取消。
 * 它发出的是 POST，同源页面会带上 `Origin` 头，能通过服务端的
 * 写请求校验（见 apps/api/app/security.py）。
 *
 * 失败不用管：发不出去说明页面本来就没关成（或服务已经不可达），
 * 这两种情况都不需要额外处理。
 */
function goodbye() {
  try {
    if (navigator.sendBeacon) {
      navigator.sendBeacon('/api/session/goodbye')
      return
    }
    // 极老的浏览器没有 sendBeacon：退化成 keepalive fetch。
    // keepalive 是专为「页面卸载后请求仍要完成」设计的标志。
    fetch('/api/session/goodbye', { method: 'POST', keepalive: true })
  } catch {
    // 忽略：见上面的说明
  }
}

/** 页面从 bfcache 里恢复时用：之前停掉的计时器要重新接上。 */
function resume() {
  if (!stopped) return
  stopped = false
  ping()
  restart()
}

export function startHeartbeat() {
  if (timer) return
  ping()          // 立刻打一次：别让服务在头 5 秒里以为没人
  restart()

  // 页面重新可见时补一次。后台标签页 / 最小化窗口的定时器会被浏览器
  // 降频（Chrome 对不可见页面可降到 1 分钟一次），用户切回来时可能刚好
  // 卡在「服务端快超时」的时点上。这次补打让判据立刻刷新。
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') ping()
  })

  // 页面被真正卸载时：发一个告别，并停止打卡。
  //
  // `persisted === true` 表示进了往返缓存（bfcache），不是真的离开：
  // 用户按「后退」会把页面原样拿回来，那时必须继续打卡，否则服务已经
  // 退出、页面也连不上了。用 pageshow 接回来。
  //
  // 为什么用 sendBeacon 而不是 fetch：页面卸载过程中普通 fetch 会被
  // 浏览器取消，请求发不出去。sendBeacon 由浏览器接管，页面关掉也能送达。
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
