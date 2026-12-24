import { describe, expect, it } from 'vitest'
import {
  escapeHtml, plainText, renderMathText, renderQuestion, stripMath,
} from './math.js'
import { rangeText } from './api.js'

describe('math.js 纯函数', () => {
  it('渲染行内公式并保留外层文字', () => {
    const html = renderMathText('求 $x^2$ 的值')
    expect(html).toContain('katex')
    expect(html).not.toContain('$')
    expect(html).toContain('求')
  })

  it('渲染块级公式', () => {
    const html = renderMathText('$$\\frac{1}{2}$$')
    expect(html).toContain('katex-display')
  })

  it('纯文本换行转 <br> 且转义 HTML', () => {
    expect(renderMathText('a\nb')).toContain('<br>')
    expect(escapeHtml('<script>')).toContain('&lt;script&gt;')
  })

  it('stripMath 保留几何符号并去掉定界符', () => {
    expect(stripMath('如图，$\\triangle ABC$ 中')).toContain('△ABC')
    expect(stripMath('$\\angle A=70^{\\circ}$')).toContain('∠A=70°')
    expect(stripMath('$\\dfrac{k}{x}$')).toContain('(k)/(x)')
  })

  it('plainText 去掉标签与多余空白', () => {
    expect(plainText('<p>a  <b>b</b></p>')).toBe('a b')
  })

  it('renderQuestion 用共享游标替换 [图] 占位符', () => {
    const out = renderQuestion({
      stem: '如图，求值。[图]',
      options: ['[图]', '[图]'],
      images: [{ path: 'a.png' }, { path: 'b.png' }, { path: 'c.png' }],
    })
    expect(out.stem).not.toContain('[图]')
    expect(out.stem).toContain('/api/images/a.png')
    expect(out.options.map(o => o.label)).toEqual(['A．', 'B．'])
    expect(out.options[0].html).toContain('/api/images/b.png')
    expect(out.options[1].html).toContain('/api/images/c.png')
  })

  it('rangeText 把单元序号归并成连续区间', () => {
    expect(rangeText([3, 1, 2, 5, 2])).toBe('第1~3章、第5章')
    expect(rangeText([1, 2], '单元')).toBe('第1~2单元')
    expect(rangeText([])).toBe('')
  })
})
