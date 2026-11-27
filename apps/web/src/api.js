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

export const SCOPE_LABEL = {
  ok: '范围内', extension: '提优拓展', suspect: '疑似超纲', pending: '待对纲',
}

export const STATUS_LABEL = { confirmed: '已确认', draft: '待审核', rejected: '已驳回' }

export const ANSWER_STATUS_LABEL = {
  present: '有答案', missing: '待补答案', ai_draft: 'AI 草稿',
}

export const ROLE_LABEL = {
  textbook: '课本·纲', workbook: '教辅', paper_set: '试卷集',
  lecture: '讲义', self_made: '自编卷',
}

export const DOC_KIND_LABEL = {
  catalog: '目录级', paper: '试卷', workbook: '教辅', lecture: '讲义', answer: '答案',
}
