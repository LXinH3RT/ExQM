"""MTEF（MathType 公式）→ LaTeX 的解析与守卫。

## 这组测试对应的问题

老版 MathType 把公式存成 OLE 对象而非 Word 的 `m:oMath`。
`docx_to_bundle.py` 原本只认 `m:oMath`，于是这类文档的公式**静默消失**：
实测一份 187 个公式的试卷产出 0 个公式，`content_format` 仍标 `text`。

真实数据：某试卷库里 537 个含公式的 docx，公式对象上万。
其中 MTEF v3（Equation Editor 3.x）与 v5（MathType 4.0+）各占约一半，
两种记录布局完全不同，必须分别实现。

## 为什么走 MTEF 而不是渲染 WMF 预览图

公式旁边有 Word 存的 WMF 预览图，但它**只有 Windows 能正确渲染**：

- PyMuPDF 直接打不开 WMF；
- Pillow 部分字符重叠（617/2209 样本宽高比错乱）；
- libwmf（macOS 可装）会静默丢可伸缩括号——把 `sin(π/6-2α)` 画成
  `sin π/6-2α`，数学意义就变了。

MTEF 是公式本体，纯字节，任何平台都能读。实测 9562 个真实公式：
产出 LaTeX 98%（v3 99%、v5 97%），单条 0.2 ms。
"""
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

import mtef  # noqa: E402
import ole_formula  # noqa: E402
import wmf_render  # noqa: E402


def _cfb_with_stream(name: str, payload: bytes) -> bytes:
    """造一个只含单个流的极简 CFB。

    扇区布局（512 字节/扇区，64 字节/迷你扇区）：
        扇区 0 = 迷你流（Root Entry 的数据）
        扇区 1 = 目录
        扇区 2 = MiniFAT
        扇区 3 = FAT

    为什么必须走迷你流：小于 4096 字节的流一律存进迷你流，
    而 `Equation Native` 中位数只有 254 字节——公式数据的**全部内容**
    都在这条分支里。只实现 FAT 主链，等于一个公式都取不到。
    """
    sector = 512
    mini_size = 64
    mini_cutoff = 4096

    mini_sectors = (len(payload) + mini_size - 1) // mini_size
    ministream = payload + b"\x00" * (mini_sectors * mini_size - len(payload))
    ministream += b"\x00" * (sector - len(ministream))

    minifat = [i + 1 for i in range(mini_sectors)]
    minifat[-1] = 0xFFFFFFFE
    minifat += [0xFFFFFFFF] * (sector // 4 - len(minifat))
    minifat_bytes = struct.pack("<%dI" % (sector // 4), *minifat)

    dir_entries = bytearray()
    for entry_name, obj_type, start, size in (
            ("Root Entry", 5, 0, len(ministream)),
            (name, 2, 0, len(payload))):
        raw = entry_name.encode("utf-16-le") + b"\x00\x00"
        entry = bytearray(128)
        entry[:len(raw)] = raw
        struct.pack_into("<H", entry, 0x40, len(raw))
        entry[0x42] = obj_type
        struct.pack_into("<I", entry, 0x74, start)
        struct.pack_into("<Q", entry, 0x78, size)
        dir_entries.extend(entry)
    dir_entries.extend(b"\x00" * (sector - len(dir_entries)))

    fat = [0xFFFFFFFE, 0xFFFFFFFE, 0xFFFFFFFE, 0xFFFFFFFD]
    fat += [0xFFFFFFFF] * (sector // 4 - len(fat))
    fat_bytes = struct.pack("<%dI" % (sector // 4), *fat)

    header = bytearray(512)
    header[:8] = ole_formula.CFB_SIGNATURE
    struct.pack_into("<H", header, 0x1E, 9)
    struct.pack_into("<H", header, 0x20, 6)
    struct.pack_into("<I", header, 0x2C, 1)
    struct.pack_into("<I", header, 0x30, 1)
    struct.pack_into("<I", header, 0x38, mini_cutoff)
    struct.pack_into("<I", header, 0x3C, 2)
    struct.pack_into("<I", header, 0x40, 1)
    struct.pack_into("<I", header, 0x44, 0xFFFFFFFE)
    struct.pack_into("<I", header, 0x48, 0)
    struct.pack_into("<109I", header, 0x4C, 0, *([0xFFFFFFFF] * 108))

    return (bytes(header) + ministream + bytes(dir_entries)
            + minifat_bytes + fat_bytes)


def test_cfb_reads_mini_stream():
    """小于 4096 字节的流必须能从迷你流里读出来。

    这是最容易被写错的分支：正常实现只读 FAT 主链，MiniFAT 会被漏掉，
    而公式流的**全部数据**都在迷你流里，漏掉就等于一个公式都取不到。
    """
    payload = b"MTEF" + bytes(range(40))
    cfb = _cfb_with_stream("Equation Native", payload)
    assert ole_formula.CompoundFile(cfb).read_stream("Equation Native") == payload


def test_split_eq_header_strips_28_bytes():
    """`Equation Native` 前 28 字节是 EQNOLEFILEHDR，不是 MTEF。

    布局：cbHdr(2) version(4) cf(2) cbObject(4) reserved(16) = 28 字节。
    少算任何一段，后面整条记录流都会错位。
    """
    mtef_data = b"\x05\x01\x00\x06\x09" + b"\x00" * 20
    header = struct.pack("<HIHI", 28, 0x20000, 0, len(mtef_data)) + b"\x00" * 16
    assert len(header) == 28
    assert ole_formula.split_eq_header(header + mtef_data) == mtef_data


def test_split_eq_header_rejects_bad_header():
    """头长度不对就不要硬解——否则后面全是错位的垃圾数据。"""
    assert ole_formula.split_eq_header(b"\x00" * 40) is None
    assert ole_formula.split_eq_header(b"short") is None


def test_non_cfb_is_not_formula():
    """不是 CFB 就不能当公式，也不能抛异常打断整批。"""
    assert ole_formula.read_equation_native(b"not a compound file") is None
    assert not ole_formula.is_math_ole(b"PK\x03\x04rest")
    assert ole_formula.is_math_ole(b"\xd0\xcf\x11\xe0") is False


def test_space_commands_prevents_broken_macros():
    """`\\forall x` 不能解成 `\\forallx`。

    实测 `\\forall x\\in R` 会解成 `\\forallx\\inR`，KaTeX 把 `\\forallx`
    当成未定义命令直接报错。这类结果结构上「合法」，守卫拦不住。
    """
    fixed = mtef._space_commands(r"\forallx\inR")
    assert r"\forall " in fixed
    assert r"\in " in fixed
    assert mtef._space_commands(r"2\alpha+3") == r"2\alpha+3"
    assert mtef._space_commands(r"sin(x)") == r"sin(x)"


def test_validity_gate_rejects_broken_structures():
    """结构可疑的结果必须判不可信，不能当成公式放行。

    对考试题来说，**错公式比缺公式危险得多**：用户扫一眼看到有内容就过了，
    组卷印出来才发现错。实测有一类公式，记录流偏移一个字节就能解出
    结构完整、毫无报错的结果，含义却完全不同
    （`P(√3/2, 1/2)` 解成 `P(\\frac{\\sqrt{3}2}{}())`）。
    """
    for bad in (r"\frac{}{2}", r"\sqrt{}", r"x()", r"x<4\{\}",
                r"\left(x\right", "", "a{"):
        assert not mtef._looks_valid(bad), f"应判不可信：{bad!r}"
    for good in (r"\frac{1}{2}", r"\sqrt{3}", r"x^{2}+1",
                 r"\{x|-3<x<3\}", r"\sin(\frac{\pi}{6}-2\alpha)"):
        assert mtef._looks_valid(good), f"不应误杀：{good!r}"


def test_strip_leading_residue_is_iterative():
    """开头残留要反复清到稳定。

    实测 `Ȁ()\\{a_{n}`：先清 `Ȁ` 才露出 `()`，再清才露出正文。
    只清一遍会留下 `()` 让守卫把整条判掉——实测 108 个公式因此丢失。
    """
    assert mtef._strip_leading_residue("\u0200()f(x)=1") == "f(x)=1"
    assert mtef._strip_leading_residue("\u0200()") == ""
    assert mtef._strip_leading_residue(r"\{a_{n}") == r"\{a_{n}"


def test_balance_escaped_braces():
    """被截断的集合括号要补齐。

    实测 `\\{n\\in Z|-1` ——开头有 `\\{`，结尾的 `\\}` 丢了，因为记录流
    末尾的 `END` 缺失。这种「只缺右边」可以安全补齐。
    """
    assert mtef._balance_escaped_braces(r"\{n\in Z|-1") == r"\{n\in Z|-1\}"
    assert mtef._balance_escaped_braces(r"\{a\}") == r"\{a\}"
    assert mtef._balance_escaped_braces(r"a") == r"a"


def test_fraction_slots_handles_nested_line():
    """分数只有一行、里面再套一行时，嵌套那行是分母。

    实测 `x²/a²+y²/b²=1` 全系列都是这个形态：
    存成 `line[ x, ^{2}, line(4) ]`，外层除嵌套行之外是分子。
    按「取前两个 line」处理会得到 `\\frac{x^{2}4}{}`。
    """
    frac = mtef.Node("tmpl")
    frac.selector = 11
    outer = mtef.Node("line")
    ch_x = mtef.Node("char")
    ch_x.code = 0x78
    inner = mtef.Node("line")
    ch_4 = mtef.Node("char")
    ch_4.code = 0x34
    inner.children.append(ch_4)
    outer.children.extend([ch_x, inner])
    frac.children.append(outer)

    numer, denom = mtef._fraction_slots(frac)
    assert numer == "x"
    assert denom == "4"


def test_fix_matrix_fences():
    """矩阵里的 `\\{` 是围栏元数据，两个位置都要清。

    实测 `f(x)=\\begin{matrix}...x\\ge1 & \\{\\end{matrix}` ——
    `\\{` 落在 `&` 之后、`\\end{matrix}` 之前。
    """
    a = mtef._fix_matrix_fences(r"\begin{matrix}a & \{\end{matrix}")
    assert r"\{" not in a
    b = mtef._fix_matrix_fences(r"\begin{matrix}a\end{matrix}\{")
    assert not b.endswith(r"\{")
    keep = mtef._fix_matrix_fences(r"\begin{matrix}a & b\end{matrix}")
    assert keep == r"\begin{matrix}a & b\end{matrix}"


def test_parse_does_not_raise_on_garbage():
    """垃圾字节不能让整批导入挂掉。

    MTEF 没有公开的完整规范，各生成器写法有差异；解析器必须容错，
    半个公式也比中断整批好。
    """
    for payload in (b"", b"\x00", b"\x05", b"\xff" * 30,
                    b"\x05\x01\x00\x06\x09" + b"\x99" * 50):
        assert isinstance(mtef.to_latex(payload), str)


def test_v3_char_reads_16bit_mtcode():
    """v3 的 CHAR 是 tag + 字体(1) + MTCode(2)，字符码 16 位。

    早先按「字体只在选项位置位时才存在」处理，把 `0x83`（字体索引）
    当成了 MTCode 高位，于是 `s` 解成 `0x7381`——整条流从这里错位。
    """
    body = bytearray()
    body.append(0x0A)
    body.append(0x01)
    for ch in b"sin":
        body.append(0x02)
        body.append(0x81)
        body.extend(struct.pack("<H", ch))
    body.append(0x00)
    data = bytes([3, 1, 1, 3, 30]) + bytes(body)
    assert "sin" in mtef.to_latex(data)


def test_greek_codepoints_do_not_index_error():
    """希腊字母必须按码位查表，不能用列表下标。

    早先用 `GREEK_LOWER[code - 0x03B1]`，而列表只有 24 项、码位区间有 25 个
    （漏了 final sigma U+03C2）。于是任何含 `0x03C2` 及之后字母的公式都会
    `IndexError` 把整批导入打断——实测 9562 个公式里有一批因此直接崩溃。
    """
    for code in range(0x0391, 0x03AA):
        assert isinstance(mtef._char_to_latex(code), str)
    for code in range(0x03B1, 0x03CA):
        assert isinstance(mtef._char_to_latex(code), str)
    assert mtef._char_to_latex(0x03C0) == r"\pi"
    assert mtef._char_to_latex(0x03C9) == r"\omega"


def test_to_latex_never_raises():
    """任何字节都不能让 `to_latex` 抛异常。

    批量导入几千个公式，一次未捕获异常就会让整批中断。
    这条是兜底断言：即使内部有未预期的 IndexError/KeyError，
    也必须降级成空串由上层放占位符。
    """
    import random

    rng = random.Random(20261205)
    for _ in range(200):
        n = rng.randint(0, 80)
        payload = bytes(rng.randrange(256) for _ in range(n))
        assert isinstance(mtef.to_latex(payload), str)
        assert isinstance(mtef.to_latex(b"\x05\x01\x00\x06\x09" + payload), str)
        assert isinstance(mtef.to_latex(b"\x03\x01\x01\x03\x1e" + payload), str)


def test_wmf_size_reads_placeable_header():
    """placeable 头里的 bbox 是渲染基准，取值不能错位。"""
    header = bytearray(22)
    header[:4] = wmf_render.PLACEABLE_KEY
    struct.pack_into("<hhhh", header, 6, 0, 0, 4868, 1199)
    assert wmf_render.wmf_size(bytes(header)) == (4868, 1199)


def test_wmf_size_rejects_degenerate():
    """宽高为 0 的头不能当成有效尺寸，否则会创建 0 像素位图。"""
    header = bytearray(22)
    header[:4] = wmf_render.PLACEABLE_KEY
    struct.pack_into("<hhhh", header, 6, 0, 0, 0, 0)
    assert wmf_render.wmf_size(bytes(header)) is None


def test_non_windows_renders_nothing():
    """非 Windows 上渲染器必须返回 None 而不是抛异常。

    调用方据此降级：MTEF 优先，拿不到才退回图片，再不行放占位符。
    抛异常会让整批导入中断。
    """
    if wmf_render.IS_WINDOWS:
        pytest.skip("仅在非 Windows 上有意义")
    assert wmf_render.render_wmf(b"\x01\x00\x09\x00") is None
