// 题目内容的格式化工具。
// 公式渲染：优先用服务端已渲染的 stem_html（KaTeX 输出，DOMPurify 二次清洗）；
// 没有 stem_html 时按纯文本里的 $...$ / $$...$$ 定界符现场渲染。
import katex from 'katex'
import DOMPurify from 'dompurify'

// 服务端 bleach 白名单的镜像。两侧必须保持一致，否则会出现
// 「服务端放行、前端清除」的静默丢标签。
const ALLOWED_TAGS = [
  'p', 'br', 'div', 'span', 'b', 'i', 'strong', 'em', 'u', 's', 'sub', 'sup',
  'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tr', 'td', 'th', 'img', 'hr',
  'kbd', 'math', 'semantics', 'annotation', 'mtext',
  'mrow', 'mi', 'mn', 'mo', 'mfrac', 'msup', 'msub', 'msqrt', 'mroot',
  'msubsup', 'munder', 'mover', 'munderover', 'mspace', 'mtable', 'mtr',
  'mtd', 'mstyle', 'mpadded', 'mphantom', 'menclose', 'mmultiscripts',
  'svg', 'path', 'g', 'line', 'rect', 'circle', 'defs', 'use',
]

const ALLOWED_ATTR = [
  'class', 'style', 'alt', 'src', 'width', 'height', 'xmlns', 'display',
  'encoding', 'viewbox', 'preserveaspectratio', 'd', 'fill', 'stroke',
  'stroke-width', 'x', 'y', 'x1', 'y1', 'x2', 'y2', 'aria-hidden',
]

let hookInstalled = false

/** 安装一次性的 DOMPurify 钩子：过滤 style 中的注入面与非法图片地址。 */
function ensureHook() {
  if (hookInstalled) return
  hookInstalled = true

  DOMPurify.addHook('uponSanitizeAttribute', (node, data) => {
    if (data.attrName === 'style') {
      // 只放行几何属性，杜绝 url()/expression() 注入
      const value = String(data.attrValue || '')
      if (/url\s*\(|expression\s*\(|@import/i.test(value)) {
        data.keepAttr = false
      }
    }
    if (data.attrName === 'src') {
      const v = String(data.attrValue || '').trim()
      const ok = /^data:image\/(png|jpe?g|gif|webp);base64,/i.test(v) ||
        v.startsWith('/api/images/') ||
        /^https?:\/\//i.test(v)
      if (!ok) data.keepAttr = false
    }
  })
}

export function sanitizeHtml(html) {
  if (!html) return ''
  ensureHook()
  return DOMPurify.sanitize(html, {
    ALLOWED_TAGS,
    ALLOWED_ATTR,
    ALLOW_DATA_ATTR: false,
    FORBID_TAGS: ['script', 'style', 'iframe', 'object', 'embed', 'form', 'input'],
    FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover'],
  })
}

const DELIMITER = /\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$/g

function renderFormula(latex, display) {
  try {
    return katex.renderToString(latex.trim(), {
      displayMode: display,
      throwOnError: false,
      strict: 'ignore',
      output: 'html',
    })
  } catch {
    return escapeHtml(latex)
  }
}

export function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ))
}

/** 把带 $ 定界符的纯文本渲染成 HTML（未清洗，调用方负责 sanitize）。 */
export function renderMathText(text) {
  if (!text) return ''
  const src = String(text)
  let out = ''
  let last = 0
  let m
  DELIMITER.lastIndex = 0
  while ((m = DELIMITER.exec(src))) {
    if (m.index > last) out += escapeHtml(src.slice(last, m.index))
    const display = m[1] != null
    const latex = m[1] ?? m[2] ?? ''
    out += renderFormula(latex, display)
    last = m.index + m[0].length
  }
  if (last < src.length) out += escapeHtml(src.slice(last))
  return out.replace(/\n/g, '<br>')
}

/**
 * 题目题干的最终 HTML。
 * @param {{stem?: string, stem_html?: string|null}} q
 * @returns {string} 已清洗、可安全用于 v-html
 */
export function stemToHtml(q) {
  if (!q) return ''
  if (q.stem_html && q.stem_html.trim()) {
    return sanitizeHtml(q.stem_html)
  }
  return sanitizeHtml(renderMathText(q.stem || ''))
}

export function answerToHtml(text) {
  if (!text) return ''
  return sanitizeHtml(renderMathText(text))
}

/** 去除 HTML 标签，用于列表摘要。 */
export function plainText(html) {
  if (!html) return ''
  return String(html).replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim()
}
