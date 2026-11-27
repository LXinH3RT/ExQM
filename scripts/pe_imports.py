"""读取 PE 文件的导入表，列出依赖的 DLL（仅用标准库）。

用法：python pe_imports.py <file.pyd>
"""
from __future__ import annotations

import struct
import sys


def read_imports(path: str) -> list[str]:
    with open(path, "rb") as f:
        data = f.read()

    if data[:2] != b"MZ":
        raise ValueError("不是 PE 文件")
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if data[e_lfanew : e_lfanew + 4] != b"PE\0\0":
        raise ValueError("缺少 PE 签名")

    coff = e_lfanew + 4
    num_sections = struct.unpack_from("<H", data, coff + 2)[0]
    opt_size = struct.unpack_from("<H", data, coff + 16)[0]
    opt = coff + 20
    magic = struct.unpack_from("<H", data, opt)[0]
    is_pe32plus = magic == 0x20B

    if is_pe32plus:
        dd_off = opt + 112
    else:
        dd_off = opt + 96
    import_rva, import_size = struct.unpack_from("<II", data, dd_off + 8)

    sections = []
    sec_off = opt + opt_size
    for i in range(num_sections):
        base = sec_off + i * 40
        name = data[base : base + 8].rstrip(b"\0").decode("ascii", "ignore")
        vsize, vaddr, rawsize, rawptr = struct.unpack_from("<IIII", data, base + 8)
        sections.append((name, vaddr, vsize, rawptr, rawsize))

    def rva2off(rva: int) -> int:
        for name, vaddr, vsize, rawptr, rawsize in sections:
            if vaddr <= rva < vaddr + max(vsize, rawsize):
                return rawptr + (rva - vaddr)
        return -1

    out = []
    if import_rva == 0:
        return out
    off = rva2off(import_rva)
    if off < 0:
        return out
    while True:
        entry = data[off : off + 20]
        if len(entry) < 20 or entry == b"\0" * 20:
            break
        name_rva = struct.unpack_from("<I", entry, 12)[0]
        if name_rva == 0:
            break
        n_off = rva2off(name_rva)
        if n_off < 0:
            break
        end = data.index(b"\0", n_off)
        out.append(data[n_off:end].decode("ascii", "ignore"))
        off += 20
    return out


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(p)
        try:
            for d in read_imports(p):
                print("   ", d)
        except Exception as e:
            print("   ERR", e)
