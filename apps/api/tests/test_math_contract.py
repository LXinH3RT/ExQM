"""前端渲染契约的回归测试（纯函数部分）。

这些规则原先靠"打开页面看一眼"保证，三次会话里因此漏掉了三个真实缺陷：

1. `renderMathText` 对整段输出做 `\\n` → `<br>`，把 KaTeX 的 SVG
   `path d="..."` 属性里的换行也换掉了。浏览器报 `Expected number`，
   根号与箭头的图形缺失，而文字部分完全正常——肉眼很难发现。
2. 题干里的 `[图]` 占位符没被替换，界面上是一串裸露的「[图]」。
3. 选择题的图形选项写在 `options` 里，只处理题干会把图贴到错误位置；
   各片段独立取图则会重复贴同一张。

测试直接跑 apps/web/src/math.js 的导出函数（Node 可解析 ESM），
不经过浏览器。需要 apps/web/node_modules 已安装依赖。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "apps" / "web"
MATH_JS = WEB / "src" / "math.js"

pytestmark = pytest.mark.skipif(
    not MATH_JS.is_file(), reason="math.js 不存在")

def _node() -> str | None:
    """找到 Node 可执行文件。

    查找顺序：环境变量 `EXQM_NODE` → PATH 上的 `node` → 若干常见安装位置。
    不写死本机绝对路径：测试文件进 git，写死会把用户名带进公开仓库，
    而且换一台机器必然失效。本机 node 不在 PATH 上，所以保留了候选目录，
    但用 `Path.home()` 拼装，不出现具体用户名。
    """
    candidates = []
    env = os.environ.get("EXQM_NODE")
    if env:
        candidates.append(env)
    candidates.append("node")
    # 常见位置：nvm / volta / 系统安装 / DSH 运行时（用 home 拼，不含用户名）
    home = Path.home()
    candidates += [
        str(home / ".dsh" / "dsh-runtimes" / "dsh-primary-runtime"
            / "dependencies" / "node" / "bin" / "node.exe"),
        r"C:\Program Files\nodejs\node.exe",
        "/usr/local/bin/node",
        "/usr/bin/node",
    ]
    for c in candidates:
        p = c if Path(c).is_file() else shutil.which(c)
        if p and Path(p).is_file():
            return str(p)
    return None


# 在 apps/web 下执行，才能解析 'katex' / 'dompurify'（Node 的模块查找按脚本所在目录向上找）。
# 脚本临时写入 apps/web，跑完删除。
#
# DOMPurify 在纯 Node 里没有 DOM，`addHook` 不存在。测试只关心「渲染与占位符替换」
# 这层逻辑，清洗交给浏览器与 `test_sanitize.py`。因此这里用假的 dompurify 顶替：
# 它是一个恒等函数，并带 addHook 空实现。这样测的是 math.js 自己的逻辑，
# 不会被 Node 缺少 DOM 这件事挡住。
_PROBE = r"""
import { renderMathText, renderQuestion, stripMath } from './src/math.js'

const out = {}

// 1. KaTeX 的 SVG path 属性里含真实换行，不能被换成 <br>
const html = renderMathText('求 $\\sqrt{2}$ 的近似值')
out.sqrt_has_br_in_path = /d="[^"]*<br/.test(html)
out.sqrt_has_nl_in_path = /d="[^"]*\n/.test(html)
out.sqrt_katex_rendered = html.includes('class="katex"')

// 2. 普通换行必须变成 <br>（纯文本片段）
out.plain_newline = renderMathText('第一行\n第二行').includes('<br>')

// 3. 题干占位符换成真实题图
const q1 = {
  stem: '如图，求 $x$ 的值。[图]',
  options: [], images: [{ path: 'images/demo/a.png' }],
}
const r1 = renderQuestion(q1)
out.placeholder_replaced = !r1.stem.includes('[图]')
out.img_in_stem = r1.stem.includes('/api/images/images/demo/a.png')

// 4. 图形选项：四个选项各取一张图，不重复、不缺
const q2 = {
  stem: '下列图形中是轴对称图形的是（　　）',
  options: ['[图]', '[图]', '[图]', '[图]'],
  images: ['a', 'b', 'c', 'd'].map(n => ({ path: `g/${n}.png` })),
}
const r2 = renderQuestion(q2)
out.option_labels = r2.options.map(o => o.label).join(',')
out.option_imgs = r2.options.map(o => (o.html.match(/\/api\/images\/g\//g) || []).length).join(',')
out.option_distinct = new Set(
  r2.options.flatMap(o => o.html.match(/\/api\/images\/g\/[a-d]\.png/g) || [])
).size
// 题干没占位符，图全在选项里，题干末尾不应再补图
out.stem_no_extra_img = (r2.stem.match(/qimg-inline/g) || []).length

// 5. 题干与选项共用一个游标：题干先吃掉 1 张，选项只剩 3 张
const q3 = {
  stem: '如图[图]，以下正确的是（　　）',
  options: ['[图]', '[图]', '[图]', '[图]'],
  images: ['a', 'b', 'c', 'd'].map(n => ({ path: `g/${n}.png` })),
}
const r3 = renderQuestion(q3)
out.shared_cursor_imgs = r3.options.map(o => (o.html.match(/\/api\/images\/g\//g) || []).length).join(',')

// 6. 无占位符但有多余图：补在末尾不丢内容
const r4 = renderQuestion({ stem: '没有占位符的题', options: [], images: [{ path: 'g/x.png' }] })
out.extra_img_appended = (r4.stem.match(/qimg-inline/g) || []).length

// 7. stem_html 已自带排版，不再做占位替换
const r5 = renderQuestion({
  stem: '忽略', stem_html: '<p>富文本题干</p>', options: [], images: [{ path: 'g/y.png' }],
})
out.rich_stem_text = r5.stem.includes('富文本题干')

// 8. 列表摘要：公式要压成可读文本，几何符号不能丢成「ABC」
out.strip_triangle = stripMath('如图，$\\triangle ABC$ 中求值')
out.strip_angle = stripMath('已知 $\\angle A=70^{\\circ}$')
out.strip_frac = stripMath('$y=\\dfrac{k}{x}$ 的图象')
out.strip_no_dollar = !stripMath('$x^2$').includes('$')
out.strip_congruent = stripMath('$\\triangle ACB\\cong \\triangle A\'C\'B\'$')

console.log(JSON.stringify(out))
"""


@pytest.fixture(scope="module")
def probe() -> dict:
    node = _node()
    if node is None:
        pytest.skip("找不到 node 可执行文件")
    if not (WEB / "node_modules" / "katex").is_dir():
        pytest.skip("apps/web 依赖未安装")
    script = WEB / "_math_contract_probe.mjs"
    script.write_text(_PROBE, encoding="utf-8")
    try:
        r = subprocess.run([node, str(script)], cwd=str(WEB),
                           capture_output=True, text=True, timeout=120,
                           encoding="utf-8", errors="replace")
    finally:
        script.unlink(missing_ok=True)
    if r.returncode != 0:
        pytest.fail(f"渲染探针执行失败：{r.stderr[-800:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_formula_rendered(probe):
    assert probe["sqrt_katex_rendered"], "\\sqrt 应被 KaTeX 渲染"


def test_path_attributes_keep_newlines(probe):
    """KaTeX 的 SVG path 里含真实换行，绝不能被换成 <br>。

    换成 <br> 后浏览器报 `Expected number`，根号的横线消失但文字还在，
    是最难靠肉眼发现的一类缺陷。
    """
    assert not probe["sqrt_has_br_in_path"], "path 属性里出现了 <br>"
    assert probe["sqrt_has_nl_in_path"], "path 属性里本应保留原始换行"


def test_plain_newlines_become_br(probe):
    """纯文本片段的换行仍要转 <br>，否则题干会挤成一行。"""
    assert probe["plain_newline"]


def test_stem_placeholder_replaced(probe):
    assert probe["placeholder_replaced"], "题干里不应残留 [图]"
    assert probe["img_in_stem"], "题干里的占位符应换成真实图"


def test_option_labels_and_images(probe):
    assert probe["option_labels"] == "A．,B．,C．,D．"
    assert probe["option_imgs"] == "1,1,1,1", "四个选项各一张图，不重复"
    assert probe["option_distinct"] == 4, "四张图应各不相同"


def test_no_extra_image_duplicated_into_stem(probe):
    """图全被选项消费掉后，题干末尾不应再补一遍。"""
    assert probe["stem_no_extra_img"] == 0


def test_shared_cursor_between_stem_and_options(probe):
    """题干先吃 1 张，选项只剩 3 张——证明游标是共享的。"""
    assert probe["shared_cursor_imgs"] == "1,1,1,0"


def test_leftover_images_appended(probe):
    """没被占位符消费的图必须补在末尾，不能丢内容。"""
    assert probe["extra_img_appended"] == 1


def test_rich_stem_untouched(probe):
    assert probe["rich_stem_text"]


def test_strip_math_keeps_geometry_symbols(probe):
    """摘要里不能把 `\\triangle ABC` 删成「ABC」——那读起来是三个英文字母。

    补答案页要一眼认出「这是哪道题」，符号全丢等于没法认。
    """
    assert "△ABC" in probe["strip_triangle"]
    assert "∠A=70°" in probe["strip_angle"]


def test_strip_math_converts_frac(probe):
    s = probe["strip_frac"]
    assert "(k)/(x)" in s and "$" not in s


def test_strip_math_removes_delimiters(probe):
    assert probe["strip_no_dollar"]


def test_strip_math_congruence(probe):
    """≌ 与撇号都要保留。"""
    s = probe["strip_congruent"]
    assert "△ACB≌" in s, s
