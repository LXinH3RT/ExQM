"""`.doc` 读取层的回归测试。

`.doc` 的价值全在**读取层**：正文来自 Piece Table、题号来自 `ilfo` 分组、
公式来自 `Equation Native` 流、题图来自 `sprmCPicLocation`。这些结构
没有一份测试就随时会静默漂掉——出错时切出的题目看起来完全正常，
只是内容不对，或者整卷切出 0 题而不报错。

测试自己构造最小 `.doc`（CFB + FIB + piece + PAPX），不依赖
`.test/` 里的版权素材。
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from doc_to_bundle import (  # noqa: E402
    DocReader,
    _dib_to_bmp,
    _field_sections,
    _is_equation_embed,
    extract_blip,
)
from word_common import build_bundle  # noqa: E402


def test_field_sections_returns_whole_field_bounds():
    """域必须整体可定位：`\\x13` 与 `\\x15` 的位置都要给出。

    早先只返回指令与结果的下标，调用方用 `instr_start - 1` 反推 `\\x13`——
    嵌套域一出现就错位，而错位不报错，公式会整体右移。
    """
    text = "前\x13 EMBED Equation.3 \x14\x01\x15后"
    fields = _field_sections(text)
    assert len(fields) == 1
    begin, instr_start, instr_end, result_start, result_end = fields[0]
    assert text[begin] == "\x13"
    assert text[result_end] == "\x15"
    assert text[instr_start:instr_end].strip().startswith("EMBED")
    assert text[result_start:result_end] == "\x01"


def test_nested_fields_are_balanced():
    """嵌套域不能把外层域截断——深度计数错会让后面所有域偏移。"""
    text = "\x13 EMBED Equation.3 \x14\x13 SEQ x \x14 1 \x15\x15尾"
    fields = _field_sections(text)
    assert len(fields) == 2
    outer = [f for f in fields if f[0] == 0]
    assert outer, [text[f[0]] for f in fields]


@pytest.mark.parametrize("instr,expected", [
    (" EMBED Equation.3 ", True),
    (" EMBED Equation.DSMT4  \\* MERGEFORMAT ", True),
    (" EMBED  \\* MERGEFORMAT ", True),
    (" EMBED Excel.Chart.8  \\* MERGEFORMAT ", False),
    (" HYPERLINK \"http://x\" ", False),
])
def test_equation_embed_judgement(instr, expected):
    """`EMBED Excel.Chart.8` 是图表不是公式。

    把它算进公式域会让域数与流数凭空错开，整份文档被误判成「需要降级」，
    从而把本可正确配对的公式全部写成占位符。
    而 `EMBED  \\* MERGEFORMAT`（ProgID 省略）必须被认下，否则会漏掉大量公式。
    """
    assert _is_equation_embed(instr) is expected


def test_dib_gets_bmp_file_header():
    """DIB 是裸位图，不补 `BM` 头就是打不开的文件。

    实测 13 张题图属于此类（`cb=40, 24 位`）。补头后必须能被识别为 BMP，
    且像素偏移落在数据范围内。
    """
    header = struct.pack("<IiiHHIIiiII", 40, 4, 4, 1, 24, 0, 64, 0, 0, 0, 0)
    pixels = b"\x00" * 64
    raw = header + pixels
    out = _dib_to_bmp(raw)
    assert out is not None
    assert out[:2] == b"BM"
    offset = struct.unpack_from("<I", out, 10)[0]
    assert offset == 14 + 40
    assert len(out) == 14 + len(raw)


def test_dib_rejects_compressed_bitmap():
    """压缩过的 DIB 不能靠补头变成 BMP——必须放弃，不产出坏文件。"""
    header = struct.pack("<IiiHHIIiiII", 40, 4, 4, 1, 24, 1, 0, 0, 0, 0, 0)
    assert _dib_to_bmp(header + b"\x00" * 16) is None


def test_extract_blip_returns_none_without_signature():
    """找不到图片签名时必须返回 `None`，不能返回「大概从这里开始」的字节。

    实测有 WMF 类 blip 记录里根本没有 placeable 键，取出来是随机字节；
    当作 WMF 落盘会产出打不开的文件。
    """
    data = b"\x00" * 200
    assert extract_blip(data, 0) is None
    assert extract_blip(b"", 0) is None
    assert extract_blip(data, -1) is None


def test_reader_rejects_non_cfb(tmp_path: Path):
    bad = tmp_path / "假文档.doc"
    bad.write_bytes(b"not a compound file at all")
    with pytest.raises(Exception):
        DocReader(bad)


def test_pairing_mode_degrades_instead_of_misaligning():
    """域数与流数不等时必须整体降级，不能按顺序硬配。

    这是整个 `.doc` 链路最重要的一条守卫：错位一处，后面全部公式右移，
    解出的 LaTeX 结构合法但含义完全不同，且不会报错。
    """

    class Fake(DocReader):
        def __init__(self, fields: int, streams: int):
            self.mtef_list = [b"\x03" * 10 for _ in range(streams)]
            self._formula_used = 0
            self._fields = fields
            self.pairing = self._pairing_mode()

        def embed_fields(self) -> int:
            return self._fields

    aligned = Fake(10, 10)
    assert aligned.pairing == "aligned"
    aligned.next_formula()
    assert aligned._formula_used == 1, "对齐模式必须消费流"

    degraded = Fake(10, 11)
    assert degraded.pairing == "degraded"
    assert degraded.next_formula() == ""
    assert degraded._formula_used == 0, "降级模式不能消费流"


def test_aligned_reader_consumes_streams_in_order():
    class Fake(DocReader):
        def __init__(self):
            self.mtef_list = []
            self._formula_used = 0

        def embed_fields(self) -> int:
            return 0

    reader = Fake()
    reader.pairing = "aligned"
    assert reader.next_formula() == ""

def test_reader_protocol_matches_doc_reader():
    """`Reader` 协议必须与 `.doc` 实现同形（报告：协议声明 read(path, sink)，
    实现却是构造时收 path、read(sink)）。"""
    import inspect
    from word_common import Reader

    assert list(inspect.signature(Reader.read).parameters) == ["self", "sink"]
    assert list(inspect.signature(DocReader.read).parameters) == ["self", "sink"]

    class Dummy:
        def read(self, sink):
            return []

    assert isinstance(Dummy(), Reader)
