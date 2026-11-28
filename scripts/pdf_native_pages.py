"""从扫描版 PDF 中提取原生扫描图，并按 2-up 版面切成单页。

为什么要单独做这一步：`pdf_to_pages.py` 是「渲染」PDF 页，等价于把扫描图
重新采样一次；而本机扫描件本身就是 JPEG，直接取原图能保住原始像素与清晰度，
对识别公式、辨别图形细节更有利。

用法：
    set PYTHONPATH=<旁路 pymupdf 目录>
    python scripts/pdf_native_pages.py 卷子.pdf out/目录

输出：out/目录/raw_p1.jpg（每页 PDF 的原生图）+ out/目录/page01.png …（切好的单页）。
2-up 版面（一页 PDF 横排两个印刷页）会按中间线切开，可用 --no-split 关闭。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="提取扫描 PDF 的原生页图并按 2-up 切分")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--no-split", action="store_true", help="不做 2-up 切分")
    args = ap.parse_args(argv)

    try:
        import fitz  # PyMuPDF
    except ImportError as e:
        print("需要 PyMuPDF，请用旁路安装的那份并设置 PYTHONPATH。\n"
              f"原始错误：{e}", file=sys.stderr)
        return 1

    if not args.pdf.exists():
        print(f"文件不存在：{args.pdf}", file=sys.stderr)
        return 1

    args.outdir.mkdir(parents=True, exist_ok=True)
    page_no = 0
    with fitz.open(args.pdf) as doc:
        for i in range(len(doc)):
            page = doc.load_page(i)
            images = page.get_images(full=True)
            if not images:
                print(f"PDF 第 {i + 1} 页没有内嵌位图，改用 pdf_to_pages.py 渲染", file=sys.stderr)
                continue
            # 取面积最大的那张作为整页扫描图（其余多为水印或二维码）
            best = max(images, key=lambda x: x[2] * x[3])
            info = doc.extract_image(best[0])
            raw = args.outdir / f"raw_p{i + 1}.{info['ext']}"
            raw.write_bytes(info["image"])
            print(f"{raw}  {info['width']}x{info['height']}  内嵌图 {len(images)} 张")

            if args.no_split:
                page_no += 1
                print(f"  → page{page_no:02d}.png（未切分）")
                continue

            # 2-up 判定：宽度明显大于高度，且中间带几乎没有墨迹。
            # 扫描件常有一道装订阴影或个别表格线穿过中线，因此按「暗像素比例」
            # 判断而不是按「最小值」判断，否则一点噪声就会让切分失效。
            from PIL import Image
            import numpy as np

            im = Image.open(raw).convert("RGB")
            w, h = im.size
            if w > h * 1.15:
                mid = w // 2
                band = np.array(im.crop((mid - 25, 0, mid + 25, h)).convert("L"))
                dark_ratio = float((band < 128).mean())
                if dark_ratio < 0.02:
                    halves = [im.crop((0, 0, mid, h)), im.crop((mid, 0, w, h))]
                else:
                    print(f"  中线有内容（暗像素 {dark_ratio:.1%}），不切分")
                    halves = [im]
            else:
                halves = [im]
            for half in halves:
                page_no += 1
                out = args.outdir / f"page{page_no:02d}.png"
                half.save(out)
                print(f"  → {out.name}  {half.width}x{half.height}")

    print(f"\n共导出 {page_no} 个印刷页到 {args.outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
