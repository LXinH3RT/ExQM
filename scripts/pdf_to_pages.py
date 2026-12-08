"""把 PDF 逐页渲染成 PNG，供视觉识别拆解使用。

为什么单独成脚本：扫描件的 PDF 文字层是乱码或空白，只有页图能看；
而这个「渲染成图 + 数文字层字数」的组合是判断能否走文字层的第一手依据。

引擎走 `app.services.pdf_engine`：默认 pylopdf，装不到时回落 PyMuPDF。
两者在真实试卷上的产出目视无差，渲染速度 pylopdf 快一倍左右。

用法：
    python scripts/pdf_to_pages.py 卷子.pdf out/页图 [--zoom 2.0] [--pages 1-3]

输出为 out/页图/p01.png、p02.png …（页码从 1 起，补零对齐）。
同时打印每页的字符数与渲染尺寸，便于判断文字层是否可用。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))

from app.services import pdf_engine  # noqa: E402


def parse_pages(spec: str | None) -> tuple[int, int] | None:
    """解析「1-3」「5」「2-」这类页码范围，返回 0 基的闭区间。"""
    if not spec:
        return None
    spec = spec.strip()
    if "-" not in spec:
        n = int(spec)
        return n - 1, n - 1
    lo, _, hi = spec.partition("-")
    start = int(lo) - 1 if lo.strip() else 0
    end = int(hi) if hi.strip() else None
    return start, end


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="PDF 逐页渲染为 PNG")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--zoom", type=float, default=2.0,
                    help="渲染倍率，2.0 约等于 144 DPI，足以识别公式与图形")
    ap.add_argument("--pages", default=None, help="只渲染部分页，如 1-3")
    args = ap.parse_args(argv)

    if not args.pdf.exists():
        print(f"文件不存在：{args.pdf}", file=sys.stderr)
        return 1

    rng = parse_pages(args.pages)
    args.outdir.mkdir(parents=True, exist_ok=True)

    try:
        doc = pdf_engine.open_document(args.pdf)
    except pdf_engine.PdfEngineError as e:
        print(f"打不开 PDF：{e}", file=sys.stderr)
        return 1

    written: list[Path] = []
    try:
        total = doc.page_count
        start, end = rng if rng else (0, total - 1)
        end = total - 1 if end is None else min(end, total - 1)
        for i in range(start, end + 1):
            page = doc.page(i)
            text = page.text()
            pix = page.render(zoom=args.zoom)
            path = args.outdir / f"p{i + 1:02d}.png"
            pix.save(path)
            written.append(path)
            print(f"{path}  {pix.width}x{pix.height}  文字层 {len(text)} 字符")
    finally:
        doc.close()

    print(f"\n共渲染 {len(written)} 页到 {args.outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
