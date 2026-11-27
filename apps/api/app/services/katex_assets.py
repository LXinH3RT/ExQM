"""KaTeX 静态资源定位。

PDF 导出时 HTML 通过 `page.set_content()` 加载，没有 base URL，因此 CSS 里的
相对字体路径（`url(fonts/xxx.woff2)`）会失效。两个方案：

- 默认：把 katex 的 CSS 与字体复制到 data/static/katex/，CSS 里的相对路径改写成
  `file://` 绝对地址。体积小（woff2 全集 253.7 KB）、可缓存。
- 兜底：base64 内联。实测会让 PDF 内部 HTML 膨胀数 MB，仅在无法写静态目录时使用。
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path

from ..config import DATA_DIR, STATIC_DIR, WEB_NODE_MODULES

log = logging.getLogger(__name__)

FONTS_DIR = STATIC_DIR / "fonts"
CSS_FILE = STATIC_DIR / "katex.min.css"

# 浏览器按顺序取第一个可用的格式，因此只需 woff2
FONT_SUFFIXES = (".woff2", ".woff", ".ttf")

_URL_RE = re.compile(r"url\((['\"]?)(?:\./)?fonts/([^)'\"]+)\1\)")


def _find_katex_dist() -> Path | None:
    """在常见位置查找 katex 的 dist 目录。

    优先级：前端 node_modules（构建后一定存在）→ 仓库根 node_modules
    → 运行时环境变量 KATEX_DIST。
    """
    env = os.environ.get("KATEX_DIST")
    candidates = [
        Path(env) if env else None,
        WEB_NODE_MODULES / "katex" / "dist",
        Path.cwd() / "apps" / "web" / "node_modules" / "katex" / "dist",
        Path.cwd() / "node_modules" / "katex" / "dist",
    ]
    for p in candidates:
        if p and (p / "katex.min.css").exists():
            return p
    return None


def ensure_katex_assets() -> Path | None:
    """把 KaTeX 的 CSS 与字体同步到 DATA_DIR/static/katex，返回 CSS 路径。

    返回 None 表示环境里没有 KaTeX，此时调用方应降级为纯文本渲染。
    """
    if CSS_FILE.exists() and FONTS_DIR.exists():
        return CSS_FILE

    dist = _find_katex_dist()
    if dist is None:
        log.warning("未找到 katex dist，PDF 公式将退化为纯文本")
        return None

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    src_fonts = dist / "fonts"
    if src_fonts.exists():
        for f in src_fonts.iterdir():
            if f.suffix in FONT_SUFFIXES:
                shutil.copy2(f, FONTS_DIR / f.name)

    css = (dist / "katex.min.css").read_text(encoding="utf-8")
    base_uri = FONTS_DIR.resolve().as_uri()
    css = _URL_RE.sub(lambda m: f"url({base_uri}/{m.group(2)})", css)
    CSS_FILE.write_text(css, encoding="utf-8")
    log.info("KaTeX 资源已就绪: %s", STATIC_DIR)
    return CSS_FILE


def katex_css_for_pdf() -> str:
    """返回可直接内嵌进 `<style>` 的 CSS 文本。字体走 file:// 绝对路径。"""
    path = ensure_katex_assets()
    if path is None:
        return ""
    return path.read_text(encoding="utf-8")


def katex_css_base64() -> str:
    """兜底：字体全部内联为 base64。体积大，仅在 file:// 不可用时使用。"""
    path = ensure_katex_assets()
    if path is None:
        return ""
    css = path.read_text(encoding="utf-8")
    import base64

    def repl(m: re.Match) -> str:
        fname = m.group(2)
        f = FONTS_DIR / fname
        if not f.exists():
            return m.group(0)
        b64 = base64.b64encode(f.read_bytes()).decode()
        return f"url(data:font/woff2;base64,{b64})"

    return _URL_RE.sub(repl, css)
