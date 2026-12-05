"""读取 Word 内嵌 OLE 对象里的 MathType 公式数据（`.docx` 与 `.doc` 通用）。

## 为什么需要这个模块

旧版 MathType 把公式存成 OLE 对象，而不是 Word 自带的 `m:oMath`。
`docx_to_bundle.py` 原本只认 `m:oMath`，遇到这类文档会**静默丢掉全部公式**：
实测一份 187 个公式的试卷，产出 0 个公式，`content_format` 还被标成 `text`，
没有任何报错。用户拿到的是缺了公式的题干，直到组卷印出来才发现。

## 公式数据在哪

OLE 对象本体是 CFB（复合文档，签名 `D0CF11E0`），里面有一个名为
`Equation Native` 的流。该流 = 28 字节 `EQNOLEFILEHDR` + MTEF 数据。
MTEF 是 MathType 自己的紧凑记录格式，体积很小（中位数 254 字节）。

`.docx` 里它在 `word/embeddings/oleObject*.bin`；`.doc` 里整个文件就是
一个 CFB，`Equation Native` 直接位于根存储下（一个 `.doc` 里有几百上千个）。
**两种载体的流结构完全相同**，所以同一份读取代码通用。

## 为什么不依赖 olefile

本机 pip 不通，而 CFB 只读解析不到百行。自己实现还避开了额外依赖——
ExQM 的免安装包体积是硬约束。

## 也不依赖 Windows

Word 会在每个 OLE 对象旁存一张 WMF 预览图，界面上看到的就是它。
但那只是**渲染结果**：解析它不能还原公式语义，而且真正画出来需要 GDI
（仅 Windows）或 Pillow（WMF 定位不准，实测 617/2209 宽高比错乱）。
MTEF 才是公式本体，纯字节解析，任何平台都能读。
"""
from __future__ import annotations

import struct
from pathlib import Path

CFB_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
MAXREGSECT = 0xFFFFFFFA

EQ_HEADER_SIZE = 28
EQ_STREAM_NAME = "Equation Native"


class CFBError(ValueError):
    """不是 CFB，或结构损坏。"""


class CompoundFile:
    """只读的 CFB（OLE2 复合文档）解析器，够取流就行。

    结构：512（或 4096）字节扇区 + FAT 扇区链 + 目录项 + 迷你流。
    小于 4096 字节的流存在迷你流里，用迷你 FAT 索引——`Equation Native`
    往往只有几百字节，必然走迷你流这条分支，所以它必须实现。
    """

    def __init__(self, data: bytes):
        if len(data) < 512 or data[:8] != CFB_SIGNATURE:
            raise CFBError("不是 CFB 复合文档")
        self.data = data
        self.sector_shift = struct.unpack_from("<H", data, 0x1E)[0]
        self.mini_shift = struct.unpack_from("<H", data, 0x20)[0]
        if not 7 <= self.sector_shift <= 16 or not 4 <= self.mini_shift <= 12:
            raise CFBError("扇区尺寸异常")
        self.sector_size = 1 << self.sector_shift
        self.mini_size = 1 << self.mini_shift
        self.num_fat = struct.unpack_from("<I", data, 0x2C)[0]
        self.dir_start = struct.unpack_from("<I", data, 0x30)[0]
        self.mini_cutoff = struct.unpack_from("<I", data, 0x38)[0]
        self.minifat_start = struct.unpack_from("<I", data, 0x3C)[0]
        self.num_minifat = struct.unpack_from("<I", data, 0x40)[0]
        self.difat_start = struct.unpack_from("<I", data, 0x44)[0]
        self.num_difat = struct.unpack_from("<I", data, 0x48)[0]

        self._difat: list[int] = []
        self._fat: list[int] = []
        self._minifat: list[int] = []
        self._entries: list[dict] = []
        self._ministream = b""

        self._load_difat()
        self._load_fat()
        self._load_directory()
        self._load_minifat()

    def _sector_offset(self, sid: int) -> int:
        return (sid + 1) * self.sector_size

    def _read_sector(self, sid: int) -> bytes:
        start = self._sector_offset(sid)
        return self.data[start:start + self.sector_size]

    def _iter_chain(self, start: int, fat: list[int]):
        sid = start
        seen: set[int] = set()
        while sid not in (FREESECT, ENDOFCHAIN) and sid not in seen:
            if sid >= len(fat):
                break
            seen.add(sid)
            yield sid
            sid = fat[sid]

    def _load_difat(self) -> None:
        entries = list(struct.unpack_from("<109I", self.data, 0x4C))
        sid = self.difat_start
        seen: set[int] = set()
        guard = 0
        while sid not in (FREESECT, ENDOFCHAIN) and sid not in seen:
            if guard > self.num_difat + 8:
                break
            guard += 1
            seen.add(sid)
            raw = self._read_sector(sid)
            if len(raw) < self.sector_size:
                break
            vals = struct.unpack_from("<%dI" % (self.sector_size // 4), raw, 0)
            entries.extend(vals[:-1])
            sid = vals[-1]
        self._difat = [x for x in entries if x <= MAXREGSECT]

    def _load_fat(self) -> None:
        fat: list[int] = []
        for sid in self._difat[:self.num_fat]:
            raw = self._read_sector(sid)
            if len(raw) < self.sector_size:
                break
            fat.extend(struct.unpack_from("<%dI" % (self.sector_size // 4), raw, 0))
        self._fat = fat

    def _read_chain(self, start: int) -> bytes:
        parts = []
        for sid in self._iter_chain(start, self._fat):
            parts.append(self._read_sector(sid))
        return b"".join(parts)

    def _load_directory(self) -> None:
        raw = self._read_chain(self.dir_start)
        for off in range(0, len(raw) - 127, 128):
            entry = raw[off:off + 128]
            obj_type = entry[0x42]
            if obj_type == 0:
                continue
            name_len = struct.unpack_from("<H", entry, 0x40)[0]
            if name_len > 64:
                name_len = 0
            name = entry[:max(0, name_len - 2)].decode("utf-16-le", "replace")
            self._entries.append({
                "name": name,
                "type": obj_type,
                "start": struct.unpack_from("<I", entry, 0x74)[0],
                "size": struct.unpack_from("<Q", entry, 0x78)[0],
            })
        root = next((e for e in self._entries if e["type"] == 5), None)
        if root is not None:
            self._ministream = self._read_chain(root["start"])[:root["size"]]

    def _load_minifat(self) -> None:
        if not self.num_minifat:
            return
        raw = self._read_chain(self.minifat_start)
        count = len(raw) // 4
        self._minifat = list(struct.unpack_from("<%dI" % count, raw, 0))

    def _read_mini_chain(self, start: int, size: int) -> bytes:
        parts = []
        for sid in self._iter_chain(start, self._minifat):
            off = sid * self.mini_size
            parts.append(self._ministream[off:off + self.mini_size])
        return b"".join(parts)[:size]

    def read_stream(self, name: str) -> bytes | None:
        for entry in self._entries:
            if entry["name"] != name or entry["type"] != 2:
                continue
            if entry["size"] < self.mini_cutoff:
                return self._read_mini_chain(entry["start"], entry["size"])
            return self._read_chain(entry["start"])[:entry["size"]]
        return None

    def has_stream(self, name: str) -> bool:
        return any(e["name"] == name and e["type"] == 2 for e in self._entries)

    def stream_names(self) -> list[str]:
        return [e["name"] for e in self._entries if e["type"] == 2]


def read_equation_native(cfb_bytes: bytes) -> bytes | None:
    """从一个 OLE 对象里取出 `Equation Native` 流。"""
    try:
        return CompoundFile(cfb_bytes).read_stream(EQ_STREAM_NAME)
    except (CFBError, struct.error, IndexError):
        return None


def split_eq_header(stream: bytes) -> bytes | None:
    """剥掉 `EQNOLEFILEHDR`，返回 MTEF 数据。"""
    if len(stream) < EQ_HEADER_SIZE:
        return None
    cb_hdr = struct.unpack_from("<H", stream, 0)[0]
    if cb_hdr != EQ_HEADER_SIZE:
        return None
    return stream[EQ_HEADER_SIZE:]


def mtef_of(cfb_bytes: bytes) -> bytes | None:
    """OLE 对象字节 → MTEF 字节。任一步不成立都返回 None。"""
    stream = read_equation_native(cfb_bytes)
    if stream is None:
        return None
    return split_eq_header(stream)


def is_math_ole(cfb_bytes: bytes) -> bool:
    """这个 OLE 对象是不是公式（而不是嵌入的 Excel/图片等）。"""
    if len(cfb_bytes) < 8 or cfb_bytes[:8] != CFB_SIGNATURE:
        return False
    try:
        names = CompoundFile(cfb_bytes).stream_names()
    except (CFBError, struct.error, IndexError):
        return False
    return EQ_STREAM_NAME in names


def read_doc(path: Path) -> list[bytes]:
    """从 `.doc`（Word 97-2003）里取出全部公式的 MTEF。

    `.doc` 整个文件就是一个 CFB，公式作为独立流平铺在根存储下，
    因此逐个取 `Equation Native` 即可。同一个名字会出现多次
    （一个试卷里几百个公式各占一个流），所以要遍历而不是查找。
    """
    try:
        data = path.read_bytes()
    except OSError:
        return []
    if len(data) < 512 or data[:8] != CFB_SIGNATURE:
        return []
    try:
        cfb = CompoundFile(data)
    except (CFBError, struct.error, IndexError):
        return []

    out: list[bytes] = []
    for entry in cfb._entries:
        if entry["name"] != EQ_STREAM_NAME or entry["type"] != 2:
            continue
        if entry["size"] < cfb.mini_cutoff:
            stream = cfb._read_mini_chain(entry["start"], entry["size"])
        else:
            stream = cfb._read_chain(entry["start"])[:entry["size"]]
        mtef = split_eq_header(stream)
        if mtef:
            out.append(mtef)
    return out
