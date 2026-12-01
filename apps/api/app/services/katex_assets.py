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
from urllib.parse import urlparse
from urllib.request import url2pathname

from ..config import BUNDLED_KATEX, STATIC_DIR, WEB_NODE_MODULES

log = logging.getLogger(__name__)

FONTS_DIR = STATIC_DIR / "fonts"
CSS_FILE = STATIC_DIR / "katex.min.css"

# 浏览器按顺序取第一个可用的格式，因此只需 woff2
FONT_SUFFIXES = (".woff2", ".woff", ".ttf")

_URL_RE = re.compile(r"url\((['\"]?)(?:\./)?fonts/([^)'\"]+)\1\)")
# 已生成的 CSS 里的 file:// 字体地址，用于校验缓存是否仍然指向真实文件
_FILE_URI_RE = re.compile(r"url\((file://[^)]+)\)")


def _find_katex_dist() -> Path | None:
    """在常见位置查找 katex 的 dist 目录。

    优先级：运行时环境变量 KATEX_DIST（排障用）→ 包内 assets/katex
    → 前端 node_modules → 仓库根 node_modules。

    `assets/katex` 排在 node_modules 之前：免安装包里只有前者，
    源码运行时只有后者，两者都在时优先用包内那份——它和这份代码是
    一起打包的，版本必然配套；node_modules 可能被 `pnpm install`
    换成别的版本。
    """
    env = os.environ.get("KATEX_DIST")
    candidates = [
        Path(env) if env else None,
        BUNDLED_KATEX,
        WEB_NODE_MODULES / "katex" / "dist",
        Path.cwd() / "apps" / "web" / "node_modules" / "katex" / "dist",
        Path.cwd() / "node_modules" / "katex" / "dist",
    ]
    for p in candidates:
        if p and (p / "katex.min.css").exists():
            return p
    return None


def _file_uri_to_path(uri: str) -> Path | None:
    """把 `file:///D:/x/y.woff2` 转成本地路径。

    不能直接把整串丢给 `url2pathname`：Windows 实现会把 `file:///D:/...`
    里的 `://` 当成驱动器分隔符，拼出 `file|///D|/...` 然后抛
    `OSError: Bad URL`。必须先用 urlparse 拆出 netloc/path。
    这是实测踩出来的——错误只在一处细节上，但会让整个打印视图 500。
    """
    try:
        parsed = urlparse(uri)
        if parsed.scheme != "file":
            return None
        path = parsed.path
        # Windows 的 file URI 形如 file:///D:/dir/f.woff2：netloc 为空、
        # path 以 `/` 开头，去掉前导斜杠才是盘符路径。
        if parsed.netloc:
            path = f"//{parsed.netloc}{path}"
        if re.match(r"^/[A-Za-z]:", path):
            path = path[1:]
        return Path(url2pathname(path))
    except (OSError, ValueError):
        return None


def _cache_is_valid() -> bool:
    """缓存是否可用。

    **不能只看文件存不存在。** 生成的 CSS 里写的是 `file://` **绝对**字体路径
    （Playwright 走 `set_content()`，没有 base URL，只能用绝对路径）。
    免安装包被解压到别的目录、或整个文件夹被搬走之后，那份缓存里的
    绝对路径全部失效——PDF 里的公式会静默变成豆腐块或空行。
    早期版本只判断 `CSS_FILE.exists()`，于是换台机器后公式就坏了，
    而且没有任何报错。

    判据：CSS 里出现的每个 file:// 路径都必须指向当前实际存在的字体文件。
    重算一遍路径字符串很便宜，比「渲染出来是坏的」便宜得多。
    """
    if not CSS_FILE.exists() or not FONTS_DIR.exists():
        return False
    try:
        css = CSS_FILE.read_text(encoding="utf-8")
    except OSError:
        return False
    uris = _FILE_URI_RE.findall(css)
    if not uris:
        return False           # 没有字体引用 = 这份缓存不完整
    for uri in uris:
        p = _file_uri_to_path(uri)
        if p is None or not p.is_file():
            return False
    return True


def ensure_katex_assets() -> Path | None:
    """把 KaTeX 的 CSS 与字体同步到 DATA_DIR/static/katex，返回 CSS 路径。

    返回 None 表示环境里没有 KaTeX，此时调用方应降级为纯文本渲染。
    """
    if _cache_is_valid():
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
