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

/** DOMPurify 在纯 Node 环境没有 DOM，此时退化为「原样返回」。 */
function hasPurifier() {
  return typeof DOMPurify?.sanitize === 'function'
}

/** 安装一次性的 DOMPurify 钩子：过滤 style 中的注入面与非法图片地址。 */
function ensureHook() {
  if (hookInstalled) return
  hookInstalled = true
  if (typeof DOMPurify?.addHook !== 'function') return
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
  // Node 环境（单元测试、未来的 SSR）没有 DOM。此时不清洗，直接返回：
  // 这条路径上的输入都是本地已生成的内容，而浏览器里始终会走 DOMPurify。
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

/**
 * 把带 $ 定界符的纯文本渲染成 HTML（未清洗，调用方负责 sanitize）。
 *
 * 换行必须在**纯文本片段**里就地转 `<br>`，绝不能对整段输出统一 replace：
 * KaTeX 的 SVG 输出里 `path d="..."` 属性内部含真实换行（`\sqrt`、`\overrightarrow`
 * 等都有，实测 `\sqrt{2}` 的输出含 11 个换行），它们是 SVG 路径的合法分隔符。
 * 一旦被替换成 `<br>`，就变成 `d="…l-2 23c-1 6-5 10<br>-11 10h-1L11…"`，
 * 浏览器报 `Expected number`，整个根号/箭头的图形缺失——而文字部分看起来正常，
 * 极难察觉。
 */
export function renderMathText(text) {
  if (!text) return ''
  const src = String(text)
  let out = ''
  let last = 0
  let m
  DELIMITER.lastIndex = 0
  // 纯文本片段：转义 + 换行转 <br>；公式片段：只交给 KaTeX，不碰其中的换行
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

/**
 * 题目卡片用的完整渲染：题干 + 选项，`[图]` 占位符按**共享游标**就地换图。
 *
 * 为什么必须共享游标：选择题的四个图形选项原本就写在 A/B/C/D 里
 * （`options: ['[图]','[图]','[图]','[图]']`），而 `[图]` 也可能出现在题干。
 * 若各片段独立从头取图，同一张图会被重复贴到每个选项上——`pdf_render`
 * 里踩过同一个坑（见 `_fill_placeholders` 的注释）。
 *
 * @param {{stem?: string, stem_html?: string|null, options?: string[], images?: Array}} q
 * @returns {{stem: string, options: Array<{label: string, html: string}>}}
 */
export function renderQuestion(q) {
  if (!q) return { stem: '', options: [] }
  const images = (q.images || []).filter((i) => i && i.path)
  let cursor = 0

  const tag = (img) => `<span class="qimg-inline">` +
    `<img src="/api/images/${encodeURI(String(img.path).replace(/\\/g, '/').replace(/^\//, ''))}" alt="题图" />` +
    `</span>`

  /** 在一个纯文本/HTML 片段里消费占位符。 */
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
  // stem_html 是富文本，图形已自带排版，不再做占位替换
  const richStem = !!(q.stem_html && q.stem_html.trim())
  if (!richStem) stem = fill(stem)

  const options = []
  if (!richStem) {
    for (let i = 0; i < (q.options || []).length; i += 1) {
      const raw = String(q.options[i] ?? '')
      const label = i < 26 ? `${String.fromCharCode(65 + i)}．` : ''
      // 选项内容是纯文本，先转义再渲染公式，最后换占位图
      options.push({ label, html: sanitizeHtml(fill(renderMathText(raw))) })
    }
  }

  // 没被任何占位符消费掉的图补在末尾，不丢内容
  for (; cursor < images.length; cursor += 1) stem += tag(images[cursor])

  return { stem: sanitizeHtml(stem), options }
}

/** 去除 HTML 标签，用于列表摘要。 */
export function plainText(html) {
  if (!html) return ''
  return String(html).replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim()
}

/**
 * 列表摘要用的「去公式」文本。
 *
 * 补答案页、疑超纲列表这类地方只需要一眼认出是哪道题，不该在这里渲染
 * KaTeX（几十条公式会让列表卡顿，而且摘要里公式通常是残缺的）。
 * 但也不能让 `$y=\dfrac{k}{x}$` 原样显示——那比截断后的中文更碍眼。
 *
 * 关键：`\triangle ABC` 不能直接删掉命令变成 `ABC`（读起来像三个英文字母），
 * 常见的几何符号要映射成对应 Unicode，否则摘要会失去可读性。
 */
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
    // 先处理需要保留结构的：分式、根式、上标角度
    tex = tex
      .replace(/\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}/g, '($1)/($2)')
      .replace(/\\sqrt\s*\{([^{}]*)\}/g, '√($1)')
      .replace(/\^\s*\{?\s*\\circ\s*\}?/g, '°');
    // 再把符号命令换成 Unicode（按名字长度倒序，避免 `in` 抢先匹配 `infty`）
    const names = Object.keys(TEX_SYMBOLS).sort((x, y) => y.length - x.length)
    for (const n of names) {
      // 负向前瞻必须在吃空白**之前**判断，否则 `\triangle ABC` 里
      // `\s*` 先吃掉空格、前瞻看到 A，就整体不匹配了。
      tex = tex.replace(new RegExp(`\\\\${n}(?![a-zA-Z])\\s*`, 'g'), TEX_SYMBOLS[n])
    }
    // 剩下的命令（mathbf/text/dfrac 等排版指令）直接删掉，保留其内容
    tex = tex
      .replace(/\\[a-zA-Z]+\s*/g, '')
      .replace(/[{}^_]/g, '')
      .replace(/\s+/g, ' ')
      .trim()
    return ' ' + tex + ' '
  })
  // 摘要是单行纯文本，装不下题图。`[图]` 占位符原样留着会让列表里出现
  // 一串无意义的方括号（`…（       ）  [图]`），换成一个说明性的短标记，
  // 读者一眼知道这题带图，而不是以为数据坏了。
  s = s.replace(/\[图\]/g, '〔图〕')
  return s.replace(/\s+/g, ' ').trim()
}
