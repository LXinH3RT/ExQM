"""试卷打印视图的回归测试。

钉住两个曾经真实发生的缺陷：
1. 纯文本题干里的 `$...$` 原样打印出来（实测一份 24 题卷子出现 300+ 个裸 `$`），
   PDF 里公式彻底失效；
2. 题图路径带 Windows 反斜杠，浏览器把它当成单个文件名，全部 404。
"""
from __future__ import annotations

import re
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


def test_single_placeholder_consumes_exactly_one_image():
    """一个 `[图]` 只能吃掉一张图。

    曾经的实现里 split 出来的末尾残余段也会附图，于是每个占位都多贴一张，
    四选项变成八张图、题干里的图重复出现。这条钉住「不重复」。
    """
    item = _FakeItem({
        "stem": "题干[图]",
        "options": ["[图]", "[图]", "[图]"],
        "images": [{"path": "images/1.png"}, {"path": "images/2.png"},
                   {"path": "images/3.png"}, {"path": "images/4.png"}],
    })
    html = pdf_render._stem_html(item)
    for n in (1, 2, 3, 4):
        assert html.count(f"images/{n}.png") == 1, f"第 {n} 张图应恰好出现一次"


def test_graphic_options_use_grid_layout():
    """四个图形选项要走等宽网格，否则各图宽高不一排成参差两行。"""
    item = _FakeItem({
        "stem": "下列图形是轴对称图形的是（  ）",
        "options": ["[图]", "[图]", "[图]", "[图]"],
        "images": [{"path": f"images/{n}.png"} for n in (1, 2, 3, 4)],
    })
    html = pdf_render._stem_html(item)
    assert 'class="opts grid4"' in html


def _opts_class(item) -> str:
    """取出渲染结果里 .opts 块的 class，用于断言布局选择。"""
    html = pdf_render._stem_html(item)
    m = re.search(r'<div class="(opts[^"]*)">', html)
    return m.group(1) if m else ""


def test_option_layout_picks_grid_only_for_all_graphic():
    """四个选项都是图形时才用等宽网格。

    文字选项末尾偶尔跟一个题图占位（图属于题干），若据此判成图形，
    四段短文案会被塞进等宽窄列折成两行。
    """
    all_graphic = _FakeItem({"stem": "选图", "options": ["[图]", "[图]", "[图]", "[图]"],
                             "images": [{"path": f"images/{i}.png"} for i in range(4)]})
    assert _opts_class(all_graphic) == "opts grid4"

    text_with_trailing_placeholder = _FakeItem({
        "stem": "选文字",
        "options": ["中线、角平分线、高线", "高线、中线、角平分线",
                    "角平分线、高线、中线", "角平分线、中线、高线[图]"],
        "images": [{"path": "images/x.png"}],
    })
    assert _opts_class(text_with_trailing_placeholder) == "opts rows", \
        "文字选项不应被末尾的题图占位带成网格布局"


def test_short_option_numbers_use_row_layout():
    """`3` `5` `9` `15` 这类极短选项要横排，不能进等宽网格。"""
    item = _FakeItem({"stem": "选值", "options": ["3", "5", "9", "15"]})
    assert _opts_class(item) == "opts rows"


def test_long_options_use_plain_flow():
    """长选项按普通流式排列，避免弹性布局挤成参差。"""
    item = _FakeItem({"stem": "选长句", "options": [
        "$\\triangle EBD$是等腰三角形，$EB=ED$",
        "折叠后 $\\angle ABE$ 和 $\\angle CBD$ 一定相等",
        "折叠后得到的图形是轴对称图形且各对应点连线被对称轴垂直平分",
        "$\\triangle EBA$ 和 $\\triangle EDC$ 一定是全等三角形且周长相等",
    ]})
    assert _opts_class(item) == "opts"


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
