"""stem_html 的服务端清洗。

关键事实（实测 KaTeX 0.16.47）：
- `output: "htmlAndMathml"`（默认）对 x^2+sqrt(3) 输出 15 个 style 属性，
  全部是 height / top / margin-* / vertical-align 等几何定位值，不含 url()。
- 因此禁止 style 会让分式、根式、上下标全部错位——正是要避免的「公式残缺」。
- 正确做法：允许 style，但做属性级白名单，只放行几何属性。

同时保留 MathML 与 SVG 标签：新版 KaTeX 用 <svg> 画大型符号，MathML 输出
含 <semantics>/<annotation>，凭空收紧白名单会把它们 strip 掉。
"""
from __future__ import annotations

import re

import bleach
from bleach.css_sanitizer import CSSSanitizer

# 标签白名单：覆盖 KaTeX 的 HTML + MathML + SVG 输出
ALLOWED_TAGS = [
    # 基础结构
    "p", "br", "div", "span", "b", "i", "strong", "em", "u", "s", "sub", "sup",
    "ul", "ol", "li", "table", "thead", "tbody", "tr", "td", "th", "img", "hr",
    # KaTeX HTML 层
    "kbd", "math", "semantics", "annotation", "mtext",
    # MathML
    "mrow", "mi", "mn", "mo", "mfrac", "msup", "msub", "msqrt", "mroot",
    "msubsup", "munder", "mover", "munderover", "mspace", "mtable", "mtr",
    "mtd", "mstyle", "mpadded", "mphantom", "menclose", "mmultiscripts",
    # SVG（大型符号、根号、分数线）
    "svg", "path", "g", "line", "rect", "circle", "defs", "use",
]

# 属性白名单。style 允许但受 CSSSanitizer 约束。
ALLOWED_ATTRS = {
    "span": ["class", "style", "aria-hidden"],
    "div": ["class", "style"],
    "p": ["class", "style"],
    "img": ["src", "alt", "class", "width", "height"],
    "math": ["xmlns", "display", "class"],
    "annotation": ["encoding"],
    "semantics": [],
    "svg": ["xmlns", "width", "height", "viewbox", "preserveaspectratio", "style"],
    "path": ["d", "fill", "stroke", "stroke-width", "style"],
    "line": ["x1", "y1", "x2", "y2", "stroke", "stroke-width"],
    "rect": ["x", "y", "width", "height", "fill", "stroke", "stroke-width"],
    "*": ["class"],
}

# CSS 属性白名单：只放行布局几何属性，杜绝 url()/expression() 注入面
CSS_SANITIZER = CSSSanitizer(
    allowed_css_properties=[
        "height", "width", "min-width", "max-width", "min-height", "max-height",
        "top", "bottom", "left", "right", "margin", "margin-top", "margin-right",
        "margin-bottom", "margin-left", "padding", "padding-top", "padding-right",
        "padding-bottom", "padding-left", "vertical-align", "line-height",
        "text-align", "font-size", "font-weight", "font-style", "color",
        "background-color", "border-width", "border-style", "border-color",
        "display", "position", "white-space",
    ],
    allowed_svg_properties=[],
)

_IMG_SRC_RE = re.compile(r"^(data:image/(png|jpe?g|gif|webp);base64,|/api/images/|https?://)")

# 内嵌 SVG 的 `<script>` 也要删——svg 标签本身在白名单里（KaTeX 需要它画符号），
# 但 KaTeX 生成的 svg 只含 path/line/rect，不会有 script。
_SVG_SCRIPT_RE = re.compile(
    r"<(script|foreignObject|handler)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)

# 这些标签连同内容整段删除：bleach 的 strip=True 只删标签、保留文本内容，
# 结果是 <script>alert(1)</script> 变成可见的 "alert(1)"，虽不执行但属噪音。
_DROP_WITH_CONTENT = re.compile(
    r"<(script|style|iframe|object|embed|noscript)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_DROP_SELF_CLOSING = re.compile(
    r"<(script|style|iframe|object|embed|noscript)\b[^>]*/?>",
    re.IGNORECASE,
)


def _img_filter(tag: str, name: str, value: str) -> bool:
    """`<img src>` 的取值过滤器。

    只放行三种来源：四种位图的 data URI、本站的 /api/images/、http(s)。
    `<img src="data:image/svg+xml;base64,...">` 是一份能被浏览器当**文档**
    执行的 SVG，与本站同源，必须拒掉。
    """
    return bool(_IMG_SRC_RE.match((value or "").strip()))


def _attr_filter(tag: str, name: str, value: str) -> bool:
    """bleach 的整体属性过滤器。

    **bleach 6.x 的 `attributes` 只接受「一个可调用对象」或「标签→属性名集合」。
    写成 `{"img": {"src": 可调用}}` 时，里面的可调用**永远不会被调用**——
    源码走的是 `if attr in attr_val`，对字典做成员检查，于是 `src` 在字典里
    就等于放行。这是本文件早先那个「定义了 _img_filter 却形同虚设」的真正原因。

    因此这里接管全部属性判定：先查 ALLOWED_ATTRS 做标签级白名单，
    再对 img/src 追加取值检查。返回 True 才保留该属性。
    """
    allowed = ALLOWED_ATTRS.get(tag)
    if allowed is None:
        allowed = ALLOWED_ATTRS.get("*", [])
    if name not in allowed and name not in ALLOWED_ATTRS.get("*", []):
        return False
    if tag == "img" and name == "src":
        return _img_filter(tag, name, value)
    return True


def sanitize_stem_html(raw: str | None) -> str | None:
    """清洗 stem_html。None/空串原样返回。"""
    if not raw or not raw.strip():
        return raw
    # 先整段删除危险容器（含其文本内容），避免残留可见的脚本源码
    raw = _DROP_WITH_CONTENT.sub("", raw)
    raw = _DROP_SELF_CLOSING.sub("", raw)
    raw = _SVG_SCRIPT_RE.sub("", raw)
    cleaned = bleach.clean(
        raw,
        tags=ALLOWED_TAGS,
        # 整体传一个可调用对象，见 _attr_filter 的说明。
        attributes=_attr_filter,
        # `data` 必须留在 protocols 里，否则合法的 data:image/png 也会被剥掉；
        # 真正的 MIME 细化由 _img_filter 负责（它只认四种位图）。
        protocols=["http", "https", "data", "mailto"],
        strip=True,
        css_sanitizer=CSS_SANITIZER,
    )
    return cleaned


def sanitize_inline_html(raw: str | None) -> str | None:
    """清洗答案/解析中可能带的 HTML（同样走 KaTeX 白名单）。"""
    return sanitize_stem_html(raw)
