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


def _img_filter(attrs: dict) -> bool:
    src = (attrs.get("src") or "").strip()
    return bool(_IMG_SRC_RE.match(src))


def sanitize_stem_html(raw: str | None) -> str | None:
    """清洗 stem_html。None/空串原样返回。"""
    if not raw or not raw.strip():
        return raw
    # 先整段删除危险容器（含其文本内容），避免残留可见的脚本源码
    raw = _DROP_WITH_CONTENT.sub("", raw)
    raw = _DROP_SELF_CLOSING.sub("", raw)
    cleaned = bleach.clean(
        raw,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRS,
        protocols=["http", "https", "data", "mailto"],
        strip=True,
        css_sanitizer=CSS_SANITIZER,
    )
    return cleaned


def sanitize_inline_html(raw: str | None) -> str | None:
    """清洗答案/解析中可能带的 HTML（同样走 KaTeX 白名单）。"""
    return sanitize_stem_html(raw)
