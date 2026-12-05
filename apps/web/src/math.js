import katex from 'katex'
import DOMPurify from 'dompurify'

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

function hasPurifier() {
  return typeof DOMPurify?.sanitize === 'function'
}

function ensureHook() {
  if (hookInstalled) return
  hookInstalled = true
  if (typeof DOMPurify?.addHook !== 'function') return
  DOMPurify.addHook('uponSanitizeAttribute', (node, data) => {
    if (data.attrName === 'style') {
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
  if (!hasPurifier()) return String(html)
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

export function renderMathText(text) {
  if (!text) return ''
  const src = String(text)
  let out = ''
  let last = 0
  let m
  DELIMITER.lastIndex = 0
  const plain = (s) => escapeHtml(s).replace(/\n/g, '<br>')
  while ((m = DELIMITER.exec(src))) {
    if (m.index > last) out += plain(src.slice(last, m.index))
    const display = m[1] != null
    const latex = m[1] ?? m[2] ?? ''
    out += renderFormula(latex, display)
    last = m.index + m[0].length
  }
  if (last < src.length) out += plain(src.slice(last))
  return out
}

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

export function renderQuestion(q) {
  if (!q) return { stem: '', options: [] }
  const images = (q.images || []).filter((i) => i && i.path)
  let cursor = 0

  const tag = (img) => `<span class="qimg-inline">` +
    `<img src="/api/images/${encodeURI(String(img.path).replace(/\\/g, '/').replace(/^\//, ''))}" alt="题图" />` +
    `</span>`

  const fill = (html) => {
    if (!images.length || !html.includes('[图]')) return html
    const parts = html.split('[图]')
    let out = ''
    for (let i = 0; i < parts.length; i += 1) {
      out += parts[i]
      if (i < parts.length - 1 && cursor < images.length) {
        out += tag(images[cursor])
        cursor += 1
      }
    }
    return out
  }

  let stem = stemToHtml(q)
  const richStem = !!(q.stem_html && q.stem_html.trim())
  if (!richStem) stem = fill(stem)

  const options = []
  if (!richStem) {
    for (let i = 0; i < (q.options || []).length; i += 1) {
      const raw = String(q.options[i] ?? '')
      const label = i < 26 ? `${String.fromCharCode(65 + i)}．` : ''
      options.push({ label, html: sanitizeHtml(fill(renderMathText(raw))) })
    }
  }

  for (; cursor < images.length; cursor += 1) stem += tag(images[cursor])

  return { stem: sanitizeHtml(stem), options }
}

export function plainText(html) {
  if (!html) return ''
  return String(html).replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim()
}

const TEX_SYMBOLS = {
  triangle: '△', angle: '∠', perp: '⊥', parallel: '∥', circ: '°',
  cong: '≌', sim: '∽', leq: '≤', le: '≤', geq: '≥', ge: '≥',
  neq: '≠', ne: '≠', approx: '≈', cdot: '·', times: '×', div: '÷',
  pm: '±', infty: '∞', ea: '∈', in: '∈', cup: '∪', cap: '∩',
  Rightarrow: '⇒', Leftrightarrow: '⇔', to: '→', because: '∵',
  therefore: '∴', sqrt: '√', pi: 'π', alpha: 'α', beta: 'β', theta: 'θ',
  omega: 'ω', Delta: 'Δ', sum: '∑', int: '∫', odot: '⊙',
}

export function stripMath(text) {
  if (!text) return ''
  let s = String(text).replace(/<[^>]+>/g, '')
  s = s.replace(/\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$/g, (_m, a, b) => {
    let tex = (a ?? b ?? '').trim()
    tex = tex
      .replace(/\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}/g, '($1)/($2)')
      .replace(/\\sqrt\s*\{([^{}]*)\}/g, '√($1)')
      .replace(/\^\s*\{?\s*\\circ\s*\}?/g, '°');
    const names = Object.keys(TEX_SYMBOLS).sort((x, y) => y.length - x.length)
    for (const n of names) {
      tex = tex.replace(new RegExp(`\\\\${n}(?![a-zA-Z])\\s*`, 'g'), TEX_SYMBOLS[n])
    }
    tex = tex
      .replace(/\\[a-zA-Z]+\s*/g, '')
      .replace(/[{}^_]/g, '')
      .replace(/\s+/g, ' ')
      .trim()
    return ' ' + tex + ' '
  })
  s = s.replace(/\[图\]/g, '〔图〕')
  return s.replace(/\s+/g, ' ').trim()
}
