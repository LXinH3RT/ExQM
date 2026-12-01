"""打印/PDF 视图的服务端公式渲染。

问题：题目的 `stem_html` 由桌面端或拆解环节产出，但不是每条数据都有；
没有 `stem_html` 时，题干里的 `$...$` 会原样以美元符号打印出来——PDF 里
公式彻底失效（实测一份 24 题的卷子有 234 个裸 `$`）。

方案：把 KaTeX 的 `katex.min.js` 内联进打印视图，再用一段极小的 DOM 遍历
把文本节点里的 `$...$` 就地替换成 KaTeX 输出。这样：

- 浏览器打印视图与 Playwright 导出走同一段代码，结果一致；
- 不需要 Node.js 常驻，也不需要服务端跑 JS 引擎；
- 离线可用（页面自带脚本，无外链）。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from ..config import BUNDLED_KATEX, WEB_NODE_MODULES

log = logging.getLogger(__name__)

# 与 apps/web/src/math.js 保持一致的渲染参数。strict 用 warn 而非 error：
# 教辅里常见 ※、∠ 等字符，报错会让整条公式退化成纯文本。
KATEX_OPTS = {"throwOnError": False, "strict": "warn", "output": "html"}

_CACHE: dict[str, str] = {}


def _katex_js_path() -> Path | None:
    """找 katex.min.js。

    免安装包里没有 node_modules，打包时把 katex 的 dist 单独放进
    `assets/katex/`，所以这里同样先看包内、再看 node_modules ——
    与 `katex_assets._find_katex_dist()` 保持同一优先级，否则会出现
    「PDF 里的 CSS 用了包内那份、脚本用了 node_modules 那份」的版本错配。
    """
    for p in (
        BUNDLED_KATEX / "katex.min.js",
        WEB_NODE_MODULES / "katex" / "dist" / "katex.min.js",
        Path.cwd() / "apps" / "web" / "node_modules" / "katex" / "dist" / "katex.min.js",
    ):
        if p.is_file():
            return p
    return None


_RENDER_JS = r"""
(function () {
  if (typeof katex === 'undefined') return;
  var OPTS = %OPTS%;
  // $...$ 行内、$$...$$ 行间。跳过已有 KaTeX 输出的节点与表单控件。
  var SKIP = {KATEX: 1, SCRIPT: 1, STYLE: 1, TEXTAREA: 1, INPUT: 1};
  var PAIR = /\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$/g;

  function renderInTextNode(node) {
    var text = node.nodeValue;
    if (!text || text.indexOf('$') < 0) return;
    PAIR.lastIndex = 0;
    var frag = document.createDocumentFragment();
    var last = 0, m, hit = false;
    while ((m = PAIR.exec(text)) !== null) {
      hit = true;
      if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
      var display = m[1] != null;
      var tex = (m[1] != null ? m[1] : m[2]).trim();
      var span = document.createElement('span');
      try {
        span.innerHTML = katex.renderToString(tex, Object.assign({displayMode: display}, OPTS));
      } catch (e) {
        span.textContent = m[0];
      }
      frag.appendChild(span);
      last = m.index + m[0].length;
    }
    if (!hit) return;
    if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
    node.parentNode.replaceChild(frag, node);
  }

  function walk(root) {
    var nodes = [];
    var it = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: function (n) {
        var p = n.parentNode;
        while (p && p !== root) {
          if (SKIP[p.nodeName] || (p.classList && p.classList.contains('katex'))) {
            return NodeFilter.FILTER_REJECT;
          }
          p = p.parentNode;
        }
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    var n;
    while ((n = it.nextNode())) nodes.push(n);
    // 先收集再替换：边遍历边改 DOM 会漏掉后续兄弟节点
    nodes.forEach(renderInTextNode);
  }

  function run() {
    walk(document.body);
    // 完成标记：Playwright 导出时用它判断「公式已全部渲染」，否则会截到
    // 尚未替换的 $...$ 原始文本。
    document.documentElement.setAttribute('data-katex', 'done');
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', run);
  } else {
    run();
  }
})();
"""


def katex_inline_script() -> str:
    """返回「内联 KaTeX + 渲染脚本」的完整 `<script>` 片段。

    环境里没有 KaTeX 时返回空串，调用方保持纯文本行为。
    """
    if "script" in _CACHE:
        return _CACHE["script"]

    dist = _katex_js_path()
    if dist is None:
        log.warning("未找到 katex.min.js，打印视图的公式将保持 $...$ 原样")
        _CACHE["script"] = ""
        return ""

    lib = dist.read_text(encoding="utf-8")
    opts = json.dumps(KATEX_OPTS)
    boot = _RENDER_JS.replace("%OPTS%", opts)
    html = (f"<script>{lib}</script>\n"
            f"<script>{boot}</script>")
    _CACHE["script"] = html
    return html
