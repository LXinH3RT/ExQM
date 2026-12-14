export const NS_M = 'http://schemas.openxmlformats.org/officeDocument/2006/math'
export const NS_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


export interface XmlAttr {
  name: string
  prefix: string
  localName: string
  value: string
}

export interface XmlText {
  kind: 'text'
  value: string
}

export interface XmlElement {
  kind: 'element'
  prefix: string
  localName: string
  attrs: XmlAttr[]
  children: XmlNode[]
}

export type XmlNode = XmlElement | XmlText

export interface DomParserLike {
  parseFromString(source: string, mimeType: string): unknown
}

export interface ConvertOptions {
  parser?: DomParserLike | null
}

export class UnsupportedElementError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'UnsupportedElementError'
  }
}

export class OmmlParseError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'OmmlParseError'
  }
}


export const CHAR_MAP: Record<string, string> = {
  '⋅': '\\cdot ', '×': '\\times ', '÷': '\\div ', '±': '\\pm ', '∓': '\\mp ',
  '≤': '\\le ', '≥': '\\ge ', '≠': '\\ne ', '≈': '\\approx ', '≡': '\\equiv ',
  '∞': '\\infty ', '∠': '\\angle ', '△': '\\triangle ', '⊥': '\\perp ',
  '∥': '\\parallel ', '°': '^{\\circ}', '∘': '^{\\circ}', '→': '\\to ',
  '⇒': '\\Rightarrow ', '⇔': '\\Leftrightarrow ', '∈': '\\in ', '∉': '\\notin ',
  '∪': '\\cup ', '∩': '\\cap ', '⊆': '\\subseteq ', '⊂': '\\subset ',
  '∅': '\\varnothing ', '∀': '\\forall ', '∃': '\\exists ', '∵': '\\because ',
  '∴': '\\therefore ', '≌': '\\cong ', '≅': '\\cong ', '∽': '\\sim ',
  '※': '\\text{※}', '−': '-', '–': '-', '—': '-', '∶': ':', '＝': '=',
  '＋': '+', '－': '-', '＊': '*', '／': '/', '（': '(', '）': ')',
  '，': ',', '。': '.', '；': ';', '！': '!', '？': '?', '．': '.',
  '＜': '<', '＞': '>', '｜': '|', '′': "'", '″': "''", '√': '\\sqrt ',
  'π': '\\pi ', 'α': '\\alpha ', 'β': '\\beta ', 'γ': '\\gamma ',
  'θ': '\\theta ', 'λ': '\\lambda ', 'μ': '\\mu ', 'φ': '\\varphi ',
  'ω': '\\omega ', 'Δ': '\\Delta ', 'Σ': '\\Sigma ', 'Ω': '\\Omega ',
}

export const FUNC_NAMES = new Set<string>([
  'sin', 'cos', 'tan', 'cot', 'sec', 'csc', 'arcsin', 'arccos', 'arctan',
  'sinh', 'cosh', 'tanh', 'log', 'ln', 'lg', 'exp', 'lim', 'max', 'min',
  'sup', 'inf', 'det', 'gcd', 'deg', 'dim', 'ker', 'arg', 'Pr',
])

const ACC_CMD: Record<string, string> = {
  '^': '\\hat', '~': '\\tilde', '¯': '\\bar', '→': '\\vec',
  '˙': '\\dot', '¨': '\\ddot', 'ˇ': '\\check', '˘': '\\breve',
  '´': '\\acute', '`': '\\grave',
}

const NARY_CMD: Record<string, string> = {
  '∫': '\\int', '∬': '\\iint', '∭': '\\iiint', '∮': '\\oint',
  '∑': '\\sum', '∏': '\\prod', '∐': '\\coprod',
  '⋃': '\\bigcup', '⋂': '\\bigcap',
}


function splitQName(name: string): [string, string] {
  const idx = name.indexOf(':')
  if (idx < 0) return ['', name]
  return [name.slice(0, idx), name.slice(idx + 1)]
}

function qnameOf(el: XmlElement): string {
  return el.prefix ? `${el.prefix}:${el.localName}` : el.localName
}

function attrOf(el: XmlElement, name: string): string | null {
  for (const a of el.attrs) {
    if (a.name === name) return a.value
  }
  const [wantPrefix, wantLocal] = splitQName(name)
  for (const a of el.attrs) {
    if (a.localName !== wantLocal) continue
    if (!a.prefix || a.prefix === wantPrefix) return a.value
  }
  return null
}

function findChild(el: XmlElement | null, name: string): XmlElement | null {
  if (!el) return null
  for (const child of el.children) {
    if (child.kind === 'element' && child.localName === name) return child
  }
  return null
}

function findAll(el: XmlElement | null, name: string): XmlElement[] {
  if (!el) return []
  const out: XmlElement[] = []
  for (const child of el.children) {
    if (child.kind === 'element' && child.localName === name) out.push(child)
  }
  return out
}

function textOf(el: XmlElement): string {
  let out = ''
  for (const child of el.children) {
    out += child.kind === 'text' ? child.value : textOf(child)
  }
  return out
}

function requireChild(el: XmlElement, name: string): XmlElement {
  const found = findChild(el, name)
  if (!found) {
    throw new UnsupportedElementError(`<m:${qnameOf(el)}> 缺少必需的子元素 <m:${name}>`)
  }
  return found
}

function isOn(el: XmlElement | null): boolean {
  if (!el) return false
  const val = attrOf(el, 'm:val')
  return val === '1' || val === 'on' || val === 'true'
}

export function escapeText(s: string): string {
  const out: string[] = []
  for (const ch of Array.from(s)) {
    const mapped = Object.prototype.hasOwnProperty.call(CHAR_MAP, ch) ? CHAR_MAP[ch] : undefined
    if (mapped !== undefined) {
      out.push(mapped)
    } else if ('{}%$#&_'.includes(ch)) {
      out.push('\\' + ch)
    } else if (ch === '\\') {
      out.push('\\backslash ')
    } else if (ch === '~') {
      out.push('\\sim ')
    } else if (ch === '^') {
      out.push('\\hat{}')
    } else {
      out.push(ch)
    }
  }
  return out.join('')
}

function isBoldRun(r: XmlElement): boolean {
  const rpr = findChild(r, 'rPr')
  if (!rpr) return false
  const b = findChild(rpr, 'b')
  if (!b) return false
  const val = attrOf(b, 'w:val')
  return val !== '0' && val !== 'false'
}

export function isItalicRun(r: XmlElement): boolean {
  const rpr = findChild(r, 'rPr')
  if (!rpr) return true
  const i = findChild(rpr, 'i')
  if (!i) return true
  const val = attrOf(i, 'w:val')
  return val !== '0' && val !== 'false'
}

function convRun(r: XmlElement): string {
  const texts = findAll(r, 't')
  if (texts.length === 0) return ''
  const text = texts.map((t) => textOf(t)).join('')
  if (!text) return ''
  if (isBoldRun(r)) return '\\mathbf{' + escapeText(text) + '}'
  return escapeText(text)
}

function convChildren(el: XmlElement | null): string {
  if (!el) return ''
  const parts: string[] = []
  for (const child of el.children) {
    if (child.kind === 'text') {
      const escaped = escapeText(child.value)
      if (escaped) parts.push(escaped)
      continue
    }
    const name = child.localName
    if (name === 'ctrlPr' || name === 'rPr' || name === 'argPr') continue
    parts.push(convElement(child))
  }
  return parts.filter((p) => p).join('')
}

function convElement(el: XmlElement): string {
  const name = el.localName

  if (name === 'rPr' || name === 'ctrlPr' || name === 'oMathParaPr') return ''
  if (name === 'r') return convRun(el)
  if (name === 't') return escapeText(textOf(el))

  if (name === 'e' || name === 'num' || name === 'den' || name === 'sup' ||
      name === 'sub' || name === 'deg' || name === 'fName' || name === 'lim' ||
      name === 'box') {
    return convChildren(el)
  }
  if (name.endsWith('Pr')) return ''

  if (name === 'sSup') {
    const base = convChildren(requireChild(el, 'e'))
    const sup = convChildren(requireChild(el, 'sup'))
    return `{${base}}^{${sup}}`
  }
  if (name === 'sSub') {
    const base = convChildren(requireChild(el, 'e'))
    const sub = convChildren(requireChild(el, 'sub'))
    return `{${base}}_{${sub}}`
  }
  if (name === 'sSubSup') {
    const base = convChildren(requireChild(el, 'e'))
    const sub = convChildren(requireChild(el, 'sub'))
    const sup = convChildren(requireChild(el, 'sup'))
    return `{${base}}_{${sub}}^{${sup}}`
  }
  if (name === 'sPre') {
    throw new UnsupportedElementError('元素 <m:sPre>（前置上下标）无法用 KaTeX 表达')
  }
  if (name === 'f') {
    const num = convChildren(requireChild(el, 'num'))
    const den = convChildren(requireChild(el, 'den'))
    return `\\frac{${num}}{${den}}`
  }
  if (name === 'd') return convDelimiter(el)
  if (name === 'rad') {
    const deg = findChild(el, 'deg')
    const body = convChildren(requireChild(el, 'e'))
    const radPr = findChild(el, 'radPr')
    const hideDeg = isOn(findChild(radPr, 'degHide'))
    const degText = deg ? convChildren(deg) : ''
    if (degText.trim() && !hideDeg) return `\\sqrt[${degText}]{${body}}`
    return `\\sqrt{${body}}`
  }
  if (name === 'nary') return convNary(el)
  if (name === 'func') {
    const fname = convChildren(requireChild(el, 'fName'))
    const e = convChildren(requireChild(el, 'e'))
    const plain = fname.trim().replace(/\\/g, '')
    if (FUNC_NAMES.has(plain)) return `\\${plain}{${e}}`
    return `${fname}${e}`
  }
  if (name === 'bar') {
    const e = convChildren(requireChild(el, 'e'))
    const barPr = findChild(el, 'barPr')
    let pos = 'top'
    if (barPr) {
      const p = findChild(barPr, 'pos')
      if (p) pos = attrOf(p, 'm:val') ?? 'top'
    }
    return pos === 'top' ? `\\overline{${e}}` : `\\underline{${e}}`
  }
  if (name === 'acc') {
    const e = convChildren(requireChild(el, 'e'))
    const accPr = findChild(el, 'accPr')
    let chr = '^'
    if (accPr) {
      const c = findChild(accPr, 'chr')
      if (c) chr = attrOf(c, 'm:val') ?? '^'
    }
    const cmd = ACC_CMD[chr]
    if (cmd === undefined) {
      throw new UnsupportedElementError(`重音字符 ${JSON.stringify(chr)} 不在支持表内`)
    }
    return `${cmd}{${e}}`
  }
  if (name === 'groupChr') {
    return convChildren(requireChild(el, 'e'))
  }
  if (name === 'limLow' || name === 'limUpp') {
    const e = convChildren(requireChild(el, 'e'))
    const lim = convChildren(requireChild(el, 'lim'))
    return name === 'limLow' ? `\\underset{${lim}}{${e}}` : `\\overset{${lim}}{${e}}`
  }
  if (name === 'm') return convMatrix(el)
  if (name === 'eqArr') {
    const rows = findAll(el, 'e').map((e) => convChildren(e))
    return '\\begin{aligned}' + rows.join(' \\\\ ') + '\\end{aligned}'
  }
  if (name === 'box') {
    return convChildren(el)
  }
  if (name === 'borderBox') return convChildren(requireChild(el, 'e'))
  if (name === 'phant') return convChildren(requireChild(el, 'e'))
  if (name === 'oMath') return convChildren(el)
  if (name === 'oMathPara') return convChildren(el)

  throw new UnsupportedElementError(`不支持的 OMML 元素 <m:${qnameOf(el)}>`)
}

function convDelimiter(el: XmlElement): string {
  const dpr = findChild(el, 'dPr')
  let beg = '('
  let end = ')'
  let sep = '|'
  if (dpr) {
    const b = findChild(dpr, 'begChr')
    const e2 = findChild(dpr, 'endChr')
    const s = findChild(dpr, 'sepChr')
    if (b) beg = attrOf(b, 'm:val') ?? ''
    if (e2) end = attrOf(e2, 'm:val') ?? ''
    if (s) sep = attrOf(s, 'm:val') ?? '|'
  }
  const parts = findAll(el, 'e').map((e) => convChildren(e))
  const body = parts.join(sep || '|')

  const lb = beg === '{' ? '\\{' : beg === '' ? '.' : beg === '|' ? '|' : beg
  const rb = end === '}' ? '\\}' : end === '' ? '.' : end === '|' ? '|' : end
  if (beg === '' && end === '') return body
  return `\\left${lb}${body}\\right${rb}`
}

function convNary(el: XmlElement): string {
  const npr = findChild(el, 'naryPr')
  let chr = '∫'
  let subHide = false
  let supHide = false
  if (npr) {
    const c = findChild(npr, 'chr')
    if (c) chr = attrOf(c, 'm:val') ?? '∫'
    subHide = isOn(findChild(npr, 'subHide'))
    supHide = isOn(findChild(npr, 'supHide'))
  }
  const cmd = NARY_CMD[chr]
  if (cmd === undefined) {
    throw new UnsupportedElementError(`n 元算子字符 ${JSON.stringify(chr)} 不在支持表内`)
  }
  const sub = subHide ? '' : convChildren(findChild(el, 'sub'))
  const sup = supHide ? '' : convChildren(findChild(el, 'sup'))
  const body = convChildren(findChild(el, 'e'))
  let out = cmd
  if (sub) out += `_{${sub}}`
  if (sup) out += `^{${sup}}`
  return out + ' ' + body
}

function convMatrix(el: XmlElement): string {
  const rows = findAll(el, 'mr')
  const body: string[] = []
  for (const row of rows) {
    const cells = findAll(row, 'e').map((c) => convChildren(c))
    body.push(cells.join(' & '))
  }
  return '\\begin{matrix}' + body.join(' \\\\ ') + '\\end{matrix}'
}


const NAMED_ENTITIES: Record<string, string> = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'",
}

function decodeEntities(s: string): string {
  if (s.indexOf('&') < 0) return s
  return s.replace(/&(#[0-9]+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);/g, (whole, body: string) => {
    if (body.charCodeAt(0) === 35 ) {
      const isHex = body[1] === 'x' || body[1] === 'X'
      const code = parseInt(isHex ? body.slice(2) : body.slice(1), isHex ? 16 : 10)
      if (!Number.isFinite(code) || code < 0 || code > 0x10ffff) return whole
      try {
        return String.fromCodePoint(code)
      } catch {
        return whole
      }
    }
    const named = NAMED_ENTITIES[body]
    return named === undefined ? whole : named
  })
}

function pushText(el: XmlElement, s: string): void {
  if (!s) return
  el.children.push({ kind: 'text', value: s })
}

function parseXmlBuiltin(source: string): XmlElement {
  const doc: XmlElement = {
    kind: 'element', prefix: '', localName: '#document', attrs: [], children: [],
  }
  const stack: XmlElement[] = [doc]
  const top = (): XmlElement => stack[stack.length - 1] ?? doc
  const charAt = (k: number): string => source.charAt(k)
  let i = 0
  while (i < source.length) {
    const lt = source.indexOf('<', i)
    if (lt < 0) {
      pushText(top(), decodeEntities(source.slice(i)))
      break
    }
    if (lt > i) pushText(top(), decodeEntities(source.slice(i, lt)))

    if (source.startsWith('<!--', lt)) {
      const end = source.indexOf('-->', lt + 4)
      i = end < 0 ? source.length : end + 3
      continue
    }
    if (source.startsWith('<![CDATA[', lt)) {
      const end = source.indexOf(']]>', lt + 9)
      pushText(top(), source.slice(lt + 9, end < 0 ? source.length : end))
      i = end < 0 ? source.length : end + 3
      continue
    }
    if (source.startsWith('<?', lt)) {
      const end = source.indexOf('?>', lt + 2)
      i = end < 0 ? source.length : end + 2
      continue
    }
    if (source.startsWith('<!', lt)) {
      const end = source.indexOf('>', lt + 2)
      i = end < 0 ? source.length : end + 1
      continue
    }
    if (charAt(lt + 1) === '/') {
      const end = source.indexOf('>', lt + 2)
      if (end < 0) throw new OmmlParseError('XML 结束标签未闭合')
      const closing = source.slice(lt + 2, end).trim()
      const local = splitQName(closing)[1]
      for (let k = stack.length - 1; k > 0; k--) {
        if (stack[k]?.localName === local) {
          stack.length = k
          break
        }
      }
      i = end + 1
      continue
    }

    let j = lt + 1
    while (j < source.length && !/[\s/>]/.test(charAt(j))) j++
    const qname = source.slice(lt + 1, j)
    if (!qname) throw new OmmlParseError('XML 标签名为空')
    const [prefix, localName] = splitQName(qname)
    const el: XmlElement = { kind: 'element', prefix, localName, attrs: [], children: [] }
    let selfClosing = false
    while (j < source.length) {
      while (j < source.length && /\s/.test(charAt(j))) j++
      if (j >= source.length) throw new OmmlParseError('XML 开始标签未闭合')
      if (charAt(j) === '/' && charAt(j + 1) === '>') {
        selfClosing = true
        j += 2
        break
      }
      if (charAt(j) === '>') {
        j += 1
        break
      }
      const nameStart = j
      while (j < source.length && !/[\s=/>]/.test(charAt(j))) j++
      const attrName = source.slice(nameStart, j)
      while (j < source.length && /\s/.test(charAt(j))) j++
      if (j >= source.length || charAt(j) !== '=') {
        if (attrName) {
          const [ap, al] = splitQName(attrName)
          el.attrs.push({ name: attrName, prefix: ap, localName: al, value: '' })
        }
        if (j === nameStart) j++
        continue
      }
      j++
      while (j < source.length && /\s/.test(charAt(j))) j++
      const quote = charAt(j)
      let value = ''
      if (quote === '"' || quote === "'") {
        const end = source.indexOf(quote, j + 1)
        if (end < 0) throw new OmmlParseError('XML 属性值未闭合')
        value = source.slice(j + 1, end)
        j = end + 1
      } else {
        const start = j
        while (j < source.length && !/[\s>]/.test(charAt(j))) j++
        value = source.slice(start, j)
      }
      const [ap, al] = splitQName(attrName)
      el.attrs.push({ name: attrName, prefix: ap, localName: al, value: decodeEntities(value) })
    }
    top().children.push(el)
    if (!selfClosing) stack.push(el)
    i = j
  }

  for (const node of doc.children) {
    if (node.kind === 'element') return node
  }
  throw new OmmlParseError('XML 片段中没有元素节点')
}

function hasDomParseError(node: unknown, depth: number): boolean {
  if (!node || typeof node !== 'object' || depth > 64) return false
  const n = node as { localName?: unknown; nodeName?: unknown; childNodes?: unknown }
  const local = String(n.localName ?? '') || String(n.nodeName ?? '')
  if (local.split(':').pop() === 'parsererror') return true
  const kids = n.childNodes
  if (kids && typeof (kids as ArrayLike<unknown>).length === 'number') {
    const list = kids as ArrayLike<unknown>
    for (let k = 0; k < list.length; k++) {
      if (hasDomParseError(list[k], depth + 1)) return true
    }
  }
  return false
}

function adaptDomElement(node: unknown): XmlElement | null {
  if (!node || typeof node !== 'object') return null
  const n = node as {
    nodeType?: number
    localName?: unknown
    nodeName?: unknown
    attributes?: ArrayLike<{ name?: unknown; nodeName?: unknown; localName?: unknown; value?: unknown; nodeValue?: unknown }>
    childNodes?: ArrayLike<unknown>
  }
  const elementNodeType = 1
  if (n.nodeType !== elementNodeType) return null
  const rawName = String(n.nodeName ?? '')
  const localName = String(n.localName ?? '') || splitQName(rawName)[1]
  const prefix = localName === rawName ? '' : splitQName(rawName)[0]
  const el: XmlElement = { kind: 'element', prefix, localName, attrs: [], children: [] }

  const attrs = n.attributes
  if (attrs && typeof attrs.length === 'number') {
    for (let k = 0; k < attrs.length; k++) {
      const a = attrs[k]
      if (!a) continue
      const name = String(a.name ?? a.nodeName ?? '')
      if (!name) continue
      const [ap, al] = splitQName(name)
      el.attrs.push({
        name,
        prefix: ap,
        localName: String(a.localName ?? '') || al,
        value: String(a.value ?? a.nodeValue ?? ''),
      })
    }
  }

  const kids = n.childNodes
  if (kids && typeof kids.length === 'number') {
    for (let k = 0; k < kids.length; k++) {
      const child = kids[k] as { nodeType?: number; nodeValue?: unknown; data?: unknown } | null
      if (!child) continue
      if (child.nodeType === 3 || child.nodeType === 4) {
        pushText(el, String(child.nodeValue ?? child.data ?? ''))
        continue
      }
      const converted = adaptDomElement(child)
      if (converted) el.children.push(converted)
    }
  }
  return el
}

function parseWithDomParser(source: string, parser: DomParserLike): XmlElement | null {
  let doc: unknown
  try {
    doc = parser.parseFromString(source, 'application/xml')
  } catch {
    return null
  }
  if (!doc || hasDomParseError(doc, 0)) return null
  const rootNode = (doc as { documentElement?: unknown }).documentElement ?? doc
  return adaptDomElement(rootNode)
}

function parseXml(source: string, options?: ConvertOptions): XmlElement {
  const injected = options?.parser ?? null
  if (injected) {
    const viaInjected = parseWithDomParser(source, injected)
    if (viaInjected) return viaInjected
  }
  const globalParser = (globalThis as { DOMParser?: new () => DomParserLike }).DOMParser
  if (typeof globalParser === 'function') {
    try {
      const viaGlobal = parseWithDomParser(source, new globalParser())
      if (viaGlobal) return viaGlobal
    } catch {
    }
  }
  return parseXmlBuiltin(source)
}


function buildWrapper(xmlFragment: string): string {
  let wrapper = xmlFragment
  if (!wrapper.trim().startsWith('<m:oMath')) {
    wrapper = `<m:oMath xmlns:m="${NS_M}" xmlns:w="${NS_W}">${wrapper}</m:oMath>`
  }
  if (wrapper.indexOf('xmlns:m') < 0) {
    wrapper = wrapper.replace('<m:oMath', `<m:oMath xmlns:m="${NS_M}"`)
  }
  if (wrapper.indexOf('xmlns:w') < 0) {
    wrapper = wrapper.replace('<m:oMath', `<m:oMath xmlns:w="${NS_W}"`)
  }
  return wrapper
}

export function ommlToLatexOrThrow(xmlFragment: string, options?: ConvertOptions): string {
  const wrapper = buildWrapper(String(xmlFragment ?? ''))
  const root = parseXml(wrapper, options)
  const latex = convElement(root)
  const normalized = latex.replace(/\s+/g, ' ').trim()
  if (!normalized) throw new UnsupportedElementError('转换结果为空')
  return normalized
}

export function ommlToLatex(xml: string, options?: ConvertOptions): string | null {
  try {
    return ommlToLatexOrThrow(xml, options)
  } catch {
    return null
  }
}
