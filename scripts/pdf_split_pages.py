"""把一份 PDF 逐页导出为独立 PNG，供审核时对照原卷。

## 为什么每页单独一张，不做拼接

实测这批 PDF 里有「3 页卷面拼在一张纸上」的排版。若按 PDF 物理页渲染，
一张图里会挤着好几页卷面，字号小到看不清，审核时反而碍事。

所以这里**按渲染后的图幅自动切分**：先渲染整张纸，再按检测到的分隔
（大片空白、深色竖线）切成若干「卷面页」，每页单独存一张。
切分判定保守——分不清时整张不切，宁可给一张大图也不给人拼错的碎片。

## 产物形态

    <outdir>/
        p001.png        第 1 张（可能对应原 PDF 第 1 页的一部分）
        p002.png
        pages.json      [{path, page_no, source_pdf_page, box}]

`page_no` 是**卷面页序**（1 起），`source_pdf_page` 是它在 PDF 里的物理页。
两者都记下来，因为对不上时能反查是哪一步切的。

## 引擎与裁剪

渲染与裁剪走 `app.services.pdf_engine`，默认 pylopdf、可回落 PyMuPDF。
`clip` 是**坐标矩形**（pt，原点左上），两个引擎语义一致；pypdfium2 的
`crop` 是四边边距，当初正是为了避开这个换算才选了 pylopdf。

**像素宽度必须由 `pix.width` 反推坐标**，不能硬编码比例：两个引擎对
最后一像素的取整方向相反（842 pt @150 dpi 一个是 1755 px、一个是 1754 px），
差 1 px 会让切点位置整体偏移。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))

from app.services import pdf_engine  # noqa: E402

DEFAULT_DPI = 150
MIN_SLICE_WIDTH = 400
PAGE_RATIO_MIN = 1.9
PAGE_RATIO_MAX = 2.6


def _balanced_cuts(width: int, height: int, gaps: list[int]) -> list[int]:
    """从候选分隔点里挑出「能把图切成 N 份等宽卷面页」的那一组。

    这是必需的一道校验。实测某份 3 页并排的答题卡，检测到的候选是
    `[825, 1218, 1612, 2007]`——其中只有 825 与 1612 是真正的页缝，
    1218 是答题卡内部的空白栏（它恰好落在正中间，误差比真页缝还小）。
    直接全用会切出碎块；按误差最小挑会选成「对半切」，
    得到两张各含一页半的图，用户以为那是一页、其实是两页挤在一起。

    所以判据不看误差，看**切完像不像卷面页**：横向拼版的每份是竖版卷面，
    高度/宽度应在 1.9–2.6 之间（实测这份拼版切对后每份 825 宽、1755 高，
    比值 2.13）。对半切会得到两张 1.4 比值的宽图，那不是卷面页的形状。
    取「所有段都像卷面页」且 N 最大的方案；都不像就返回空，
    出整页图——宁可一张大图，也不给人拼错的碎片。
    """
    if not gaps:
        return []
    usable = [g for g in gaps if MIN_SLICE_WIDTH <= g <= width - MIN_SLICE_WIDTH]
    if not usable:
        return []

    def looks_like_page(seg_w: int) -> bool:
        if seg_w <= 0:
            return False
        ratio = height / seg_w
        return PAGE_RATIO_MIN <= ratio <= PAGE_RATIO_MAX

    best: list[int] | None = None
    for n in range(2, 5):
        ideal = [width * i / n for i in range(1, n)]
        chosen: list[int] = []
        ok = True
        for target in ideal:
            near = min(usable, key=lambda g: abs(g - target))
            if abs(near - target) > width * 0.06 or near in chosen:
                ok = False
                break
            chosen.append(near)
        if not ok:
            continue
        cuts = [0, *sorted(chosen), width]
        segs = [cuts[i + 1] - cuts[i] for i in range(len(cuts) - 1)]
        if all(looks_like_page(s) for s in segs):
            best = sorted(chosen)
    return best or []


def _column_gaps(pix) -> list[int]:
    """找所有足够宽的纵向空白带，返回各带的中线 x（升序）。

    一页纸上可能并排 2 页或 3 页卷面，只切一刀会留下一张「两页挤在一起」
    的图，等于没切。所以这里返回**全部**分隔位置，由调用方切多份。

    判定「够宽」用图像宽度的百分比：固定像素阈值在 100dpi 与 200dpi 下
    含义完全不同，按比例才稳定。

    **只看纵向中间一段**：实测这类拼版 PDF 的页间空白带里，顶部和底部
    压着打印标记的黑色方块，若要求「整列全白」则永远找不到分隔，
    整张图会被当成一页（实测 3 页并排的答题卡就是这么切不开的）。
    中间区域是真正的内容区，那里白就是分界。

    `pix` 只要能给出 `width / height / samples / stride` 与通道数即可，
    通道数属性两个引擎叫法不同（封装的 `Pixmap` 是 `channels`，
    PyMuPDF 的 pixmap 是 `n`），所以两种都认。判据本身因此可以**直接**
    跑在任一引擎的原始位图上——对照脚本要验的就是这一份逻辑，重写一份
    近似实现验不出任何东西。
    """
    w, h = pix.width, pix.height
    if w < MIN_SLICE_WIDTH * 2:
        return []
    samples = pix.samples
    stride = pix.stride
    n = getattr(pix, "channels", None) or pix.n
    y_from, y_to = int(h * 0.15), int(h * 0.85)
    step = max(1, (y_to - y_from) // 300)
    need = max(6, w // 200)

    def col_blank(x: int) -> bool:
        for y in range(y_from, y_to, step):
            off = y * stride + x * n
            px = samples[off:off + min(3, n)]
            if px and max(px) < 246:
                return False
        return True

    runs: list[tuple[int, int]] = []
    run_start = None
    for x in range(0, w, 2):
        if col_blank(x):
            if run_start is None:
                run_start = x
        else:
            if run_start is not None and x - run_start >= need:
                runs.append((run_start, x))
            run_start = None
    if run_start is not None and w - run_start >= need:
        runs.append((run_start, w))
    return [(a + b) // 2 for a, b in runs]


def export_pages(pdf_path: Path, outdir: Path,
                 dpi: int = DEFAULT_DPI, split: bool = True) -> list[dict]:
    try:
        doc = pdf_engine.open_document(pdf_path)
    except pdf_engine.PdfEngineError as e:
        raise RuntimeError(
            f"需要 PDF 引擎才能把 PDF 拆成整页图：{e}"
        ) from e
    outdir.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    seq = 0
    try:
        for pno in range(doc.page_count):
            page = doc.page(pno)
            pix = page.render(dpi=dpi)
            gaps = _balanced_cuts(pix.width, pix.height, _column_gaps(pix)) if split else []
            cuts = [0, *gaps, pix.width]
            for i in range(len(cuts) - 1):
                x0, x1 = cuts[i], cuts[i + 1]
                if x1 - x0 < MIN_SLICE_WIDTH:
                    continue
                clip = (x0 * page.width / pix.width, 0,
                        x1 * page.width / pix.width, page.height)
                seq += 1
                sub = page.render(dpi=dpi, clip=clip)
                name = f"p{seq:03d}.png"
                sub.save(outdir / name)
                records.append({
                    "path": name,
                    "page_no": seq,
                    "source_pdf_page": pno + 1,
                    "width": sub.width,
                    "height": sub.height,
                })
    finally:
        doc.close()
    (outdir / "pages.json").write_text(
        json.dumps({"pdf": pdf_path.name, "dpi": dpi, "pages": records},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    return records


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    src = Path(argv[1])
    outdir = Path(argv[2])
    dpi = int(argv[3]) if len(argv) > 3 else DEFAULT_DPI
    no_split = "--no-split" in argv
    recs = export_pages(src, outdir, dpi=dpi, split=not no_split)
    print(f"{src.name}: {len(recs)} 张 -> {outdir}")
    for r in recs[:6]:
        print(f"  {r['path']}  {r['width']}x{r['height']}"
              f"  (PDF 第 {r['source_pdf_page']} 页)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
