"""验证 stem_html 清洗不破坏 KaTeX 输出。

用真实 KaTeX 渲染的 HTML 做校准，而不是凭空写白名单。
测试数据由 node 端 `katex.renderToString` 生成（见 tests/fixtures/katex_samples.json）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-san-")
os.environ.setdefault("TIKU_DB_PATH", str(Path(_TMP) / "test.db"))
os.environ.setdefault("TIKU_DATA_DIR", _TMP)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402

from app.services.sanitize import sanitize_stem_html  # noqa: E402


@pytest.fixture(scope="module")
def katex_samples():
    path = Path(__file__).parent / "fixtures" / "katex_samples.json"
    if not path.exists():
        pytest.skip("缺少 KaTeX 样本，先跑 scripts/gen_katex_samples.js")
    return json.loads(path.read_text(encoding="utf-8"))


def test_strips_script(katex_samples):
    dirty = '<p>题干</p><script>alert(1)</script>'
    out = sanitize_stem_html(dirty)
    assert "<script" not in out.lower()
    assert "alert(1)" not in out or "&lt;" in out


def test_strips_onerror(katex_samples):
    dirty = '<img src="x" onerror="alert(1)">'
    out = sanitize_stem_html(dirty)
    assert "onerror" not in out.lower()


def test_strips_javascript_url(katex_samples):
    dirty = '<a href="javascript:alert(1)">click</a>'
    out = sanitize_stem_html(dirty)
    assert "javascript:" not in out.lower()


def test_blocks_css_url_injection(katex_samples):
    dirty = '<span style="background:url(javascript:alert(1))">x</span>'
    out = sanitize_stem_html(dirty)
    assert "url(" not in out.lower()
    assert "javascript:" not in out.lower()


@pytest.mark.parametrize("key", ["frac", "sqrt", "matrix", "sum", "pmatrix"])
def test_katex_survives(katex_samples, key):
    """清洗后的 HTML 必须保留 KaTeX 的结构标签与几何 style。"""
    sample = katex_samples.get(key)
    if not sample:
        pytest.skip(f"样本 {key} 不存在")
    raw = sample["html"]
    out = sanitize_stem_html(raw)

    # 1. 结构标签不能丢
    for tag in sample["required_tags"]:
        assert f"<{tag}" in out, f"清洗后丢失 <{tag}>"

    # 2. 几何 style 不能丢（否则公式会错位）
    for prop in sample["required_styles"]:
        assert prop in out, f"清洗后丢失 style 属性 {prop}"

    # 3. 不能变成空
    assert len(out) > len(raw) * 0.5, "清洗后体积骤减，可能误删了大量标签"


def test_plain_text_passthrough():
    assert sanitize_stem_html("已知 x²-3x+2=0，求 x。") == "已知 x²-3x+2=0，求 x。"
    assert sanitize_stem_html(None) is None
    assert sanitize_stem_html("") == ""
