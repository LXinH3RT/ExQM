"""把 `.doc`（Word 97-2003）读成与 `.docx` 同构的 `Para` 流。

切题、拆选项、判题型全部复用 `word_common`，本模块只做读取。
两种格式的差别只在读取层，读出来之后的行为必须一致。

## 正文：FIB → Clx → PlcPcd → piece

正文不是连续存储的，而是 `Piece Table`：每个 piece 给出 `(cp 区间, fc, 是否压缩)`。
`fc` 的 bit30 表示该 piece 是 8 位（cp1252）还是 16 位（UTF-16LE）。
实测 667 份文档全部可读，46 份多 piece 文档也正常。

## 题号：不在文件里，必须按编号组复原

这是 `.doc` 侧最关键、也最容易走错的一步。**题号在文件中根本不存在**：

- 正文里 **0 份**文档带字面题号（667 份全查）；
- `PlfLst` 的 `rgLvl` 数组在这批文件里恒为空（实测 665/665 份
  `lcb == 2 + 28 × cLst` 精确成立），所以拿不到 `lvlText`，无从「渲染」题号；
- 题号是 Word 显示时按列表定义生成的，属于纯显示态。

若照 `.docx` 的做法去找 `lvlText` 再渲染，会得到 0 个题号，整卷切出 0 题。

真正可用的是 **`ilfo` 分组**：PAPX 的 `sprmPIlfo` 给出列表实例号，
同一实例号下的段落属于同一列表，**组内出现顺序就是序号**。
实测这些组恰好对应卷面结构：

| ilfo 组 | 段落角色 | 实测 |
|---|---|---|
| 大题标题组 | 「选择题：本大题共 12 小题」 | 3 段（每节 1 段） |
| 题目组 | 题干开头 | 16 段（= 题目数） |
| 选项组 | `A．…B．…` 被单独编号 | 少量 |

所以复原方式是：对每个 `ilfo` 组独立计数，把序号写成 `N．` 前缀注入
`Para.prefix`，拼进题干段落——与 `.docx` 注入 `prefix` 的位置完全相同。
大题标题组不注入（`is_section_heading` 会拦住它），选项组也不注入
（选项由 `split_options` 处理，前缀会破坏它的「行首」判定）。

## 公式：域数 ≈ 流数，按顺序消费

正文里每个公式是 `\\x13 EMBED ... \\x14 \\x01 \\x15` 域，本体是根存储下的
`Equation Native` 流（一个文件里几百上千个同名流）。实测抽检的文档
域数与流数**完全相等**，所以按出现顺序一一对应。

域数与流数不等时按方案文档写死的降级规则处理，**不按「看起来像」猜**：
错位一处，后面全部公式错位且不报错，这与 `mtef.py` 记录的风险同源。
"""
from __future__ import annotations

import json
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import mtef  # noqa: E402
import ole_formula  # noqa: E402
import revsheaf_prep  # noqa: E402
from word_common import (  # noqa: E402
    FORMULA_PLACEHOLDER,
    AssetSink,
    Para,
    build_bundle,
)

SPRM_PILFO = 0x460B
SPRM_PILVL = 0x260A
SPRM_CPIC_LOCATION = 0x6A03

FIELD_BEGIN = "\x13"
FIELD_SEP = "\x14"
FIELD_END = "\x15"
FIELD_RESULT_PIC = "\x01"

PARA_MARK = "\r"
CELL_MARK = "\x07"

FC_COMPRESSED = 0x40000000
FC_MASK = 0x3FFFFFFF

BLIP_TYPES = {
    0xF01A: ("emf", "emf"),
    0xF01B: ("wmf", "wmf"),
    0xF01C: ("pict", "pict"),
    0xF01D: ("jpg", "jpeg"),
    0xF01E: ("png", "png"),
    0xF01F: ("bmp", "dib"),
    0xF029: ("tif", "tiff"),
}

_OFFICEART_CONTAINERS = {0xF000, 0xF001, 0xF002, 0xF003, 0xF004, 0xF005, 0xF009}
_WMF_PLACEABLE = b"\xd7\xcd\xc6\x9a"


class Fib:
    """`WordDocument` 流头部的文件信息块。"""

    def __init__(self, wd: bytes):
        if len(wd) < 32:
            raise ValueError("WordDocument 流过短")
        self.w_ident, self.n_fib = struct.unpack_from("<HH", wd, 0)
        self.flags = struct.unpack_from("<H", wd, 0x0A)[0]
        self.f_complex = bool(self.flags & 0x0004)
        self.f_encrypted = bool(self.flags & 0x0100)
        self.f_which_tbl = bool(self.flags & 0x0200)

        csw = struct.unpack_from("<H", wd, 0x20)[0]
        off = 0x22 + csw * 2
        cslw = struct.unpack_from("<H", wd, off)[0]
        off += 2
        self.lw = struct.unpack_from("<%di" % cslw, wd, off)
        off += cslw * 4
        self.cb_fclcb = struct.unpack_from("<H", wd, off)[0]
        off += 2
        self.fclcb = struct.unpack_from("<%dI" % (self.cb_fclcb * 2), wd, off)

    @property
    def ccp_text(self) -> int:
        try:
            return self.lw[3]
        except IndexError:
            return 0

    def pair(self, index: int) -> tuple[int, int]:
        at = index * 2
        if at + 1 >= len(self.fclcb):
            return 0, 0
        return self.fclcb[at], self.fclcb[at + 1]


class Piece:
    __slots__ = ("cp_start", "cp_end", "fc", "compressed")

    def __init__(self, cp_start: int, cp_end: int, fc: int, compressed: bool):
        self.cp_start = cp_start
        self.cp_end = cp_end
        self.fc = fc
        self.compressed = compressed


def read_pieces(cfb: ole_formula.CompoundFile, fib: Fib) -> list[Piece]:
    """读 `Clx` 里的 `PlcPcd`，切出 piece 表。

    `Clx` 是 `Prc` 序列后跟一个 `Pcdt`：`0x01` 是 Prc（跳过），
    `0x02` 才是 Pcdt（里面是 `PlcPcd`）。只找最后一个 `0x02`。
    """
    table = cfb.read_stream("1Table" if fib.f_which_tbl else "0Table")
    if table is None:
        raise ValueError("缺少 table 流")
    fc_clx, lcb_clx = fib.pair(33)
    if not lcb_clx:
        return []
    clx = table[fc_clx:fc_clx + lcb_clx]
    i, pcdt = 0, None
    while i < len(clx):
        token = clx[i]
        if token == 1:
            if i + 3 > len(clx):
                break
            cb = struct.unpack_from("<H", clx, i + 1)[0]
            i += 3 + cb
        elif token == 2:
            if i + 5 > len(clx):
                break
            lcb = struct.unpack_from("<I", clx, i + 1)[0]
            pcdt = clx[i + 5:i + 5 + lcb]
            break
        else:
            break
    if pcdt is None or len(pcdt) < 4:
        return []
    count = (len(pcdt) - 4) // 12
    if count <= 0:
        return []
    cps = struct.unpack_from("<%dI" % (count + 1), pcdt, 0)
    base = (count + 1) * 4
    pieces = []
    for k in range(count):
        fc_raw = struct.unpack_from("<I", pcdt, base + k * 8 + 2)[0]
        pieces.append(Piece(cps[k], cps[k + 1], fc_raw & FC_MASK,
                            bool(fc_raw & FC_COMPRESSED)))
    return pieces


def piece_text(wd: bytes, piece: Piece) -> str:
    length = piece.cp_end - piece.cp_start
    if length <= 0:
        return ""
    if piece.compressed:
        return wd[piece.fc:piece.fc + length].decode("cp1252", "replace")
    return wd[piece.fc:piece.fc + length * 2].decode("utf-16-le", "replace")


def read_body(wd: bytes, pieces: list[Piece], ccp_text: int) -> str:
    """拼出正文，并按 `ccpText` 截断（其后是脚注/页眉等其它文字流）。"""
    out = []
    for piece in pieces:
        if piece.cp_start >= ccp_text:
            break
        out.append(piece_text(wd, piece))
    text = "".join(out)
    return text[:ccp_text] if ccp_text else text


def _fc_to_cp(pieces: list[Piece], fc: int) -> int | None:
    for piece in pieces:
        step = 1 if piece.compressed else 2
        span = (piece.cp_end - piece.cp_start) * step
        if piece.fc <= fc < piece.fc + span:
            return piece.cp_start + (fc - piece.fc) // step
    return None


def _parse_sprm_ilfo(grpprl: bytes) -> tuple[int, int] | None:
    """在 PAPX 的 grpprl 里找 `ilfo` 与 `ilvl`。

    `sprmPIlfo` 的 spra 是 5（2 字节操作数），实测操作数里前 1 字节是保留位、
    后 2 字节才是 `ilfo`，所以取末尾两字节。
    """
    ilfo = None
    ilvl = 0
    i = 0
    while i + 2 <= len(grpprl):
        sprm = struct.unpack_from("<H", grpprl, i)[0]
        spra = (sprm >> 13) & 0x7
        i += 2
        if spra in (0, 1):
            size = 1
        elif spra in (2, 4, 5):
            size = 2
        elif spra == 3:
            size = 4
        elif spra == 6:
            if i >= len(grpprl):
                break
            size = grpprl[i] + 1
        else:
            size = 3
        if i + size > len(grpprl):
            break
        if sprm == SPRM_PILFO and size >= 2:
            ilfo = grpprl[i + size - 2] | (grpprl[i + size - 1] << 8)
        elif sprm == SPRM_PILVL and size >= 1:
            ilvl = grpprl[i]
        i += size
    if ilfo is None:
        return None
    return ilfo, ilvl


def read_papx(cfb, wd: bytes, fib: Fib) -> list[tuple[int, int, bytes]]:
    """读 `PlcfbtePapx` → FKP 页，返回 `[(fc_start, fc_end, grpprl)]`。

    FKP 页 512 字节：前 `(crun+1)*4` 是 `rgfc`，随后每段 13 字节的 `BX`，
    末字节是 `crun`（`0xFF` 表示该页不属于本文档）。
    `BX` 的 `bOffset` 是到 grpprl 的 word 偏移；首字节 `cb` 为 0 时，
    长度在下两字节（×2），且 grpprl 前 2 字节是 `istd`，要剥掉。
    """
    table = cfb.read_stream("1Table" if fib.f_which_tbl else "0Table")
    fc, lcb = fib.pair(13)
    if not lcb:
        return []
    plc = table[fc:fc + lcb]
    if len(plc) < 8:
        return []
    count = (len(plc) - 4) // 8
    if count <= 0:
        return []
    pns = struct.unpack_from("<%dI" % count, plc, (count + 1) * 4)
    out: list[tuple[int, int, bytes]] = []
    for pn_raw in pns:
        page_off = (pn_raw & 0x3FFFFF) * 512
        page = wd[page_off:page_off + 512]
        if len(page) < 512:
            continue
        crun = page[511]
        if crun == 0xFF or (crun + 1) * 4 + crun * 13 > 511:
            continue
        rgfc = struct.unpack_from("<%dI" % (crun + 1), page, 0)
        base = (crun + 1) * 4
        for k in range(crun):
            off = page[base + k * 13]
            grpprl = b""
            if off:
                at = off * 2
                if at + 1 < 511:
                    cb = page[at]
                    if cb == 0:
                        cb = page[at + 1] * 2
                        raw = page[at + 2:at + 2 + cb]
                    else:
                        raw = page[at + 1:at + 1 + cb * 2 - 1]
                    if len(raw) >= 2:
                        grpprl = raw[2:]
            out.append((rgfc[k], rgfc[k + 1], grpprl))
    return out


_EMBED_FIELD = re.compile(r"\x13\s*EMBED", re.IGNORECASE)


def _field_sections(text: str) -> list[tuple[int, int, int, int, int]]:
    """把正文里的域切出来。

    返回 `[(begin, instr_start, instr_end, result_start, result_end)]`，
    其中 `begin` 是 `\\x13` 的位置、`result_end` 是 `\\x15` 的位置。
    调用方靠这两个位置把域**整体**从文字流里替换掉。

    Word 域是 `\\x13 指令 \\x14 结果 \\x15`，可以嵌套，用深度计数配平。
    没有 `\\x14` 的域（只有指令、没有结果）跳过：它不占公式位。
    """
    out = []
    stack: list[dict] = []
    for index, ch in enumerate(text):
        if ch == FIELD_BEGIN:
            stack.append({"begin": index, "instr_start": index + 1,
                          "sep": None})
        elif ch == FIELD_SEP:
            if stack:
                stack[-1]["sep"] = index
        elif ch == FIELD_END:
            if not stack:
                continue
            opened = stack.pop()
            if opened["sep"] is None:
                continue
            out.append((opened["begin"], opened["instr_start"], opened["sep"],
                        opened["sep"] + 1, index))
    return out


def read_chpx(cfb, wd: bytes, fib: Fib) -> list[tuple[int, int, bytes]]:
    """读 `PlcfbteChpx` → CHPX FKP 页，返回 `[(fc_start, fc_end, chpx)]`。

    CHPX FKP 与 PAPX 布局不同：`rgfc[crun+1] | rgb[crun] | … | crun`，
    每段的 `rgb` 只有一个字节 `bOffset`（指向 word 偏移），
    长度由该偏移处的首字节 `cb` 给出。
    """
    table = cfb.read_stream("1Table" if fib.f_which_tbl else "0Table")
    fc, lcb = fib.pair(12)
    if not lcb:
        return []
    plc = table[fc:fc + lcb]
    if len(plc) < 8:
        return []
    count = (len(plc) - 4) // 8
    if count <= 0:
        return []
    pns = struct.unpack_from("<%dI" % count, plc, (count + 1) * 4)
    out: list[tuple[int, int, bytes]] = []
    for pn_raw in pns:
        page_off = (pn_raw & 0x3FFFFF) * 512
        page = wd[page_off:page_off + 512]
        if len(page) < 512:
            continue
        crun = page[511]
        if crun == 0xFF or (crun + 1) * 4 + crun > 511:
            continue
        rgfc = struct.unpack_from("<%dI" % (crun + 1), page, 0)
        base = (crun + 1) * 4
        for k in range(crun):
            cb = page[base + k]
            chpx = b""
            if cb:
                at = cb * 2
                if at < 511:
                    length = page[at]
                    chpx = page[at + 1:at + 1 + length]
            out.append((rgfc[k], rgfc[k + 1], chpx))
    return out


def _sprm_pic_locations(grpprl: bytes) -> list[int]:
    """在 CHPX 里找 `sprmCPicLocation`（0x6A03），返回 `Data` 流内的偏移。"""
    values = []
    i = 0
    while i + 2 <= len(grpprl):
        sprm = struct.unpack_from("<H", grpprl, i)[0]
        spra = (sprm >> 13) & 0x7
        i += 2
        if spra in (0, 1):
            size = 1
        elif spra in (2, 4, 5):
            size = 2
        elif spra == 3:
            size = 4
        elif spra == 6:
            if i >= len(grpprl):
                break
            size = grpprl[i] + 1
        else:
            size = 3
        if i + size > len(grpprl):
            break
        if sprm == SPRM_CPIC_LOCATION and size >= 4:
            values.append(struct.unpack_from("<i", grpprl, i)[0])
        i += size
    return values


def _officeart_walk(buf: bytes, lo: int, hi: int):
    """遍历 OfficeArt 记录，产出 `(ver, instance, rtype, data_off, data_len)`。"""
    i = lo
    while i + 8 <= hi:
        vi, rtype, length = struct.unpack_from("<HHI", buf, i)
        start = i + 8
        end = start + length
        if end > hi:
            return
        yield vi & 0xF, (vi >> 4) & 0xFFF, rtype, start, length
        if rtype in _OFFICEART_CONTAINERS and length >= 8:
            yield from _officeart_walk(buf, start, end)
        i = end


def extract_blip(data: bytes, pic_off: int) -> tuple[str, bytes] | None:
    """从 `Data` 流的一个 PICF 里取出图片字节，返回 `(扩展名, 字节)`。

    ## 为什么偏移不能写死

    Blip 记录的 `recInstance` 编码 UID 个数（1 或 2 个 16 字节 `rgbUid`），
    metafile 类还带 34 字节 `mfHeader`，同一文件里既有偏移 61 也有 110。
    按「FBSE 头之后直接是图片字节」取，签名 **0/4428** 全不匹配；
    改为在记录边界内按文件签名定位后是 **7009/7013**。

    ## 为什么 WMF 要先解压

    有两份文档的 blip WMF **整体被 zlib 压缩**（payload 以 `78 9c` 开头），
    解压后才是标准的 `01 00 09 00`。不先解压就拿到随机字节，
    看起来像「WMF 损坏」。
    """
    if not data or pic_off < 0 or pic_off + 8 > len(data):
        return None
    lcb, cb_header = struct.unpack_from("<IH", data, pic_off)
    end = min(pic_off + lcb, len(data))
    for _ver, _inst, rtype, start, length in _officeart_walk(
            data, pic_off + cb_header, end):
        if rtype != 0xF007 or length < 36:
            continue
        name_len = data[start + 33]
        blip_off = start + 36 + name_len
        if blip_off + 8 > end:
            continue
        _vi, blip_rt, blip_len = struct.unpack_from("<HHI", data, blip_off)
        lo = blip_off + 8
        hi = min(lo + blip_len, end)
        if blip_rt not in BLIP_TYPES:
            continue
        ext, _label = BLIP_TYPES[blip_rt]
        payload = _locate_payload(data, lo, hi, blip_rt)
        if payload is None:
            return None
        return ext, payload
    return None


def _locate_payload(data: bytes, lo: int, hi: int, blip_rt: int) -> bytes | None:
    """在 blip 记录边界内按文件签名定位图片字节起点。

    **找不到签名就返回 `None`，不返回「大概是从这里开始」的字节。**
    实测有 WMF 类 blip 记录里根本没有 placeable 键、也没有 `01 00 09 00`
    头（取出来是随机字节）。把它当作 WMF 落盘会产出打不开的文件——
    宁可让该处标 `[图]` 由人工补，也不留下一堆损坏的图片。
    """
    if blip_rt == 0xF01E:
        at = data.find(b"\x89PNG\r\n\x1a\n", lo, hi)
        return data[at:hi] if at >= 0 else None
    if blip_rt == 0xF01D:
        at = data.find(b"\xff\xd8\xff", lo, hi)
        return data[at:hi] if at >= 0 else None
    if blip_rt == 0xF01A:
        at = data.find(b" EMF", lo, hi)
        if at >= 0 and at - 40 >= lo:
            return data[at - 40:hi]
        return None
    if blip_rt == 0xF01B:
        at = data.find(_WMF_PLACEABLE, lo, hi)
        if at < 0:
            at = data.find(bytes.fromhex("01000900"), lo, hi)
            if at >= 0:
                return _maybe_inflate(data[at:hi])
            return None
        return _maybe_inflate(data[at:hi])
    if blip_rt == 0xF01F:
        at = data.find(bytes.fromhex("28000000"), lo, hi)
        return data[at:hi] if at >= 0 else None
    return None


def _maybe_inflate(raw: bytes) -> bytes:
    """blip WMF 可能是 zlib 压缩的；不是则原样返回。"""
    if len(raw) >= 2 and raw[0] == 0x78 and raw[1] in (0x01, 0x9C, 0xDA):
        try:
            import zlib
            return zlib.decompress(raw)
        except zlib.error:
            return raw
    return raw


def _render_metafile(raw: bytes, ext: str) -> tuple[str, bytes] | None:
    """WMF/EMF → PNG。非 Windows 上返回 `None`，由调用方标占位。

    实测 `.doc` 里必须渲染的 WMF/EMF 题图只有 1,480 张（占全部图片 1.07%），
    且其中 100% 带 MathType 标记——它们的位序信息在 MathType 私有
    `Escape` 记录里，标准渲染器无法正确定位字形。所以这里只在 Windows
    上用 GDI 渲染；其它平台直接放弃，让该处显示 `[图]`，与原卷的补救
    路径一致（人工补图或补公式）。
    """
    import sys as _sys
    if not _sys.platform.startswith("win"):
        return None
    try:
        import wmf_render
    except ImportError:
        return None
    png = wmf_render.render_wmf(raw, max_width=900, max_height=900)
    if not png:
        return None
    return "png", png[0]


def _dib_to_bmp(raw: bytes) -> bytes | None:
    """DIB（裸 `BITMAPINFOHEADER`）补 14 字节 `BITMAPFILEHEADER` 变成 BMP。

    Word 的 DIB blip 省掉了文件头，直接存 `BITMAPINFOHEADER` + 调色板 + 位数据。
    实测 13 张题图属于此类（`cb=40, 24 位`）。原样写盘会得到没有 `BM` 头的
    文件，任何图片查看器都打不开——补头只需 14 字节，成本远低于标占位。

    补头后必须校验：像素数据偏移 = 14 + 头长度 + 调色板，且总长对得上。
    """
    if len(raw) < 40:
        return None
    header_size = struct.unpack_from("<I", raw, 0)[0]
    if header_size not in (40, 52, 56, 108, 124):
        return None
    bit_count = struct.unpack_from("<H", raw, 14)[0]
    compression = struct.unpack_from("<I", raw, 16)[0]
    clr_used = struct.unpack_from("<I", raw, 32)[0]
    if compression != 0:
        return None
    if clr_used == 0 and bit_count <= 8:
        clr_used = 1 << bit_count
    palette = clr_used * 4
    offset = 14 + header_size + palette
    if offset >= len(raw) + 14:
        return None
    size = 14 + len(raw)
    file_header = b"BM" + struct.pack("<IHHI", size, 0, 0, offset)
    return file_header + raw


_EQUATION_PROGID = re.compile(r"EMBED\s+Equation", re.IGNORECASE)


def _is_equation_embed(instr: str) -> bool:
    """这个 EMBED 域是不是公式对象。

    只判 `EMBED` 开头不够：实测还有 `EMBED Excel.Chart.8`（图表对象），
    它没有 `Equation Native` 流。把它算进域数会让域数与流数凭空错开，
    从而把整份文档误判成「需要降级」。

    也不能反过来只认 `Equation`：`EMBED  \\* MERGEFORMAT`（ProgID 被省略）
    是真实存在的写法，只认 `Equation` 会把大量公式漏掉。
    所以判据是**两者都接受**：以 `EMBED` 开头，且要么写了 `Equation`，
    要么干脆没写 ProgID。
    """
    body = instr.strip()
    if not body.upper().startswith("EMBED"):
        return False
    if _EQUATION_PROGID.search(body):
        return True
    return not re.match(r"EMBED\s+\S*\.\S", body, re.IGNORECASE)


def _is_embed(instr: str) -> bool:
    """判据是「指令以 `EMBED` 开头」，不能写成 `"Equation" in instr`。

    实测一大批 `.doc` 的域指令是 `EMBED  \\* MERGEFORMAT`（ProgID 被省略），
    按 `Equation` 判会把公式预览图误算成题图，数量从 1,480 虚高到 2,786。
    """
    return instr.strip().upper().startswith("EMBED")


class DocReader:
    """把一个 `.doc` 读成 `Para` 流。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.data = self.path.read_bytes()
        self.cfb = ole_formula.CompoundFile(self.data)
        wd = self.cfb.read_stream("WordDocument")
        if wd is None:
            raise ValueError("没有 WordDocument 流")
        self.wd = wd
        self.fib = Fib(wd)
        if self.fib.f_encrypted:
            raise ValueError("加密文档")
        self.pieces = read_pieces(self.cfb, self.fib)
        self.text = read_body(wd, self.pieces, self.fib.ccp_text)
        self.mtef_list = ole_formula.read_doc(self.path)
        self._formula_used = 0
        self._pics: dict[int, tuple[str, bytes]] | None = None
        self.pairing = self._pairing_mode()

    def _pairing_mode(self) -> str:
        """决定公式域与公式流怎么对应。

        实测 91% 的文档域数与流数相等，且目录项顺序与正文出现顺序一致，
        所以相等时按顺序一一对应。**不相等时不能继续按顺序硬配**：
        多出的流散在中间（实测 478 域 / 484 流那份，多出的 6 个分布在
        第 12、22、31… 位），一旦错位，后面的公式全部右移，解出的 LaTeX
        结构合法但含义完全不对，且不会报错——这与 `mtef.py` 记录的
        「偏移一字节解出完全不同公式」是同类风险。

        所以两种情形分开处置：
        - `aligned`：计数相等，按顺序消费；
        - `degraded`：计数不等，**全部写占位符**，宁可让公式待补，
          也不产出看起来正常实则错位的 LaTeX。
        """
        fields = self.embed_fields()
        streams = len(self.mtef_list)
        if streams == 0 and fields == 0:
            return "none"
        return "aligned" if fields == streams else "degraded"

    def formula_streams(self) -> int:
        return len(self.mtef_list)

    def embed_fields(self) -> int:
        """正文里真正的公式域数量（排除图表等非公式 EMBED）。"""
        return sum(1 for _, s, e, _, _ in self._field_sections_all()
                   if _is_equation_embed(self.text[s:e]))

    def _field_sections_all(self) -> list[tuple[int, int, int, int, int]]:
        return _field_sections(self.text)

    def _picture_index(self) -> dict[int, tuple[str, bytes]]:
        """建 `cp → (扩展名, 图片字节)` 索引：正文 `\\x01` 位置 → 题图。

        路径是 `sprmCPicLocation`（CHPX）→ `Data` 流内的 PICF → Blip。
        实测 99.9%（138,479 / 138,505）的 `0x01` 锚点能这样定位到 PICF。

        只收**题图**：落在公式域结果区间内的 `\\x01` 是公式预览图
        （WMF，93% 的 WMF 属此类），MTEF 已给出 LaTeX，不需要渲染它。
        """
        if self._pics is not None:
            return self._pics
        self._pics = {}
        data = self.cfb.read_stream("Data") or b""
        if not data:
            return self._pics
        runs = read_chpx(self.cfb, self.wd, self.fib)
        if not runs:
            return self._pics
        formula_spans = [(rs, re_) for begin, s, e, rs, re_ in self._field_sections_all()
                         if _is_equation_embed(self.text[s:e])]

        def in_formula(cp: int) -> bool:
            return any(a <= cp < b for a, b in formula_spans)

        for cp, ch in enumerate(self.text):
            if ch != FIELD_RESULT_PIC or in_formula(cp):
                continue
            fc = self._cp_to_fc(cp)
            if fc is None:
                continue
            for fc_start, fc_end, chpx in runs:
                if not (fc_start <= fc < fc_end):
                    continue
                for pic_off in _sprm_pic_locations(chpx):
                    got = extract_blip(data, pic_off)
                    if got is None:
                        continue
                    ext, raw_bytes = got
                    if ext in ("wmf", "emf"):
                        rendered = _render_metafile(raw_bytes, ext)
                        if rendered is not None:
                            self._pics[cp] = rendered
                    elif ext == "bmp":
                        as_bmp = _dib_to_bmp(raw_bytes)
                        if as_bmp is not None:
                            self._pics[cp] = ("bmp", as_bmp)
                    else:
                        self._pics[cp] = got
                break
        return self._pics

    def _cp_to_fc(self, cp: int) -> int | None:
        for piece in self.pieces:
            if piece.cp_start <= cp < piece.cp_end:
                if piece.compressed:
                    return piece.fc + (cp - piece.cp_start)
                return piece.fc + (cp - piece.cp_start) * 2
        return None

    def next_formula(self) -> str:
        """按出现顺序消费一个公式流，返回 LaTeX；用尽、降级或解不出返回空串。

        `degraded` 模式下恒返回空串，让调用方写占位符——这是有意的：
        错位的公式比缺失的公式更有害，因为它看起来是对的。
        """
        if self.pairing == "degraded":
            return ""
        if self._formula_used >= len(self.mtef_list):
            return ""
        mtef_bytes = self.mtef_list[self._formula_used]
        self._formula_used += 1
        try:
            return mtef.to_latex(mtef_bytes)
        except Exception:  # noqa: BLE001
            return ""

    def paragraph_spans(self) -> list[tuple[int, int]]:
        """正文按 `\\r` 切段，返回 `[(cp_start, cp_end)]`。

        `\\x07` 是表格单元格标记，也当段落边界：它两边是不同的单元格，
        并入同一段会把两格文字粘成一句。
        """
        spans = []
        start = 0
        for index, ch in enumerate(self.text):
            if ch in (PARA_MARK, CELL_MARK):
                spans.append((start, index))
                start = index + 1
        if start < len(self.text):
            spans.append((start, len(self.text)))
        return spans

    def numbered_roles(self) -> dict[int, str]:
        """按 `ilfo` 分组给每个段落起点标注角色。

        返回 `{cp_start: "question" | "heading" | "option"}`。
        角色判定只看该段落的 `ilfo` 组在整组里出现的顺序，不依赖文字：
        - 组内首段若是大题标题，整组算 heading；
        - 组内段落以 `A．` 之类开头，整组算 option；
        - 其余算 question。
        """
        runs = read_papx(self.cfb, self.wd, self.fib)
        spans = self.paragraph_spans()
        starts = {s for s, _ in spans}
        by_group: dict[tuple[int, int], list[int]] = {}
        for fc_start, _fc_end, grpprl in runs:
            if not grpprl:
                continue
            got = _parse_sprm_ilfo(grpprl)
            if got is None:
                continue
            ilfo, ilvl = got
            if not ilfo:
                continue
            cp = _fc_to_cp(self.pieces, fc_start)
            if cp is None or cp not in starts:
                continue
            by_group.setdefault((ilfo, ilvl), []).append(cp)

        from word_common import is_section_heading
        roles: dict[int, str] = {}
        for key, cps in by_group.items():
            cps = sorted(set(cps))
            if not cps:
                continue
            head_text = self._span_text(cps[0])
            if is_section_heading(head_text):
                for cp in cps:
                    roles[cp] = "heading"
                continue
            option_like = sum(1 for cp in cps
                              if _OPT_HEAD.match(self._span_text(cp)))
            if option_like * 2 >= len(cps):
                for cp in cps:
                    roles[cp] = "option"
                continue
            for cp in cps:
                roles[cp] = "question"
        return roles

    def _span_text(self, cp_start: int) -> str:
        end = self.text.find(PARA_MARK, cp_start)
        if end < 0:
            end = len(self.text)
        return self.text[cp_start:end]

    def read(self, sink: AssetSink) -> list[Para]:
        roles = self.numbered_roles()
        counters: dict[str, int] = {}
        paragraphs: list[Para] = []
        for cp_start, cp_end in self.paragraph_spans():
            raw = self.text[cp_start:cp_end]
            if not raw.strip():
                paragraphs.append(Para())
                continue
            para = self._build_para(raw, cp_start, sink)
            role = roles.get(cp_start)
            if role == "question":
                counters["question"] = counters.get("question", 0) + 1
                para.prefix = f"{counters['question']}．"
            paragraphs.append(para)
        return paragraphs

    def _build_para(self, raw: str, cp_start: int, sink: AssetSink) -> Para:
        """把一段正文转成 `Para`：文字、公式、图片。

        公式域整体（`\\x13` 到 `\\x15`）替换成 LaTeX，域外的文字原样保留。
        解不出时写占位符——绝不产出错误的 LaTeX，也不静默丢弃。

        `\\x01` 是图片锚点：公式域里的忽略（已由 MTEF 覆盖），域外的当作
        题图取出并落盘。取不到字节时留空串，`Para.plain()` 会写 `[图]`，
        下游据此知道这里本该有图。
        """
        result = Para()
        pics = self._picture_index()
        cursor = 0
        for begin, instr_start, instr_end, result_start, result_end in _field_sections(raw):
            if begin < cursor:
                continue
            if raw[cursor:begin]:
                self._emit_text(result, raw, cursor, begin, cp_start, sink, pics)
            instr = raw[instr_start:instr_end]
            if _is_equation_embed(instr):
                latex = self.next_formula()
                if latex:
                    result.runs.append(("math", latex))
                    result.has_math = True
                else:
                    result.runs.append(("text", FORMULA_PLACEHOLDER))
            else:
                body = raw[result_start:result_end]
                if body:
                    self._emit_text(result, raw, result_start, result_end,
                                    cp_start, sink, pics)
            cursor = result_end + 1
        if cursor < len(raw):
            self._emit_text(result, raw, cursor, len(raw), cp_start, sink, pics)
        return result

    def _emit_text(self, result: Para, raw: str, lo: int, hi: int,
                   cp_start: int, sink: AssetSink,
                   pics: dict[int, tuple[str, bytes]]) -> None:
        """输出一段无域文字，把其中的 `\\x01` 换成已落盘的题图。"""
        chunk = raw[lo:hi]
        if FIELD_RESULT_PIC not in chunk:
            cleaned = _clean(chunk)
            if cleaned:
                result.runs.append(("text", cleaned))
            return
        buf = []
        for offset, ch in enumerate(chunk):
            if ch != FIELD_RESULT_PIC:
                buf.append(ch)
                continue
            pic = pics.get(cp_start + lo + offset)
            if pic is None:
                continue
            ext, raw_bytes = pic
            rel_path = sink.save_bytes(raw_bytes, ext)
            if rel_path:
                cleaned = _clean("".join(buf))
                if cleaned:
                    result.runs.append(("text", cleaned))
                buf = []
                result.runs.append(("image", rel_path))
                result.has_image = True
        cleaned = _clean("".join(buf))
        if cleaned:
            result.runs.append(("text", cleaned))


_OPT_HEAD = re.compile(r"^\s*[A-D][.．、]")


def _clean(text: str) -> str:
    """去掉 Word 的控制字符，保留可读内容。

    `\\x08` 等是图形/表格锚点标记；`\\x01` 是图片在域结果里的占位符——
    后者由图片处理负责，这里统一去掉，避免出现在题干里。
    """
    return "".join(ch for ch in text if ch >= " " or ch == "\t").replace("\t", " ")


def doc_to_bundle(
    path: str | Path,
    *,
    title: str,
    subject: str,
    grade: int,
    semester: str,
    publisher: str,
    edition_year: int,
    role: str = "paper_set",
    assets_dir: str | Path | None = None,
    bundle_path: str | Path | None = None,
    knowledge_points: list[str] | None = None,
) -> dict:
    path = Path(path)
    sink = AssetSink(Path(assets_dir) if assets_dir else None,
                     Path(bundle_path) if bundle_path else None)
    reader = DocReader(path)
    paragraphs = reader.read(sink)
    book = {
        "role": role, "subject": subject, "grade": grade, "semester": semester,
        "publisher": publisher, "edition_year": edition_year,
        "title": title, "source_file": path.name,
    }
    return build_bundle(paragraphs, book=book, sink=sink,
                        knowledge_points=knowledge_points)


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    src, out = Path(argv[1]), Path(argv[2])
    meta = json.loads(Path(argv[3]).read_text(encoding="utf-8")) if len(argv) > 3 else {}
    prepared = revsheaf_prep.may_prepare(src)
    try:
        if prepared.document.suffix.lower() == ".docx":
            from docx_to_bundle import docx_to_bundle as convert_docx  # noqa: PLC0415

            bundle = convert_docx(
                prepared.document,
                title=meta.get("title") or src.stem,
                subject=meta.get("subject", "数学"),
                grade=int(meta.get("grade", 10)),
                semester=meta.get("semester", "上册"),
                publisher=meta.get("publisher", "人教版"),
                edition_year=int(meta.get("edition_year", 2025)),
                role=meta.get("role", "paper_set"),
                assets_dir=meta.get("assets_dir") or out.parent / f"{out.stem}_assets",
                bundle_path=out,
                knowledge_points=meta.get("knowledge_points"),
            )
        else:
            bundle = doc_to_bundle(
                prepared.document,
                title=meta.get("title") or src.stem,
                subject=meta.get("subject", "数学"),
                grade=int(meta.get("grade", 10)),
                semester=meta.get("semester", "上册"),
                publisher=meta.get("publisher", "人教版"),
                edition_year=int(meta.get("edition_year", 2025)),
                role=meta.get("role", "paper_set"),
                assets_dir=meta.get("assets_dir") or out.parent / f"{out.stem}_assets",
                bundle_path=out,
                knowledge_points=meta.get("knowledge_points"),
            )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(bundle, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        page_note = prepared.attach_pages(out)
    finally:
        prepared.release()
    math_count = sum(1 for q in bundle["questions"]
                     if q.get("content_format") == "omml")
    opt_count = sum(1 for q in bundle["questions"] if q.get("options"))
    img_count = sum(len(q.get("images", [])) for q in bundle["questions"])
    print(f"题目 {len(bundle['questions'])} 道（含公式 {math_count}、带选项 {opt_count}、"
          f"题图 {img_count} 张，{page_note}）-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
