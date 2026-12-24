"""公式定界符的三处实现必须逐字节一致（报告第 21 项）。

前端 `math.js` 有两处（`renderMathText` 的 `DELIMITER`、`stripMath` 的替
换正则），服务端 `math_render.py` 的内嵌脚本有一处 `PAIR`。三者都在回答
「什么算一段公式」。任何一处先改（例如支持 `\\[...\\]` 或放宽换行），
另一侧就会把同一段文字当成正文/公式，症状是**同一道题在屏幕上和打印出
来的公式范围不同**，且没有报错。

这里把三个正则从源文件里抽出来比对。测试不看注释，只认真正的字面量。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MATH_JS = ROOT / "apps" / "web" / "src" / "math.js"
MATH_RENDER = ROOT / "apps" / "api" / "app" / "services" / "math_render.py"


def _extract(pattern: str, text: str, label: str) -> str:
    m = re.search(pattern, text)
    assert m, f"{label} 里找不到定界符正则"
    return m.group(1)


def _delimiters():
    js = MATH_JS.read_text(encoding="utf-8")
    py = MATH_RENDER.read_text(encoding="utf-8")
    delim = _extract(r"const DELIMITER = /(.+?)/g\b", js, "math.js")
    strip = _extract(r"s = s\.replace\(/(.+?)/g, \(_m, a, b\)", js, "math.js")
    pair = _extract(r"var PAIR = /(.+?)/g;", py, "math_render.py")
    return delim, strip, pair


def test_all_three_delimiters_identical():
    delim, strip, pair = _delimiters()
    assert delim == strip == pair, (
        f"定界符实现不一致：\n  math.js DELIMITER = {delim}\n"
        f"  math.js stripMath = {strip}\n  math_render.py PAIR = {pair}")


def test_delimiter_covers_inline_and_display():
    delim = _delimiters()[0]
    assert r"\$\$" in delim and r"\$" in delim
    assert "[\\s\\S]+?" in delim or "[^$\\n]+?" in delim


def test_no_fourth_duplicate_delimiter():
    """除这三处外，仓库源码里不应再出现一份 `$...$` 定界符实现。"""
    hits = []
    for path in (ROOT / "apps" / "api" / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"\\\$\\\$\(\[\^|\\\$\\\$\\\(\[\\s\\S\]", text):
            hits.append(str(path.relative_to(ROOT)))
    assert len(hits) <= 1, f"又出现了新的定界符实现：{hits}"
