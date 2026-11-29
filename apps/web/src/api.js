async function req(method, url, body, isForm = false) {
  const opts = { method, headers: {} }
  if (body !== undefined) {
    if (isForm) {
      opts.body = body
    } else {
      opts.headers['Content-Type'] = 'application/json'
      opts.body = JSON.stringify(body)
    }
  }
  const resp = await fetch(url, opts)
  const text = await resp.text()
  let data = null
  try { data = text ? JSON.parse(text) : null } catch { data = text }
  if (!resp.ok) {
    const detail = data && data.detail ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)) : resp.statusText
    throw new Error(detail)
  }
  return data
}

export const api = {
  get: (u) => req('GET', u),
  post: (u, b) => req('POST', u, b),
  postForm: (u, fd) => req('POST', u, fd, true),
  patch: (u, b) => req('PATCH', u, b),
  put: (u, b) => req('PUT', u, b),
  del: (u) => req('DELETE', u),
}

export const DIFF_LABEL = {
  1: '很容易', 2: '较容易', 3: '中等', 4: '较难', 5: '很难',
}

export const QTYPE_LABEL = {
 单选题: '单选题', 多选题: '多选题', 填空题: '填空题', 解答题: '解答题',
}

export const SCOPE_LABEL = {
  ok: '范围内', extension: '提优拓展', suspect: '疑似超纲', pending: '待对纲',
}

export const STATUS_LABEL = { confirmed: '已确认', draft: '待审核', rejected: '已驳回' }

export const ANSWER_STATUS_LABEL = {
  present: '有答案', missing: '待补答案', ai_draft: 'AI 草稿',
}

export const ROLE_LABEL = {
  textbook: '教材（纲）', paper: '试卷', misc: '散题',
  // 旧值：库里若还有未归一的数据，仍能正确显示
  paper_set: '试卷', self_made: '试卷', workbook: '散题', lecture: '散题',
}

export const DOC_KIND_LABEL = {
  catalog: '纲', paper: '试卷', misc: '散题', answer: '答案册',
  workbook: '散题', lecture: '散题',
}

/** 把章号列表压成人类可读的短串：`第13、15~17章`。 */
export function rangeText(seqs, unitWord = '章') {
  const arr = [...new Set((seqs || []).filter((n) => Number.isFinite(Number(n))))]
    .map(Number).sort((a, b) => a - b)
  if (!arr.length) return ''
  const runs = []
  let start = arr[0], prev = arr[0]
  for (const s of arr.slice(1)) {
    if (s === prev + 1) { prev = s; continue }
    runs.push([start, prev]); start = prev = s
  }
  runs.push([start, prev])
  return runs.map(([a, b]) => (a === b ? `第${a}${unitWord}` : `第${a}~${b}${unitWord}`)).join('、')
}
