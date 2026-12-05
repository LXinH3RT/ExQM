"""Word 自动编号 → 段落编号前缀。

`.docx` 的编号来自 `numbering.xml` 与段落的 `numPr`，`.doc` 的来自
`PlfLst`/`PlfLfo` 与 PAPX 的 `sprmPIlfo`/`sprmPIlvl`。两边的**定义来源**
不同，但「一个 `numId` 一份计数器，按 `lvlText` 与 `numFmt` 渲染」
是同一件事，所以计数器与渲染放在这里，两个读取器只负责把各自的
元数据翻译成 `Defs`。

## 为什么判据是「渲染结果」而不是「numFmt == decimal」

实测 517 份试卷类 docx 的编号组结构，`numFmt` 与 `lvlText` 的组合
远不止「题号」一种：

| numFmt | lvlText | 渲染 | 实际用途 |
|---|---|---|---|
| `decimal` | `%1．` | `1．` | 题号 |
| `decimal` | `%1.` | `1.` | 题号 |
| `decimal` | `%1、` | `1、` | 题号 |
| `chineseCounting` | `%1、` | `一、` | 大题标题（如「选择题：」） |
| `upperLetter` | `%1．` | `A．` | **选项** |
| `decimal` | `（%1）` | `（1）` | **小问** |
| `decimalEnclosedCircleChinese` | `%1` | `①` | 序号 |

若按「`numFmt == decimal` 就当前缀」实施，`（%1）` 的小问（实测 15 组）
会被拼成 `1．` 并被当成新题切开——这正是必须避免的误切。
改为**完整渲染 `lvlText` 后只接受「数字 + 分隔符」这一种形态**，
`（1）`、`一、`、`A．`、`①` 全部自动落空，不需要枚举黑名单。

## 为什么前缀统一成全角 `N．`

`lvlText` 实测有 `%1．`、`%1.`、`%1、` 三种分隔符，而 `%1.`（ASCII 点）
遇到以数字开头的正文（`1.5` 之类）会拼成 `1.1.5`，使「分隔符后不能紧跟
数字」这条判定失效，题号整个丢掉。统一成全角 `．` 并归一化数字为 ASCII，
既保住判定，也让 `question_no` 落到库里是干净的数字。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_QNO_PREFIX = re.compile(r"^\s*(\d{1,3})\s*[.．、]\s*$")

_CN_DIGITS = "零一二三四五六七八九"

_ROMAN = (
    (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
    (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
    (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
)


@dataclass
class Lvl:
    fmt: str = "decimal"
    text: str = "%1"
    start: int = 1
    restart: int | None = None


@dataclass
class Defs:
    nums: dict[int, str] = field(default_factory=dict)
    abstracts: dict[str, dict[int, Lvl]] = field(default_factory=dict)
    starts: dict[int, dict[int, int]] = field(default_factory=dict)

    def lvl(self, num_id: int, ilvl: int) -> Lvl | None:
        abstract_id = self.nums.get(num_id)
        if abstract_id is None:
            return None
        return (self.abstracts.get(abstract_id) or {}).get(ilvl)

    def start_of(self, num_id: int, ilvl: int) -> int:
        override = (self.starts.get(num_id) or {}).get(ilvl)
        if override is not None:
            return override
        lvl = self.lvl(num_id, ilvl)
        return lvl.start if lvl is not None else 1


class Numberer:
    """按段落出现顺序推进计数器。

    计数器按 `(numId, ilvl)` 记，不按 `abstractNumId`：两个 `numId`
    共用一份 `abstractNum` 时，各自的编号是独立的（实测 517 份里
    只有 1 份共用，且两个 `numId` 是不同列表）。
    """

    def __init__(self, defs: Defs):
        self.defs = defs
        self.counters: dict[tuple[int, int], int] = {}

    def advance(self, num_id: int, ilvl: int) -> str:
        """推进一级计数器并返回**完整渲染**的编号文本（不是前缀）。

        无编号（`numId == 0`）、定义缺失、格式无法渲染时返回空串。
        计数器在返回空串时同样已推进——Word 就是这样计数的，
        漏推进会让后面所有编号整体错位一位，且不会有任何报错。
        """
        if not num_id:
            return ""
        lvl = self.defs.lvl(num_id, ilvl)
        if lvl is None:
            return ""
        key = (num_id, ilvl)
        if key in self.counters:
            self.counters[key] += 1
        else:
            self.counters[key] = self.defs.start_of(num_id, ilvl)
        for other in [k for k in self.counters if k[0] == num_id and k[1] > ilvl]:
            del self.counters[other]
        return self._render(num_id, ilvl, lvl)

    def _render(self, num_id: int, ilvl: int, lvl: Lvl) -> str:
        template = lvl.text or "%1"

        def substitute(match: re.Match) -> str:
            index = int(match.group(1)) - 1
            if index == ilvl:
                return _format_num(lvl.fmt, self.counters.get(
                    (num_id, ilvl), lvl.start))
            other = self.defs.lvl(num_id, index)
            value = self.counters.get((num_id, index))
            if other is None or value is None:
                return ""
            return _format_num(other.fmt, value)

        return re.sub(r"%(\d)", substitute, template)


def question_prefix(rendered: str) -> str:
    """把完整渲染结果收窄成「`N．`」前缀；不是纯题号形态则返回空串。"""
    match = _QNO_PREFIX.match(rendered or "")
    if not match:
        return ""
    return f"{int(match.group(1))}．"


def _format_num(fmt: str, value: int) -> str:
    if value < 0:
        return ""
    if fmt in ("decimal", "decimalHalfWidth"):
        return str(value)
    if fmt == "decimalZero":
        return f"{value:02d}"
    if fmt == "decimalFullWidth":
        return "".join(chr(0xFF10 + int(ch)) for ch in str(value))
    if fmt in ("decimalFullWidth2", "decimalFullWidth3"):
        return "".join(chr(0xFF10 + int(ch)) for ch in str(value))
    if fmt == "upperLetter":
        return _letters(value)
    if fmt == "lowerLetter":
        return _letters(value).lower()
    if fmt == "upperRoman":
        return _roman(value)
    if fmt == "lowerRoman":
        return _roman(value).lower()
    if fmt in ("chineseCounting", "chineseCountingThousand",
               "taiwaneseCounting", "taiwaneseCountingThousand"):
        return _chinese(value)
    if fmt in ("decimalEnclosedCircle",):
        return _circled(value)
    if fmt in ("decimalEnclosedCircleChinese", "ideographEnclosedCircle"):
        return _circled(value)
    if fmt == "ideographTraditional":
        return "甲乙丙丁戊己庚辛壬癸"[value - 1] if 1 <= value <= 10 else ""
    if fmt == "ideographZodiac":
        return "子丑寅卯辰巳午未申酉戌亥"[value - 1] if 1 <= value <= 12 else ""
    if fmt == "none":
        return ""
    return ""


def _letters(value: int) -> str:
    if value < 1:
        return ""
    out = ""
    while value > 0:
        value, rem = divmod(value - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def _roman(value: int) -> str:
    if not 1 <= value <= 3999:
        return ""
    out = []
    for number, glyph in _ROMAN:
        while value >= number:
            out.append(glyph)
            value -= number
    return "".join(out)


def _chinese(value: int) -> str:
    if not 1 <= value <= 999:
        return ""
    hundreds, rest = divmod(value, 100)
    tens, ones = divmod(rest, 10)
    out = ""
    if hundreds:
        out += _CN_DIGITS[hundreds] + "百"
    if tens:
        if tens == 1 and not hundreds:
            out += "十"
        else:
            out += _CN_DIGITS[tens] + "十"
    elif hundreds and ones:
        out += "零"
    if ones:
        out += _CN_DIGITS[ones]
    return out


def _circled(value: int) -> str:
    if 1 <= value <= 20:
        return chr(0x2460 + value - 1)
    if 21 <= value <= 35:
        return chr(0x3251 + value - 21)
    if 36 <= value <= 50:
        return chr(0x32B1 + value - 36)
    return ""
