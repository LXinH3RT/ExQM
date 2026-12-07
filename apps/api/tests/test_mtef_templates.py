"""MTEF v3 模板渲染的三处缺陷与命令名拆分的回归测试。

## 这组测试守的是什么

`scripts/mtef.py` 把 MathType 的 MTEF 记录翻译成 LaTeX。v3 记录布局里，
**模板只应包含自己的槽位**，但实测有大量文档把紧随其后的兄弟内容也塞进
模板的子对象列表。此前三种写法都会让这部分内容**静默消失**——
不报错、不占位、导出的公式看起来「完整」，学生按它做题就会算错。

三处：

1. **分式分母丢失。** `\\frac{\\sqrt{15}}{3}` 解成 `\\frac{\\sqrt{15}3}`：
   分母 `3` 被并进分子，分母位置是空的。
2. **上下标判反。** `\\cos^{2}x` 解成 `\\cos_{2}`：上标变下标，
   而且上标之后的内容整段消失。v3 的 `variation` 是 0=上标、1=下标。
3. **根号吞掉后续内容。** `f(x)=\\sqrt{3}\\sin x+2\\sin^{2}\\frac{x}{2}`
   只剩 `f(x)=\\sqrt{3}`。

另有一处命令名拆分：

4. **`\\infty` 被拆成 `\\in fty`。** `_space_commands` 原本用「长度倒序 +
   前瞻」一次正则替换。`\\infty` 匹配完就没有后续字母，前瞻失败，
   正则回退到更短的 `\\in`，把 `fty` 当变量。`\\int` 同理会变成 `\\in t`。
   KaTeX 里 `fty` 未定义，整条公式标红。

## 为什么用合成字节而不是真实文档

这些用例手写 MTEF 记录，不依赖任何试卷或课本原文，因此可以长期留在公开
仓库里作护栏。真实文档的公式流有版权，不能进仓库。

## 断言方式

三处缺陷都是「内容被静默吞掉」，所以断言的不是某个精确字符串，而是
**该出现的内容必须出现、不该出现的替换必须没有**。这样即使以后换写法
（例如把 `sin` 输出成 `\\mathrm{sin}`）也不会误报。
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import mtef  # noqa: E402

HEADER = bytes([3, 1, 1, 3, 30])

T_END, T_LINE, T_CHAR, T_TMPL = 0x00, 0x01, 0x02, 0x03


def char(ch: str, opts: int = 0x00) -> bytes:
    return bytes([T_CHAR | (opts << 4), 0x12]) + struct.pack("<H", ord(ch))


def line_begin(opts: int = 0x00) -> bytes:
    return bytes([T_LINE | (opts << 4)])


def end() -> bytes:
    return bytes([T_END])


def tmpl(selector: int, variation: int = 0) -> bytes:
    return bytes([T_TMPL, selector, variation, 0x00])


def build(*parts: bytes) -> bytes:
    return HEADER + b"".join(parts)


def test_fraction_keeps_denominator_from_sibling_line() -> None:
    """分式唯一槽里的末尾兄弟 line 是分母，不能并进分子。

    结构（实测形态，非直觉形态）：

        line
          line
            tmpl(14, 分式)
              line                 <- 分式只有一个槽
                tmpl(13, 根号)
                  line: 15
                  line: (空)
                line: 3            <- 分母，是根号的兄弟
    """
    stream = build(
        line_begin(),
        line_begin(),
        tmpl(14),
        line_begin(),
        tmpl(13),
        line_begin(), char("1"), char("5"), end(),
        line_begin(), end(),
        end(),
        line_begin(), char("3"), end(),
        end(),
        end(),
        end(),
    )
    latex = mtef.to_latex(stream)
    assert r"\frac{\sqrt{15}}{3}" in latex, (
        f"分母丢失，解成了 {latex!r}；3 应当独立成分母而不是并进分子"
    )


def test_fraction_with_two_slots_still_works() -> None:
    """两槽分式是常规形态，改动不能把它弄坏。"""
    stream = build(
        line_begin(),
        line_begin(),
        tmpl(14),
        line_begin(), char("1"), end(),
        line_begin(), char("2"), end(),
        end(),
        end(),
    )
    latex = mtef.to_latex(stream)
    assert r"\frac{1}{2}" in latex, f"常规两槽分式解错：{latex!r}"


def test_v3_script_variation_zero_is_superscript() -> None:
    """v3 的 variation 0 是上标。

    早先映射成 `{0: sub, 1: sup}`，把两者弄反，`cos^{2}x` 解成 `cos_{2}`。
    数学上是「cos 的平方」与「cos 的下标 2」，完全不同的东西。
    """
    stream = build(
        line_begin(),
        line_begin(),
        char("c"), char("o"), char("s"),
        tmpl(15, 0),
        line_begin(),
        line_begin(), char("2"), end(),
        end(),
        end(),
        end(),
    )
    latex = mtef.to_latex(stream)
    assert "^{2}" in latex, f"variation=0 应出上标，实际 {latex!r}"
    assert "_{2}" not in latex, f"把上标解成了下标：{latex!r}"


def test_root_keeps_content_after_its_slots() -> None:
    """根号槽位之后的兄弟内容要接回来，不能整段消失。

    实测 `f(x)=\\sqrt{3}\\sin x+2\\sin^{2}\\frac{x}{2}` 只剩 `f(x)=\\sqrt{3}`。
    """
    stream = build(
        line_begin(),
        line_begin(),
        char("f"), char("("), char("x"), char(")"), char("="),
        tmpl(13),
        line_begin(), char("3"), end(),
        line_begin(), end(),
        char("s"), char("i"), char("n"),
        end(),
        end(),
    )
    latex = mtef.to_latex(stream)
    assert r"\sqrt{3}" in latex, f"根号本身解错：{latex!r}"
    assert "sin" in latex, (
        f"根号之后的 sin 被吞掉了：{latex!r}；"
        "根号只应有槽位，槽位后面的记录属于外层正文"
    )


def test_script_keeps_content_after_its_slots() -> None:
    """上下标同样是「槽位之后的内容要接回来」。

    实测 `2\\sin^{2}\\frac{x}{2}` 的分数部分会丢，只剩 `2\\sin^{2}`。
    """
    stream = build(
        line_begin(),
        line_begin(),
        char("2"),
        tmpl(15, 0),
        line_begin(),
        line_begin(), char("2"), end(),
        end(),
        char("y"),
        end(),
        end(),
    )
    latex = mtef.to_latex(stream)
    assert "y" in latex, f"上标之后的 y 被吞掉了：{latex!r}"


def test_space_commands_does_not_split_longer_command() -> None:
    """`\\infty`、`\\int` 这类完整命令不能被更短命令截断。

    `_space_commands` 的职责是给「命令与变量粘在一起」补空格
    （`\\forallx` → `\\forall x`），但它一度把完整命令拆坏：
    `\\infty` → `\\in fty`、`\\int` → `\\in t`，KaTeX 里 `fty` 未定义。
    """
    assert mtef._space_commands(r"\infty") == r"\infty"
    assert mtef._space_commands(r"\int") == r"\int"
    assert mtef._space_commands(r"\in") == r"\in"


def test_space_commands_still_fixes_glued_letters() -> None:
    """补空格的能力不能因为上面那条修复而丢掉。

    `S_{\\DeltaOAB}` 曾被 KaTeX 当成未定义命令 `\\DeltaOAB` 标红，
    这正是最初加这个函数的原因。
    """
    assert mtef._space_commands(r"\forallx\inR") == r"\forall x\in R"
    assert mtef._space_commands(r"S_{\DeltaOAB}") == r"S_{\Delta OAB}"
    assert mtef._space_commands("x") == "x"
    assert mtef._space_commands("") == ""
