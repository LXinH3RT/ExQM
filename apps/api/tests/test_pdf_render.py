"""试卷打印视图的回归测试。

钉住两个曾经真实发生的缺陷：
1. 纯文本题干里的 `$...$` 原样打印出来（实测一份 24 题卷子出现 300+ 个裸 `$`），
   PDF 里公式彻底失效；
2. 题图路径带 Windows 反斜杠，浏览器把它当成单个文件名，全部 404。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.config import WEB_NODE_MODULES  # noqa: E402
from app.services import math_render, pdf_render  # noqa: E402

HAS_KATEX = (WEB_NODE_MODULES / "katex" / "dist" / "katex.min.js").is_file()


class _FakeItem:
    def __init__(self, snapshot: dict):
        self.snapshot = snapshot


def test_img_src_normalizes_backslashes():
    """库里早期写的是反斜杠路径，输出 URL 时必须转成正斜杠。"""
    assert pdf_render._img_src("images\\卷名\\a.png") == "/api/images/images/卷名/a.png"
    assert pdf_render._img_src("images/卷名/a.png") == "/api/images/images/卷名/a.png"
    assert pdf_render._img_src("/images/a.png") == "/api/images/images/a.png"


def test_stem_html_renders_images_with_forward_slash():
    item = _FakeItem({
        "stem": "如图",
        "images": [{"path": "images\\卷名\\a.png"}],
    })
    html = pdf_render._stem_html(item)
    assert 'src="/api/images/images/卷名/a.png"' in html
    assert "\\" not in html


def test_stem_html_keeps_inline_math_verbatim():
    """未转义的 $...$ 要原样留在 HTML 里，交给页面内联脚本渲染。"""
    item = _FakeItem({"stem": "代数式$a^{2}$可以表示为"})
    html = pdf_render._stem_html(item)
    assert "$a^{2}$" in html


@pytest.mark.skipif(not HAS_KATEX, reason="环境里没有 katex dist")
def test_inline_script_is_injected_once():
    """打印视图必须带上「KaTeX 库 + 渲染引导」两段脚本。"""
    script = math_render.katex_inline_script()
    assert script.count("<script>") == 2, "应为 KaTeX 库 + 引导脚本各一段"
    assert "data-katex" in script, "缺少就绪标记，PDF 导出会截到未渲染的 LaTeX"
    assert "renderToString" in script


@pytest.mark.skipif(not HAS_KATEX, reason="环境里没有 katex dist")
def test_renderer_options_match_frontend():
    """服务端注入的渲染参数必须与前端 math.js 同口径。"""
    assert math_render.KATEX_OPTS["strict"] == "warn"
    assert math_render.KATEX_OPTS["throwOnError"] is False
    assert math_render.KATEX_OPTS["output"] == "html"


def test_placeholder_replaced_in_stem_order():
    """`[图]` 占位应按出现顺序就地换成图片，不能全堆到题尾。"""
    item = _FakeItem({
        "stem": "图A[图]与图B[图]",
        "images": [{"path": "images/a.png"}, {"path": "images/b.png"}],
    })
    html = pdf_render._stem_html(item)
    assert "[图]" not in html, "占位必须被消费掉"
    a = html.index("images/a.png")
    b = html.index("images/b.png")
    assert a < b, "图片顺序应与占位顺序一致"
    assert html.index("图A") < a < html.index("与图B") < b


def test_placeholder_in_options_uses_shared_cursor():
    """选择题的四个图形写在选项里，题干与选项必须共享消费指针。

    独立从头取图会让每个选项都重复贴第一张图。
    """
    item = _FakeItem({
        "stem": "下列图形是轴对称图形的是（  ）",
        "options": ["[图]", "[图]", "[图]", "[图]"],
        "images": [{"path": "images/1.png"}, {"path": "images/2.png"},
                   {"path": "images/3.png"}, {"path": "images/4.png"}],
    })
    html = pdf_render._stem_html(item)
    assert "[图]" not in html
    for n in (1, 2, 3, 4):
        assert html.count(f"images/{n}.png") == 1, f"第 {n} 张图应恰好出现一次"


def test_extra_images_appended_when_placeholders_missing():
    """占位不够时剩余图片仍要输出，不能丢内容。"""
    item = _FakeItem({
        "stem": "没有任何占位的题干",
        "images": [{"path": "images/only.png"}],
    })
    html = pdf_render._stem_html(item)
    assert "images/only.png" in html


def test_option_labels_are_rendered():
    """选项在 bundle 里不带标号，渲染时要补 A/B/C/D。"""
    item = _FakeItem({"stem": "题", "options": ["3", "5", "9", "15"]})
    html = pdf_render._stem_html(item)
    for label in ("A．", "B．", "C．", "D．"):
        assert label in html


def test_data_url_inlines_library_image(tmp_path, monkeypatch):
    """PDF 导出需要 data URL：file:// 子资源在 about:blank 下会被拒载。"""
    lib = tmp_path / "library"
    (lib / "images").mkdir(parents=True)
    (lib / "images" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\nxx")
    monkeypatch.setattr(pdf_render, "LIBRARY_DIR", lib)
    url = pdf_render._data_url("images\\a.png")
    assert url and url.startswith("data:image/png;base64,")


def test_data_url_refuses_path_escape(tmp_path, monkeypatch):
    lib = tmp_path / "library"
    lib.mkdir()
    monkeypatch.setattr(pdf_render, "LIBRARY_DIR", lib)
    assert pdf_render._data_url("../secret.png") is None
