"""批量体检：对语料里所有 Word 文件跑公式提取，统计真实成功率。

## 为什么留这份脚本

公式解析的成功率**必须按全量统计**，不能靠几个样本估。第 17 轮就吃过亏：
只看几个样本时 `libwmf` 渲染「完全正常」，逐张比对才发现它丢括号；
再早一点，MTEF 解析器在 v3 上跑得很好（前 25 个文件恰好全是 v3），
于是误以为成功率高，实际 v5（占 57%）几乎全军覆没。

## 怎么用

    python scripts/check_formula_coverage.py "D:/doc/某试卷库"

    # 只看前 60 个文件、输出更精简
    python scripts/check_formula_coverage.py "D:/doc/某试卷库" --max-files 60

输出：总数、成功率、按 MTEF 版本分档、耗时、成功率最低的文件。
只读，不改任何文件。

## 判据只有两个，不猜

- **成功** = `mtef.to_latex()` 返回非空（已过 `_looks_valid` 守卫）
- **失败** = 返回空

不要引入「字符数够不够」这类指标：实测证明 WMF 字形数与 LaTeX 字符数
天然不等（每对可伸缩括号多出 2 个字形碎片、`\\frac` 折成更少字符），
拿它判断漏读会大量误报。
"""
from __future__ import annotations

import argparse
import sys
import zipfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mtef
import ole_formula


def _is_meta_file(path: Path) -> bool:
    """macOS 的 AppleDouble 元数据文件（`._*`），不是 Word 文档。

    文件头是 `00 05 16 07`，大小通常几十到几百字节。
    不排除会让统计虚高，而且解析必然失败。
    """
    if path.name.startswith("._"):
        return True
    try:
        with path.open("rb") as fh:
            head = fh.read(4)
    except OSError:
        return True
    return head == b"\x00\x05\x16\x07"


def scan(root: Path, max_files: int | None) -> dict:
    files = [p for p in sorted(root.rglob("*.docx")) if not _is_meta_file(p)]
    if max_files:
        files = files[:max_files]

    total = ok = 0
    by_ver: Counter[int] = Counter()
    fail_by_ver: Counter[int] = Counter()
    per_file: list[tuple[float, int, str]] = []
    elapsed = 0.0

    import time

    for docx in files:
        f_ok = f_total = 0
        try:
            with zipfile.ZipFile(docx) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
                if "OLEObject" not in xml:
                    continue
                for name in z.namelist():
                    if not name.endswith(".bin"):
                        continue
                    raw = z.read(name)
                    if not ole_formula.is_math_ole(raw):
                        continue
                    mtef_bytes = ole_formula.mtef_of(raw)
                    if not mtef_bytes:
                        continue
                    total += 1
                    f_total += 1
                    ver = 5 if mtef_bytes[0] >= 5 else 3
                    by_ver[ver] += 1
                    t0 = time.perf_counter()
                    latex = mtef.to_latex(mtef_bytes)
                    elapsed += time.perf_counter() - t0
                    if latex:
                        ok += 1
                        f_ok += 1
                    else:
                        fail_by_ver[ver] += 1
        except (KeyError, zipfile.BadZipFile, OSError):
            continue
        if f_total:
            per_file.append((f_ok / f_total, f_total, docx.name))

    return {
        "files": len(files), "total": total, "ok": ok,
        "by_ver": by_ver, "fail_by_ver": fail_by_ver,
        "elapsed": elapsed, "per_file": per_file,
    }


def report(stats: dict) -> str:
    total = stats["total"]
    ok = stats["ok"]
    lines = [
        f"扫描文件: {stats['files']}",
        f"公式总数: {total}",
    ]
    if total:
        lines.append(f"  产出 LaTeX  : {ok}  ({ok * 100 // total}%)")
        lines.append(f"  空/判不可信 : {total - ok}  ({(total - ok) * 100 // total}%)")
        lines.append("")
        lines.append("=== 按 MTEF 版本 ===")
        for ver in sorted(stats["by_ver"]):
            tot = stats["by_ver"][ver]
            bad = stats["fail_by_ver"][ver]
            lines.append(
                f"  v{ver}: {tot} 个, 成功 {tot - bad} "
                f"({(tot - bad) * 100 // max(1, tot)}%), 失败 {bad}")
        lines.append("")
        lines.append(
            f"=== 耗时 === 总 {stats['elapsed']:.1f}s, "
            f"单条均 {stats['elapsed'] / total * 1000:.2f} ms")

    worst = sorted(stats["per_file"])[:10]
    if worst:
        lines.append("")
        lines.append("=== 成功率最低的 10 个文件 ===")
        for rate, n, name in worst:
            lines.append(f"  {rate * 100:5.1f}%  ({n:4d} 个)  {name[:52]}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="统计 Word 语料的公式提取成功率")
    ap.add_argument("root", help="语料根目录（递归查找 .docx）")
    ap.add_argument("--max-files", type=int, default=0,
                    help="最多扫描多少个文件，0 表示全部")
    args = ap.parse_args()

    root = Path(args.root)
    if not root.is_dir():
        print(f"目录不存在: {root}", file=sys.stderr)
        return 1

    text = report(scan(root, args.max_files or None))
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
