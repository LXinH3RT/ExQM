"""从扫描版 PDF 中提取原生扫描图，并按 2-up 版面切成单页。

为什么要单独做这一步：`pdf_to_pages.py` 是「渲染」PDF 页，等价于把扫描图
重新采样一次；而扫描件本身就是 JPEG，直接取原图能保住原始像素与清晰度，
对识别公式、辨别图形细节更有利。

引擎走 `app.services.pdf_engine`。**必须按页面资源取图**，不能按文档级
对象取：文档级那份含 soft-mask 与页面上根本没绘制的孤立对象（实测一份
答题卡文档级报 7 个，而每页实际只引用 2 个），按它取会多出无关的图。

用法：
    python scripts/pdf_native_pages.py 卷子.pdf out/目录

输出：out/目录/raw_p1.jpg（每页 PDF 的原生图）+ out/目录/page01.png …（切好的单页）。
2-up 版面（一页 PDF 横排两个印刷页）会按中间线切开，可用 --no-split 关闭。
2-up 判据需要 Pillow 与 numpy；项目 .venv 里没有，缺它们时只导出原图不切分，
并明确提示缺什么。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))

from app.services import pdf_engine  # noqa: E402

MID_BAND_HALF_WIDTH = 25
MID_DARK_RATIO_LIMIT = 0.02
WIDE_RATIO = 1.15


def _split_halves(path: Path):
    """按中线把 2-up 版面切成两半。缺 Pillow/numpy 时返回 None 并说明原因。

    判据是「中线带内暗像素占比 < 2%」而不是「中线最暗值 > 200」：
    装订阴影或表格线经常穿过中线，按最暗值判会失效（实测一页 PDF 横排
    两个印刷面的卷子全是这种）。

    返回 `None` 时调用方**仍然要产出一页**（直接复用原图），不能什么都不写：
    「导出 0 个印刷页」看起来像这份 PDF 没有内容，而实际只是缺个可选依赖。
    """
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        return None, "缺少 Pillow/numpy，只导出原图、不做 2-up 切分"

    im = Image.open(path).convert("RGB")
    w, h = im.size
    if w <= h * WIDE_RATIO:
        return [im], ""

    mid = w // 2
    band = np.array(im.crop((mid - MID_BAND_HALF_WIDTH, 0,
                             mid + MID_BAND_HALF_WIDTH, h)).convert("L"))
    dark_ratio = float((band < 128).mean())
    if dark_ratio >= MID_DARK_RATIO_LIMIT:
        return [im], f"中线有内容（暗像素 {dark_ratio:.1%}），不切分"
    return [im.crop((0, 0, mid, h)), im.crop((mid, 0, w, h))], ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="提取扫描 PDF 的原生页图并按 2-up 切分")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--no-split", action="store_true", help="不做 2-up 切分")
    args = ap.parse_args(argv)

    if not args.pdf.exists():
        print(f"文件不存在：{args.pdf}", file=sys.stderr)
        return 1

    try:
        doc = pdf_engine.open_document(args.pdf)
    except pdf_engine.PdfEngineError as e:
        print(f"打不开 PDF：{e}", file=sys.stderr)
        return 1

    args.outdir.mkdir(parents=True, exist_ok=True)
    page_no = 0
    try:
        for i in range(doc.page_count):
            images = doc.page(i).images()
            if not images:
                print(f"PDF 第 {i + 1} 页没有内嵌位图，改用 pdf_to_pages.py 渲染",
                      file=sys.stderr)
                continue
            best = max(images, key=lambda im: im.pixels)
            raw = args.outdir / f"raw_p{i + 1}.{best.ext}"
            raw.write_bytes(best.data)
            print(f"{raw}  {best.width}x{best.height}  内嵌图 {len(images)} 张")

            if args.no_split:
                page_no += 1
                print(f"  → page{page_no:02d}.png（未切分）")
                continue

            halves, note = _split_halves(raw)
            if note:
                print(f"  {note}")
            if halves is None:
                page_no += 1
                kept = args.outdir / f"page{page_no:02d}.{best.ext}"
                kept.write_bytes(best.data)
                print(f"  → {kept.name}  {best.width}x{best.height}（原图）")
                continue
            for half in halves:
                page_no += 1
                out = args.outdir / f"page{page_no:02d}.png"
                half.save(out)
                print(f"  → {out.name}  {half.width}x{half.height}")
    finally:
        doc.close()

    print(f"\n共导出 {page_no} 个印刷页到 {args.outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
