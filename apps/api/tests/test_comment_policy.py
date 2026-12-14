"""源码里不能有注释。

本项目约定（`AGENTS.md`「代码注释约定」）：`#`、`//`、`/* */`、`<!-- -->`
一律不出现。设计意图、踩过的坑、为什么不那么写，全部写进 docstring 或
`docs/`，而不是贴着代码。

保留的三类不是注释，删掉会改变工具行为：`# noqa`、`# type:`、`# pragma:`；
另有 shebang 与编码声明。

## 为什么值得用测试守

这条约定靠人记会持续退化：一次「就在这里补一句注释吧」看不出代价，几十次
之后就又回到「注释与代码脱节、读者把过期说明当真」的状态——那比没有注释更糟。

本轮实测：一次性扫出 **21 处**既有违规（`paper_builder`、`word_common`、
`build_release` 与两个测试文件），全部是「解释某个判据为什么这么选」——
正是应当写进 docstring 的内容，现已全部迁移。
"""
import io
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

SCAN_ROOTS = ("apps/api", "scripts", "packages", "agent")

ALLOWED_PREFIXES = ("# noqa", "# type:", "# pragma:", "#!", "# -*-", "# coding")


def _python_comment_violations() -> list[str]:
    found: list[str] = []
    for root in SCAN_ROOTS:
        base = ROOT / root
        if not base.exists():
            continue
        for path in base.rglob("*.py"):
            if "node_modules" in str(path):
                continue
            try:
                source = path.read_text(encoding="utf-8")
                tokens = list(tokenize.generate_tokens(
                    io.StringIO(source).readline))
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            for tok in tokens:
                if tok.type != tokenize.COMMENT:
                    continue
                text = tok.string
                if text.startswith(ALLOWED_PREFIXES):
                    continue
                rel = path.relative_to(ROOT)
                found.append(f"{rel}:{tok.start[0]}: {text[:60]}")
    return found


def test_no_python_comments():
    """Python 源码不含注释。"""
    violations = _python_comment_violations()
    assert not violations, (
        "源码里出现了注释。请把「为什么这么写」搬进模块或函数的 docstring，"
        "而不是贴着代码：\n  " + "\n  ".join(violations[:20]))


def test_no_web_source_comments():
    """前端源码不含 `//` 或 `/* */` 注释。

    只查我们自己写的 `.vue` / `.js`（`node_modules` 与构建产物不查）。
    """
    import re

    offenders: list[str] = []
    for pattern in ("apps/web/src/**/*.vue", "apps/web/src/**/*.js"):
        for path in ROOT.glob(pattern):
            if "node_modules" in str(path):
                continue
            text = path.read_text(encoding="utf-8")
            for line_no, line in enumerate(text.splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("//") or stripped.startswith("/*") \
                        or stripped.startswith("* "):
                    rel = path.relative_to(ROOT)
                    offenders.append(f"{rel}:{line_no}: {stripped[:60]}")
            if re.search(r"<!--\s", text):
                offenders.append(f"{path.relative_to(ROOT)}: 含 HTML 注释")

    assert not offenders, (
        "前端源码里出现了注释：\n  " + "\n  ".join(offenders[:20]))


def test_no_html_comments_in_templates():
    """`.vue` 模板与内嵌 HTML 字符串里也不能有 `<!-- -->`。"""
    offenders = []
    for path in (ROOT / "apps" / "web" / "src").rglob("*.vue"):
        if "node_modules" in str(path):
            continue
        text = path.read_text(encoding="utf-8")
        if "<!--" in text:
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, f"含 HTML 注释：{offenders}"
