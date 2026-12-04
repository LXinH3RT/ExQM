import { ref } from 'vue'

/**
 * 旧页面自愈。
 *
 * 更新只替换磁盘文件，浏览器里已经加载的 JS 还是旧的。用户看到的现象是
 * 「明明更新了，界面还是老样子」——1.1.1 的真机反馈就是这一条：资料库页
 * 没有上传入口、导入页还是旧的说明文字，而磁盘上的代码其实都是新的。
 *
 * 只靠「重启后重新打开」不够：把同一个 URL 交给已运行的浏览器实例时，
 * 浏览器可能只是切到那个标签页，不做任何网络请求（服务端日志里一条
 * `GET /` 都没有，就是这个证据）。所以让页面自己发现自己过期：
 *
 *   1. 取 `/api/version` 里的 `front_build`（服务端从 dist/build.json 读的）；
 *   2. 与自己编译期常量 `__EXQM_BUILD__` 比较；
 *   3. 不一致 → 换一个带查询串的 URL 重新导航（绕过可能被缓存的 HTML）。
 *
 * 必须防死循环：重新加载之后如果还是不一致（浏览器缓存异常、或磁盘上
 * 有两份产物），不能无限刷新——那会让页面疯狂闪烁。所以同一个目标指纹
 * 只自动重载一次，之后改为提示用户手动硬刷新。
 */

const MISMATCH_KEY = 'exqm.build.mismatch'

/** 自愈失败时置为 true，界面据此显示一条手动刷新提示。 */
export const staleBuild = ref(false)

/** 自己这份 JS 的指纹；源码直跑（没有经 vite 定义常量）时为空串。 */
function ownBuild() {
  return typeof __EXQM_BUILD__ === 'string' ? __EXQM_BUILD__ : ''
}

function safeGet(key) {
  try { return sessionStorage.getItem(key) } catch { return null }
}

function safeSet(key, value) {
  try { sessionStorage.setItem(key, value) } catch { /* 隐私模式可能禁用 */ }
}

function safeRemove(key) {
  try { sessionStorage.removeItem(key) } catch { /* 同上 */ }
}

export async function checkBuild() {
  // 开发服务器不参与：`pnpm dev` 跑的是源码，和磁盘上的 dist 本来就不是
  // 同一份东西，比对必然不一致，会把开发页面刷成死循环。
  if (import.meta.env.DEV) return

  const mine = ownBuild()
  if (!mine) return

  let front = ''
  try {
    const r = await fetch('/api/version', { cache: 'no-store' })
    front = (await r.json()).front_build || ''
  } catch {
    // 服务不可达时什么也不做：这时页面本来就不能用，刷新没有意义。
    return
  }
  if (!front) return                    // 旧版服务没有这个字段

  if (front === mine) { safeRemove(MISMATCH_KEY); return }

  if (safeGet(MISMATCH_KEY) === front) {
    // 已经为这个指纹重载过一次，还是不一致：不再自动刷新，交给用户。
    staleBuild.value = true
    return
  }
  safeSet(MISMATCH_KEY, front)

  // 加查询串而不是 location.reload()：reload 可能仍从缓存取回同一份 HTML。
  const url = new URL(location.href)
  url.searchParams.set('b', front)
  location.replace(url.toString())
}
