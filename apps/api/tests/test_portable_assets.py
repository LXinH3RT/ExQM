"""打包/搬移相关的回归：KaTeX 资源必须在换目录后仍然可用。

这一类缺陷的症状很隐蔽：服务能起、页面能开、PDF 也能生成，
只是**公式变成了空白或纯文本**。没有测试钉住的话，
「打包版能用」和「打包版渲染正确」是两件会被混为一谈的事。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-katex-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402

from app.services import katex_assets  # noqa: E402


@pytest.fixture
def fresh_static(tmp_path, monkeypatch):
    """把 STATIC_DIR 指到临时目录，模拟「打包版首次启动」。"""
    static = tmp_path / "static"
    monkeypatch.setattr(katex_assets, "STATIC_DIR", static)
    monkeypatch.setattr(katex_assets, "FONTS_DIR", static / "fonts")
    monkeypatch.setattr(katex_assets, "CSS_FILE", static / "katex.min.css")
    return static


def _find_any_katex() -> Path | None:
    """找一个可用的 katex dist（仓库里通常有 node_modules）。"""
    for p in (
        ROOT / "apps" / "web" / "node_modules" / "katex" / "dist",
        ROOT / "assets" / "katex",
    ):
        if (p / "katex.min.css").exists():
            return p
    return None


def test_file_uri_to_path_handles_windows_drive():
    """`file:///D:/x` 必须解析成盘符路径。

    直接把整串交给 `url2pathname` 会拼出 `file|///D|/...` 并抛
    `OSError: Bad URL`——Windows 实现把 `://` 当成了驱动器分隔符。
    这个细节出错会让整个打印视图 500。
    """
    p = katex_assets._file_uri_to_path("file:///D:/a/b.woff2")
    assert p == Path(r"D:\a\b.woff2")

    # URL 编码的路径（打包目录含中文/空格时就是这种）
    p2 = katex_assets._file_uri_to_path(
        "file:///D:/a%20b/c%20d/f.woff2")
    assert p2 is not None and "a b" in str(p2)

    # 非 file 协议一律拒绝，避免把 http:// 当本地路径
    assert katex_assets._file_uri_to_path("http://x/y") is None


def test_cache_invalid_when_fonts_missing(fresh_static):
    """字体文件被删掉时，缓存必须判为失效并重建。

    只看 `CSS_FILE.exists()` 的旧实现会一直返回那份坏缓存，
    公式在 PDF 里静默变成空白。
    """
    dist = _find_any_katex()
    if dist is None:
        pytest.skip("环境里没有 katex dist")

    css = katex_assets.ensure_katex_assets()
    assert css is not None and css.exists()
    assert katex_assets._cache_is_valid() is True

    # 删一个字体：缓存立刻失效
    some_font = next(katex_assets.FONTS_DIR.glob("*.woff2"))
    some_font.unlink()
    assert katex_assets._cache_is_valid() is False

    # 重新生成后又能用
    css2 = katex_assets.ensure_katex_assets()
    assert css2 is not None
    assert katex_assets._cache_is_valid() is True


def test_cache_invalid_when_paths_point_elsewhere(fresh_static):
    """缓存里的绝对路径指向别的目录时，必须判为失效。

    这正是「把打包好的文件夹搬到另一台电脑」的情形：
    CSS 里还写着旧机器的路径，字体一个都加载不到。
    """
    dist = _find_any_katex()
    if dist is None:
        pytest.skip("环境里没有 katex dist")

    css = katex_assets.ensure_katex_assets()
    assert css is not None
    assert katex_assets._cache_is_valid() is True

    # 把 CSS 里所有 file:// 路径换成一个不存在的目录（模拟旧机器的残留缓存）
    import re

    text = css.read_text(encoding="utf-8")
    fake = re.sub(r"url\(file://[^)]+\)", "url(file:///nonexistent/dir/f.woff2)", text)
    assert fake != text, "前置条件：CSS 里本应含 file:// 字体路径"
    css.write_text(fake, encoding="utf-8")

    assert katex_assets._cache_is_valid() is False, \
        "路径指向别处时缓存必须判失效"


def test_css_without_font_refs_is_invalid(fresh_static):
    """没有任何字体引用的 CSS 是不完整的，应判失效。"""
    fresh_static.mkdir(parents=True, exist_ok=True)
    (fresh_static / "fonts").mkdir(exist_ok=True)
    (fresh_static / "katex.min.css").write_text(
        "body{color:red}", encoding="utf-8")
    assert katex_assets._cache_is_valid() is False


def test_bundled_katex_dir_is_preferred(monkeypatch, tmp_path):
    """内置 assets/katex 应优先于 node_modules。

    免安装包没有 node_modules，内置目录是唯一来源；
    开发环境里两者都在，优先内置能保证「打包版与源码版渲染一致」。
    """
    fake = tmp_path / "assets" / "katex"
    fake.mkdir(parents=True)
    (fake / "katex.min.css").write_text("@font-face{}", encoding="utf-8")
    monkeypatch.setattr(katex_assets, "KATEX_BUNDLED", fake)
    monkeypatch.delenv("KATEX_DIST", raising=False)

    found = katex_assets._find_katex_dist()
    assert found == fake


def test_katex_env_override_wins(monkeypatch, tmp_path):
    """KATEX_DIST 环境变量仍然优先（排障用）。"""
    fake = tmp_path / "custom"
    fake.mkdir(parents=True)
    (fake / "katex.min.css").write_text("@font-face{}", encoding="utf-8")
    monkeypatch.setenv("KATEX_DIST", str(fake))
    assert katex_assets._find_katex_dist() == fake
