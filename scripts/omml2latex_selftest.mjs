import { pathToFileURL } from 'node:url'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const TS_PATH = resolve(HERE, '..', 'apps', 'web', 'src', 'lib', 'ommlToLatex.ts')

let mod
try {
  mod = await import(pathToFileURL(TS_PATH).href)
} catch (err) {
  if (err && (err.code === 'ERR_UNKNOWN_FILE_EXTENSION' || err.code === 'ERR_NOT_SUPPORTED')) {
    console.error('[环境不满足] 当前 Node 无法直接导入 .ts。')
    console.error('请使用 Node >= 22.6 并加 --experimental-strip-types，或 Node >= 23.6（默认开启）。')
    console.error('当前版本：' + process.version)
    process.exit(2)
  }
  throw err
}

const { ommlToLatex, ommlToLatexOrThrow, UnsupportedElementError, CHAR_MAP, FUNC_NAMES } = mod


const r = (text, { bold = false } = {}) =>
  bold
    ? `<m:r><m:rPr><w:b/></m:rPr><m:t>${text}</m:t></m:r>`
    : `<m:r><m:t>${text}</m:t></m:r>`

const e = (inner) => `<m:e>${inner}</m:e>`

const docx = (inner) =>
  `<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" ` +
  `xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">${inner}</m:oMath>`


const CASES = [
  {
    name: '分数 1/2',
    omml: '<m:f><m:num><m:r><m:t>1</m:t></m:r></m:num><m:den><m:r><m:t>2</m:t></m:r></m:den></m:f>',
    expect: '\\frac{1}{2}',
  },
  {
    name: '分数 含嵌套分式',
    omml: `<m:f><m:num>${r('a')}</m:num><m:den><m:f><m:num>${r('b')}</m:num><m:den>${r('c')}</m:den></m:f></m:den></m:f>`,
    expect: '\\frac{a}{\\frac{b}{c}}',
  },

  {
    name: '上标 sSup x²',
    omml: `<m:sSup>${e(r('x'))}<m:sup>${r('2')}</m:sup></m:sSup>`,
    expect: '{x}^{2}',
  },
  {
    name: '下标 sSub x₁',
    omml: `<m:sSub>${e(r('x'))}<m:sub>${r('1')}</m:sub></m:sSub>`,
    expect: '{x}_{1}',
  },
  {
    name: '上下标 sSubSup aₙᵏ',
    omml: `<m:sSubSup>${e(r('a'))}<m:sub>${r('n')}</m:sub><m:sup>${r('k')}</m:sup></m:sSubSup>`,
    expect: '{a}_{n}^{k}',
  },

  {
    name: '根式 带次数 rad',
    omml: `<m:rad><m:radPr><m:degHide m:val="0"/></m:radPr><m:deg>${r('3')}</m:deg>${e(r('x'))}</m:rad>`,
    expect: '\\sqrt[3]{x}',
  },
  {
    name: '根式 degHide 隐藏次数',
    omml: `<m:rad><m:radPr><m:degHide m:val="on"/></m:radPr><m:deg>${r('3')}</m:deg>${e(r('x'))}</m:rad>`,
    expect: '\\sqrt{x}',
  },
  {
    name: '根式 degHide 仅裸属性',
    omml: `<m:rad><m:radPr><m:degHide/></m:radPr><m:deg>${r('3')}</m:deg>${e(r('x'))}</m:rad>`,
    expect: '\\sqrt[3]{x}',
  },

  {
    name: '求和 nary ∑ 带上下限',
    omml:
      `<m:nary><m:naryPr><m:chr m:val="∑"/></m:naryPr>` +
      `<m:sub>${r('i=1')}</m:sub><m:sup>${r('n')}</m:sup>${e(r('i'))}</m:nary>`,
    expect: '\\sum_{i=1}^{n} i',
  },
  {
    name: '求和 nary subHide+supHide',
    omml:
      `<m:nary><m:naryPr><m:chr m:val="∑"/><m:subHide m:val="1"/><m:supHide m:val="1"/></m:naryPr>` +
      `<m:sub>${r('i=1')}</m:sub><m:sup>${r('n')}</m:sup>${e(r('i'))}</m:nary>`,
    expect: '\\sum i',
  },
  {
    name: '求和 nary 缺 sup 子元素',
    omml: `<m:nary><m:naryPr><m:chr m:val="∑"/></m:naryPr><m:sub>${r('i=1')}</m:sub>${e(r('i'))}</m:nary>`,
    expect: '\\sum_{i=1} i',
  },
  {
    name: '积分 nary 默认 chr=∫',
    omml: `<m:nary><m:sub>${r('0')}</m:sub><m:sup>${r('1')}</m:sup>${e(r('x') + 'dx')}</m:nary>`,
    expect: '\\int_{0}^{1} xdx',
  },

  {
    name: '括号 d 默认圆括号',
    omml: `<m:d>${e(r('a'))}</m:d>`,
    expect: '\\left(a\\right)',
  },
  {
    name: '括号 d 自定义 [] ',
    omml: `<m:d><m:dPr><m:begChr m:val="["/><m:endChr m:val="]"/></m:dPr>${e(r('a'))}</m:d>`,
    expect: '\\left[a\\right]',
  },
  {
    name: '括号 d 左定界符为空 → \\left.',
    omml: `<m:d><m:dPr><m:begChr m:val=""/><m:endChr m:val=")"/></m:dPr>${e(r('a'))}</m:d>`,
    expect: '\\left.a\\right)',
  },
  {
    name: '括号 d 右定界符为空 → \\right.',
    omml: `<m:d><m:dPr><m:begChr m:val="("/><m:endChr m:val=""/></m:dPr>${e(r('a'))}</m:d>`,
    expect: '\\left(a\\right.',
  },
  {
    name: '括号 d 两侧都空 → 不输出 \\left\\right',
    omml: `<m:d><m:dPr><m:begChr m:val=""/><m:endChr m:val=""/></m:dPr>${e(r('a'))}</m:d>`,
    expect: 'a',
  },
  {
    name: '括号 d 多段用 | 分隔',
    omml: `<m:d>${e(r('a'))}${e(r('b'))}</m:d>`,
    expect: '\\left(a|b\\right)',
  },
  {
    name: '括号 d 花括号转义',
    omml: `<m:d><m:dPr><m:begChr m:val="{"/><m:endChr m:val="}"/></m:dPr>${e(r('a'))}</m:d>`,
    expect: '\\left\\{a\\right\\}',
  },

  {
    name: '三角函数 func sin',
    omml: `<m:func><m:fName>${r('sin')}</m:fName>${e(r('x'))}</m:func>`,
    expect: '\\sin{x}',
  },
  {
    name: '函数 func 白名单 ln',
    omml: `<m:func><m:fName>${r('ln')}</m:fName>${e(r('x'))}</m:func>`,
    expect: '\\ln{x}',
  },
  {
    name: '函数 func 非白名单原样拼接',
    omml: `<m:func><m:fName>${r('f')}</m:fName>${e(r('x'))}</m:func>`,
    expect: 'fx',
  },

  {
    name: '上划线 bar pos=top',
    omml: `<m:bar><m:barPr><m:pos m:val="top"/></m:barPr>${e(r('x'))}</m:bar>`,
    expect: '\\overline{x}',
  },
  {
    name: '下划线 bar pos=bot',
    omml: `<m:bar><m:barPr><m:pos m:val="bot"/></m:barPr>${e(r('x'))}</m:bar>`,
    expect: '\\underline{x}',
  },
  {
    name: '上划线 bar 缺 barPr 默认 top',
    omml: `<m:bar>${e(r('x'))}</m:bar>`,
    expect: '\\overline{x}',
  },

  {
    name: '重音 acc chr=^ → \\hat',
    omml: `<m:acc><m:accPr><m:chr m:val="^"/></m:accPr>${e(r('x'))}</m:acc>`,
    expect: '\\hat{x}',
  },
  {
    name: '重音 acc 缺 accPr 默认 ^',
    omml: `<m:acc>${e(r('x'))}</m:acc>`,
    expect: '\\hat{x}',
  },
  {
    name: '重音 acc chr=→ → \\vec',
    omml: `<m:acc><m:accPr><m:chr m:val="→"/></m:accPr>${e(r('v'))}</m:acc>`,
    expect: '\\vec{v}',
  },
  {
    name: '重音 acc chr=¯ → \\bar',
    omml: `<m:acc><m:accPr><m:chr m:val="¯"/></m:accPr>${e(r('x'))}</m:acc>`,
    expect: '\\bar{x}',
  },
  {
    name: '重音 acc 不支持 chr ☃ → null',
    omml: `<m:acc><m:accPr><m:chr m:val="☃"/></m:accPr>${e(r('x'))}</m:acc>`,
    expect: null,
  },

  {
    name: '矩阵 m 2x2',
    omml: `<m:m><m:mr>${e(r('a'))}${e(r('b'))}</m:mr><m:mr>${e(r('c'))}${e(r('d'))}</m:mr></m:m>`,
    expect: '\\begin{matrix}a & b \\\\ c & d\\end{matrix}',
  },
  {
    name: '矩阵 m 单行',
    omml: `<m:m><m:mr>${e(r('1'))}</m:mr></m:m>`,
    expect: '\\begin{matrix}1\\end{matrix}',
  },
  {
    name: '方程组 eqArr 两行',
    omml: `<m:eqArr>${e(r('x+y=1'))}${e(r('x-y=3'))}</m:eqArr>`,
    expect: '\\begin{aligned}x+y=1 \\\\ x-y=3\\end{aligned}',
  },

  {
    name: '特殊字符 × ÷ ≤ ≥ ∠ △ °',
    omml: r('×÷≤≥∠△°'),
    expect: '\\times \\div \\le \\ge \\angle \\triangle ^{\\circ}',
  },
  {
    name: '特殊字符 ∞ ≠ ≈ ⇒ ∈',
    omml: r('∞≠≈⇒∈'),
    expect: '\\infty \\ne \\approx \\Rightarrow \\in',
  },
  {
    name: '特殊字符 全角标点与减号',
    omml: r('（a，b）−1'),
    expect: '(a,b)-1',
  },
  {
    name: '特殊字符 希腊字母 π α θ Δ',
    omml: r('παθΔ'),
    expect: '\\pi \\alpha \\theta \\Delta',
  },
  {
    name: '文本转义 % _ ^ ~ \\',
    omml: r('50%_a^b~c\\d'),
    expect: '50\\%\\_a\\hat{}b\\sim c\\backslash d',
  },
  {
    name: 'XML 实体 &lt; 还原后直出',
    omml: r('a&lt;b'),
    expect: 'a<b',
  },
  {
    name: 'CHAR_MAP 条目数（与 Python 版逐条对齐）',
    omml: null,
    expect: 70,
    check: () => Object.keys(CHAR_MAP).length,
  },
  {
    name: 'FUNC_NAMES 条目数（与 Python 版逐条对齐）',
    omml: null,
    expect: 28,
    check: () => FUNC_NAMES.size,
  },

  {
    name: '加粗 run → \\mathbf',
    omml: e(r('x', { bold: true })),
    expect: '\\mathbf{x}',
  },

  {
    name: '透明容器 borderBox / phant / groupChr',
    omml: `<m:borderBox>${e(r('a'))}</m:borderBox><m:phant>${e(r('b'))}</m:phant><m:groupChr>${e(r('c'))}</m:groupChr>`,
    expect: 'abc',
  },
  {
    name: '上下限 limLow / limUpp',
    omml: `<m:limLow>${e(r('x'))}<m:lim>${r('n')}</m:lim></m:limLow><m:limUpp>${e(r('y'))}<m:lim>${r('m')}</m:lim></m:limUpp>`,
    expect: '\\underset{n}{x}\\overset{m}{y}',
  },

  {
    name: '不支持 sPre（前置上下标）→ null',
    omml: `<m:sPre><m:sub>${r('1')}</m:sub><m:sup>${r('2')}</m:sup>${e(r('x'))}</m:sPre>`,
    expect: null,
  },
  {
    name: '不支持未知元素 m:sdt → null',
    omml: `<m:sdt>${e(r('x'))}</m:sdt>`,
    expect: null,
  },
  {
    name: '不支持 nary chr 不在表内 → null',
    omml: `<m:nary><m:naryPr><m:chr m:val="☃"/></m:naryPr>${e(r('x'))}</m:nary>`,
    expect: null,
  },
  {
    name: '空片段 → null',
    omml: '   ',
    expect: null,
  },
  {
    name: '畸形 XML（标签不闭合）→ null',
    omml: '<m:f><m:num><m:r><m:t>1</m:t></m:r></m:num>',
    expect: null,
  },
  {
    name: '缺少必需子元素 sSup 无 sup → null',
    omml: `<m:sSup>${e(r('x'))}</m:sSup>`,
    expect: null,
  },

  {
    name: '真实 docx 片段 oMath + xmlns',
    omml: docx(`<m:sSub><m:e>${r('S')}</m:e><m:sub>${r('△ABC')}</m:sub></m:sSub>`),
    expect: '{S}_{\\triangle ABC}',
  },
  {
    name: 'oMathPara 外层透明',
    omml:
      `<m:oMathPara xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" ` +
      `xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">` +
      `<m:oMath>${r('E=mc')}<m:sSup>${e(r(''))}<m:sup>${r('2')}</m:sup></m:sSup></m:oMath></m:oMathPara>`,
    expect: 'E=mc{}^{2}',
  },
  {
    name: '带注释与 CDATA 的片段',
    omml: `<m:f><!-- 分子 --><m:num>${r('1')}</m:num><m:den>${r('2')}</m:den></m:f>`,
    expect: '\\frac{1}{2}',
  },
]


const results = []

function record(ok, name, detail) {
  results.push({ ok, name, detail })
  const flag = ok ? 'PASS' : 'FAIL'
  console.log(`[${flag}] ${name}${detail ? '  ' + detail : ''}`)
}

for (const c of CASES) {
  if (typeof c.check === 'function') {
    let actual
    try {
      actual = c.check()
    } catch (err) {
      record(false, c.name, `抛异常 ${err && err.message}`)
      continue
    }
    record(actual === c.expect, c.name, `= ${actual}（期望 ${c.expect}）`)
    continue
  }
  const actual = ommlToLatex(c.omml)
  if (c.expect === null) {
    record(actual === null, c.name, actual === null ? '返回 null' : `实际产出 ${JSON.stringify(actual)}`)
  } else {
    record(
      actual === c.expect,
      c.name,
      actual === c.expect ? `→ ${actual}` : `实际 ${JSON.stringify(actual)} ≠ 期望 ${JSON.stringify(c.expect)}`,
    )
  }
}

{
  const name = 'OrThrow 版本抛 UnsupportedElementError'
  let caught = null
  try {
    ommlToLatexOrThrow(`<m:sPre>${e(r('x'))}</m:sPre>`)
  } catch (err) {
    caught = err
  }
  const ok = caught instanceof UnsupportedElementError && caught instanceof Error
  record(ok, name, ok ? `→ ${caught.name}: ${caught.message}` : `实际抛出 ${caught}`)
}
{
  const name = 'OrThrow 版本正常时返回字符串'
  let out = null
  try {
    out = ommlToLatexOrThrow('<m:f><m:num><m:r><m:t>1</m:t></m:r></m:num><m:den><m:r><m:t>2</m:t></m:r></m:den></m:f>')
  } catch (err) {
    out = `抛异常 ${err && err.message}`
  }
  record(out === '\\frac{1}{2}', name, `→ ${out}`)
}

{
  const name = '同输入两次结果一致'
  const src = `<m:nary><m:naryPr><m:chr m:val="∑"/></m:naryPr><m:sub>${r('i=1')}</m:sub><m:sup>${r('n')}</m:sup>${e(r('i'))}</m:nary>`
  const a1 = ommlToLatex(src)
  const a2 = ommlToLatex(src)
  record(a1 === a2 && a1 !== null, name, `→ ${a1}`)
}

{
  const name = '非字符串输入返回 null'
  const out = ommlToLatex(undefined)
  record(out === null, name, out === null ? '返回 null' : `实际 ${JSON.stringify(out)}`)
}


const passed = results.filter((x) => x.ok).length
const failed = results.length - passed
console.log('')
console.log(`合计 ${results.length} 项：通过 ${passed}，失败 ${failed}`)
if (failed > 0) {
  console.log('失败明细：')
  for (const x of results) if (!x.ok) console.log(`  - ${x.name}: ${x.detail}`)
  process.exit(1)
}
console.log('全部通过')
