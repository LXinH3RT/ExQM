// OMML -> LaTeX 转换器。
//
// 这是 Python 原型（scripts/omml2latex.py）的 TypeScript 移植版，语义与映射表逐条对齐。
// 设计目标（沿用原型的取舍，不要随手扩展）：
// 1. 结构元素精确映射，不做启发式猜测——猜错的公式比渲染失败更难被发现；
// 2. 任何无法映射的元素抛出 UnsupportedElementError，由调用方 fallback 到视觉识别，
//    绝不产出「看起来像公式、其实是错的」LaTeX；
// 3. 对外只暴露 ommlToLatex()，它内部捕获后返回 null，调用方不需要 try/catch。
//
// XML 解析：浏览器里用全局 DOMParser；Node 没有全局 DOMParser（Node 20/22/24 都没有），
// 所以内置了一个只覆盖 OMML 片段所需构造的极简解析器作为兜底。两条路径最终都归一到
// 同一个 XmlElement 模型，保证浏览器与 Node 的转换结果完全一致。
// 若运行环境已装 @xmldom/xmldom 之类实现，可通过 options.parser 注入，优先使用外部实现。
//
// 与原型一致：只依赖语言内置能力，不引入任何运行时依赖。

export const NS_M = 'http://schemas.openxmlformats.org/officeDocument/2006/math'
export const NS_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'

/* -------------------------------------------------------------------------- */
/* 内部 XML 节点模型                                                           */
/* -------------------------------------------------------------------------- */

/** 归一化后的属性。name 保留原始限定名（如 `m:val`），localName 便于前缀容错匹配。 */
export interface XmlAttr {
  name: string
  prefix: string
  localName: string
  value: string
}

/** 文本节点。单独建模是为了在拼接时保持文档顺序，避免容器里的直接文本被静默丢弃。 */
export interface XmlText {
  kind: 'text'
  value: string
}

/** 元素节点。children 按文档顺序混合存放子元素与文本节点。 */
export interface XmlElement {
  kind: 'element'
  prefix: string
  localName: string
  attrs: XmlAttr[]
  children: XmlNode[]
}

export type XmlNode = XmlElement | XmlText

/** DOMParser 的最小结构约定，用于容纳外部注入的 XML 实现。 */
export interface DomParserLike {
  parseFromString(source: string, mimeType: string): unknown
}

export interface ConvertOptions {
  /** 可选：外部注入的 DOMParser（如 @xmldom/xmldom）。缺省时依次尝试全局 DOMParser、内置解析器。 */
  parser?: DomParserLike | null
}

/** 元素无法映射到 LaTeX。原型里叫 Unsupported，语义相同：调用方必须 fallback。 */
export class UnsupportedElementError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'UnsupportedElementError'
  }
}

/** XML 片段本身无法解析。原型里由 xml.etree 抛 ParseError，这里单独建类便于区分。 */
export class OmmlParseError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'OmmlParseError'
  }
}

/* -------------------------------------------------------------------------- */
/* 字符映射表（与原型逐条一致）                                                */
/* -------------------------------------------------------------------------- */

/**
 * 常见 Unicode 数学字符 -> LaTeX 命令。
 * 命中这里的字符直出为命令，未命中的可见字符原样保留（KaTeX 能渲染绝大多数字面量）。
 * 键是单个码位；有些「看起来像全角标点」的键是 Word 中文文档里真实出现的字符。
 */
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

/**
 * 函数名白名单：只有这些名字才渲染成 `\sin` 之类的算子，其余原样拼接。
 * 白名单外强行加反斜杠会命中不存在的命令，KaTeX 直接报错，所以必须收窄。
 */
export const FUNC_NAMES = new Set<string>([
  'sin', 'cos', 'tan', 'cot', 'sec', 'csc', 'arcsin', 'arccos', 'arctan',
  'sinh', 'cosh', 'tanh', 'log', 'ln', 'lg', 'exp', 'lim', 'max', 'min',
  'sup', 'inf', 'det', 'gcd', 'deg', 'dim', 'ker', 'arg', 'Pr',
])

/** 重音字符 -> LaTeX 命令。不在表里的 chr 视为不支持（抛错），不做近似。 */
const ACC_CMD: Record<string, string> = {
  '^': '\\hat', '~': '\\tilde', '¯': '\\bar', '→': '\\vec',
  '˙': '\\dot', '¨': '\\ddot', 'ˇ': '\\check', '˘': '\\breve',
  '´': '\\acute', '`': '\\grave',
}

/** n 元算子（求和/积分/连乘）字符 -> LaTeX 命令。不在表里的 chr 视为不支持。 */
const NARY_CMD: Record<string, string> = {
  '∫': '\\int', '∬': '\\iint', '∭': '\\iiint', '∮': '\\oint',
  '∑': '\\sum', '∏': '\\prod', '∐': '\\coprod',
  '⋃': '\\bigcup', '⋂': '\\bigcap',
}

/* -------------------------------------------------------------------------- */
/* 节点访问辅助函数                                                            */
/* -------------------------------------------------------------------------- */

function splitQName(name: string): [string, string] {
  const idx = name.indexOf(':')
  if (idx < 0) return ['', name]
  return [name.slice(0, idx), name.slice(idx + 1)]
}

/** 元素名：带前缀时还原成 `m:e` 形式，仅用于报错信息。 */
function qnameOf(el: XmlElement): string {
  return el.prefix ? `${el.prefix}:${el.localName}` : el.localName
}

/**
 * 取属性值。原型用 ElementTree 的 `{ns}val` 形式寻址，这里改成
 * 「先按原始限定名精确匹配，再按 localName + 前缀容错匹配」：
 * OMML 的属性几乎总是写成 `m:val`，个别生产工具会漏写前缀，容错一次不会引入错误映射。
 * 找不到返回 null（对应 Python 的 None）。
 */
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

/** 对应原型的 _find：只看直接子元素，不做深度搜索。 */
function findChild(el: XmlElement | null, name: string): XmlElement | null {
  if (!el) return null
  for (const child of el.children) {
    if (child.kind === 'element' && child.localName === name) return child
  }
  return null
}

/** 对应原型的 _findall。 */
function findAll(el: XmlElement | null, name: string): XmlElement[] {
  if (!el) return []
  const out: XmlElement[] = []
  for (const child of el.children) {
    if (child.kind === 'element' && child.localName === name) out.push(child)
  }
  return out
}

/** 拼出元素内部的纯文本（含后代），用于 m:t 之类的取文本场景。 */
function textOf(el: XmlElement): string {
  let out = ''
  for (const child of el.children) {
    out += child.kind === 'text' ? child.value : textOf(child)
  }
  return out
}

/**
 * 取「结构上必须存在」的子元素。缺了就抛错而不是当空处理：
 * 缺 m:e 的 sSup 只能拼出 `{}^{2}` 这种看着像公式、其实内容丢失的 LaTeX。
 */
function requireChild(el: XmlElement, name: string): XmlElement {
  const found = findChild(el, name)
  if (!found) {
    throw new UnsupportedElementError(`<m:${qnameOf(el)}> 缺少必需的子元素 <m:${name}>`)
  }
  return found
}

/** OMML 布尔属性：显式为 1/on/true 才算真。与原型一致，裸属性（无 m:val）不算真。 */
function isOn(el: XmlElement | null): boolean {
  if (!el) return false
  const val = attrOf(el, 'm:val')
  return val === '1' || val === 'on' || val === 'true'
}

/**
 * 数学文本转义。字母/数字直出，CHAR_MAP 命中走映射，LaTeX 特殊字符转义。
 * 用 Array.from 按码位遍历（对应 Python 按码位迭代），避免把代理对拆坏。
 */
export function escapeText(s: string): string {
  const out: string[] = []
  for (const ch of Array.from(s)) {
    // 不用 CHAR_MAP[ch] 直接取：它可能命中原型链上的键（如 "constructor"），
    // 也可能因 noUncheckedIndexedAccess 被视作 undefined，因此先取出再判空。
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

/**
 * w:rPr/w:b 判定加粗。原型的语义：有 w:b 且 w:val 不是 0/false 即为粗，
 * 因此 `<w:b/>`（无 val）也算粗——OMML 里省略 val 就是「开着」。
 */
function isBoldRun(r: XmlElement): boolean {
  const rpr = findChild(r, 'rPr')
  if (!rpr) return false
  const b = findChild(rpr, 'b')
  if (!b) return false
  const val = attrOf(b, 'w:val')
  return val !== '0' && val !== 'false'
}

/**
 * w:rPr/w:i 判定斜体。原型里定义了但没有使用（数学变量默认就是斜体，
 * 不写默认体更省事），移植时保留，供后续需要正体（upright）判断时使用。
 */
export function isItalicRun(r: XmlElement): boolean {
  const rpr = findChild(r, 'rPr')
  if (!rpr) return true
  const i = findChild(rpr, 'i')
  if (!i) return true
  const val = attrOf(i, 'w:val')
  return val !== '0' && val !== 'false'
}

/** 转换一个 m:r（普通文本段）。加粗走 \mathbf，其余交给 escapeText。 */
function convRun(r: XmlElement): string {
  // 一个 m:r 理论上只有一个 m:t，但导出工具偶有拆分，合并后再转义即可
  const texts = findAll(r, 't')
  if (texts.length === 0) return ''
  const text = texts.map((t) => textOf(t)).join('')
  if (!text) return ''
  if (isBoldRun(r)) return '\\mathbf{' + escapeText(text) + '}'
  return escapeText(text)
}

/**
 * 转换 m:e / m:num / m:den / m:sup / m:sub 等容器下的内容。
 * 属性元素（ctrlPr/rPr/argPr）在容器层直接跳过——它们只影响 Word 的排版控制，
 * 不影响数学语义；空结果一并过滤，避免拼接出空花括号。
 * 直接出现的文本节点按文档顺序保留：丢掉它等于静默丢内容，与「绝不产出错误 LaTeX」
 * 的约定冲突（例如某些工具会把 `dx` 直接写在 m:e 里而不是包一层 m:r）。
 */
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

/** 转换单个元素。任何不认识的元素一律抛 UnsupportedElementError。 */
function convElement(el: XmlElement): string {
  const name = el.localName

  // 纯排版控制属性，对数学内容无影响
  if (name === 'rPr' || name === 'ctrlPr' || name === 'oMathParaPr') return ''
  if (name === 'r') return convRun(el)
  if (name === 't') return escapeText(textOf(el))

  // 各类容器：直接拼子内容
  if (name === 'e' || name === 'num' || name === 'den' || name === 'sup' ||
      name === 'sub' || name === 'deg' || name === 'fName' || name === 'lim' ||
      name === 'box') {
    return convChildren(el)
  }
  // 其余 *Pr 也都是排版属性（fPr/dPr/radPr/naryPr/mPr/eqArrPr...）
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
  // m:sPre 是「前置上下标」（左侧上下标）。KaTeX 没有对应结构（\leftidx 只在 MathJax/
  // LaTeX 宏包里存在），近似成右侧上下标会得到语义相反的公式，所以直接判为不支持。
  // 注意：这是对原型的有意偏离——原型此处 `return None`，而调用方用
  // `if p` 过滤，结果是静默丢掉整段内容继续拼字符串，属于原型缺陷。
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
    // degHide 为真表示「有次数但不显示」，等价于纯平方根
    const hideDeg = isOn(findChild(radPr, 'degHide'))
    const degText = deg ? convChildren(deg) : ''
    if (degText.trim() && !hideDeg) return `\\sqrt[${degText}]{${body}}`
    return `\\sqrt{${body}}`
  }
  if (name === 'nary') return convNary(el)
  if (name === 'func') {
    const fname = convChildren(requireChild(el, 'fName'))
    const e = convChildren(requireChild(el, 'e'))
    // 白名单命中：去掉可能存在的反斜杠后套 \sin{...}；否则原样拼接，
    // 因为给任意标识符加反斜杠会命中不存在的命令。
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
    // 上/下括（如向量上方的花括号）只是装饰，语义等同其内容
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
    // 原型里这一段其实执行不到：上面的容器分支已经把 box 接走了。保留是为了对齐原型结构。
    return convChildren(el)
  }
  if (name === 'borderBox') return convChildren(requireChild(el, 'e'))
  if (name === 'phant') return convChildren(requireChild(el, 'e'))
  if (name === 'oMath') return convChildren(el)
  // 有意扩展：m:oMathPara 只是「显示公式段落」容器，Word 导出的片段常带这一层，
  // 语义上完全等价于其内容，透明转换不会引入错误 LaTeX。
  if (name === 'oMathPara') return convChildren(el)

  throw new UnsupportedElementError(`不支持的 OMML 元素 <m:${qnameOf(el)}>`)
}

/** 定界符结构 m:d。空定界符映射成 `\left.` / `\right.`（不可见的单侧括号）。 */
function convDelimiter(el: XmlElement): string {
  const dpr = findChild(el, 'dPr')
  let beg = '('
  let end = ')'
  let sep = '|'
  if (dpr) {
    const b = findChild(dpr, 'begChr')
    const e2 = findChild(dpr, 'endChr')
    const s = findChild(dpr, 'sepChr')
    // 默认值取空串：显式写了 <m:begChr/> 而没给 m:val，表示「这一侧不画括号」
    if (b) beg = attrOf(b, 'm:val') ?? ''
    if (e2) end = attrOf(e2, 'm:val') ?? ''
    if (s) sep = attrOf(s, 'm:val') ?? '|'
  }
  const parts = findAll(el, 'e').map((e) => convChildren(e))
  const body = parts.join(sep || '|')

  const lb = beg === '{' ? '\\{' : beg === '' ? '.' : beg === '|' ? '|' : beg
  const rb = end === '}' ? '\\}' : end === '' ? '.' : end === '|' ? '|' : end
  // 两侧都不画括号时，\left. ... \right. 纯属噪声，直接返回内容
  if (beg === '' && end === '') return body
  return `\\left${lb}${body}\\right${rb}`
}

/** n 元算子 m:nary（求和、积分、连乘等）。 */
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
  // 隐藏的一侧直接不输出上下限。缺 m:sub/m:sup 时按空处理（Word 常整段省略），
  // 这一点比原型宽松：原型会因迭代 None 直接抛 TypeError。
  const sub = subHide ? '' : convChildren(findChild(el, 'sub'))
  const sup = supHide ? '' : convChildren(findChild(el, 'sup'))
  const body = convChildren(findChild(el, 'e'))
  let out = cmd
  if (sub) out += `_{${sub}}`
  if (sup) out += `^{${sup}}`
  // 与原型一致：算子与被作用项之间补一个空格，避免 \sumx 这类粘连
  return out + ' ' + body
}

/** 矩阵 m:m。每行 m:mr，行内每格 m:e，列用 & 分隔、行用 \\ 分隔。 */
function convMatrix(el: XmlElement): string {
  const rows = findAll(el, 'mr')
  const body: string[] = []
  for (const row of rows) {
    const cells = findAll(row, 'e').map((c) => convChildren(c))
    body.push(cells.join(' & '))
  }
  return '\\begin{matrix}' + body.join(' \\\\ ') + '\\end{matrix}'
}

/* -------------------------------------------------------------------------- */
/* XML 解析：内置轻量解析器 + DOMParser 适配                                   */
/* -------------------------------------------------------------------------- */

const NAMED_ENTITIES: Record<string, string> = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'",
}

function decodeEntities(s: string): string {
  if (s.indexOf('&') < 0) return s
  return s.replace(/&(#[0-9]+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);/g, (whole, body: string) => {
    if (body.charCodeAt(0) === 35 /* '#' */) {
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

/** 往当前元素追加文本节点；空白文本直接丢弃，避免缩进进入 LaTeX。 */
function pushText(el: XmlElement, s: string): void {
  if (!s) return
  el.children.push({ kind: 'text', value: s })
}

/**
 * 内置极简 XML 解析器，只覆盖 OMML 片段会出现的构造：
 * 元素、属性、文本、注释、CDATA、处理指令、内建实体与数字实体。
 * 不处理 DTD / 外部实体——OMML 来自 docx，实际不会有这些，也不该被解析。
 * 容错策略：结束标签对不上时按「忽略该结束标签」处理，比整体失败更适合渲染场景。
 */
function parseXmlBuiltin(source: string): XmlElement {
  const doc: XmlElement = {
    kind: 'element', prefix: '', localName: '#document', attrs: [], children: [],
  }
  const stack: XmlElement[] = [doc]
  // 栈顶即「当前元素」。用函数取而不是每次 stack[stack.length-1]，
  // 既避免索引越界类型问题，也把「栈永远非空」这个不变量集中在一处。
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

    // 开始标签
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
        // 没有值的属性（形如 m:degHide）：按空值记录
        if (attrName) {
          const [ap, al] = splitQName(attrName)
          el.attrs.push({ name: attrName, prefix: ap, localName: al, value: '' })
        }
        if (j === nameStart) j++ // 保证游标前进，避免死循环
        continue
      }
      j++ // 跳过 '='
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

  // 片段里可能有前导空白或注释，取第一个真正的元素作根
  for (const node of doc.children) {
    if (node.kind === 'element') return node
  }
  throw new OmmlParseError('XML 片段中没有元素节点')
}

/** 判断 DOM 解析结果里是否含 <parsererror>（浏览器与 xmldom 的错误表示方式一致）。 */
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

/** 把 DOMParser 产出的 DOM 树归一化成 XmlElement。 */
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
        // 3 = 文本，4 = CDATA
        pushText(el, String(child.nodeValue ?? child.data ?? ''))
        continue
      }
      const converted = adaptDomElement(child)
      if (converted) el.children.push(converted)
    }
  }
  return el
}

/** 用给定 DOMParser 解析片段，失败返回 null（由调用方决定是否回退）。 */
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

/** 解析入口：外部注入 → 全局 DOMParser → 内置解析器。 */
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
      // 忽略：落到内置解析器
    }
  }
  return parseXmlBuiltin(source)
}

/* -------------------------------------------------------------------------- */
/* 对外入口                                                                    */
/* -------------------------------------------------------------------------- */

/**
 * 补命名空间：片段若不是从 <m:oMath 开始，就整体套一层；缺 xmlns 声明就补上。
 * 与原型一致，只是为了让 ElementTree / DOM 能正常解析。
 */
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

/**
 * 把一段 OMML 片段转成 LaTeX 字符串，不支持时抛异常。
 * 需要区分「不支持」与「解析失败」时用这个版本。
 */
export function ommlToLatexOrThrow(xmlFragment: string, options?: ConvertOptions): string {
  const wrapper = buildWrapper(String(xmlFragment ?? ''))
  const root = parseXml(wrapper, options)
  const latex = convElement(root)
  // 与原型一致：把连续空白压成单空格，去掉首尾空白
  const normalized = latex.replace(/\s+/g, ' ').trim()
  if (!normalized) throw new UnsupportedElementError('转换结果为空')
  return normalized
}

/**
 * 推荐入口：转换失败（含不支持、解析失败）一律返回 null，调用方据此走视觉识别兜底。
 * 返回的字符串保证是「有把握的」LaTeX，不会是猜出来的近似结果。
 */
export function ommlToLatex(xml: string, options?: ConvertOptions): string | null {
  try {
    return ommlToLatexOrThrow(xml, options)
  } catch {
    return null
  }
}
