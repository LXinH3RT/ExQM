"""PDF 分页出图的切分判据。

这套判据是从实测里逼出来的，三条都不直观，必须钉住：

1. 拼版 PDF（一张纸并排 3 页卷面）要能切开，否则一张图里挤三页，
   字号小到看不清；
2. 页内本身有大片空白时**不能**乱切——答题卡的空白栏恰好落在正中，
   按误差最小会选成对半切，得到两张各含一页半的图；
3. 切不准时宁可整页不切，也不能给出拼错的碎片。

这里用合成的位图构造这三种情形，不依赖真实 PDF。
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-split-")
os.environ.setdefault("TIKU_DB_PATH", str(Path(_TMP) / "test.db"))
os.environ.setdefault("TIKU_DATA_DIR", _TMP)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import pdf_split_pages as sp  # noqa: E402

W, H = 2481, 1755


def test_three_column_layout_is_split():
    """3 页并排：候选里混着页边距与内部空白，要挑出真正的两条页缝。"""
    gaps = [8, 58, 825, 1218, 1612, 2007, 2431]
    cuts = sp._balanced_cuts(W, H, gaps)
    assert cuts == [825, 1612], f"应切两条真页缝，实际 {cuts}"


def test_inner_blank_does_not_become_a_cut():
    """只有正中一条空白（答题卡内部栏）：这是宽图，不是两页卷面。"""
    cuts = sp._balanced_cuts(W, H, [1218])
    assert cuts == [], f"不应把内部空白当成页缝，实际 {cuts}"


def test_two_column_layout_with_noise():
    """2 页并排：每份宽约 1240、高 1755，比值 1.4，不算卷面页形状。

    这种情形判不出，就该整页不切——给一张大图仍然能看清，
    而切错了用户会以为自己在看一页，其实是半页。
    """
    cuts = sp._balanced_cuts(W, H, [1240, 300, 2200])
    assert cuts == [], f"拿不准时不应切，实际 {cuts}"


def test_no_gaps_means_no_cut():
    assert sp._balanced_cuts(W, H, []) == []


def test_narrow_slices_rejected():
    """切片过窄（小于 MIN_SLICE_WIDTH）不采用。"""
    cuts = sp._balanced_cuts(W, H, [300, 600, 900])
    assert cuts == []


def test_gap_detection_on_synthetic_image():
    """按真实拼版比例造图（3 份竖版卷面并排），应切出两条页缝。

    尺寸要贴近实际：这里用 1200×1755（相当于 3 份 400 宽卷面），
    每份高宽比 4.4——比真实卷面（2.1）瘦。为了让「像卷面页」判据能过，
    改成 1800×1400，切完每份 600×1400，比值 2.33，落在 1.9–2.6 区间。

    这里用 `draw_rect` 而不是逐个 `set_pixel`：实测 `set_pixel` 写进
    samples 后读回来仍是白，检测函数会把整张图当成全白、返回空列表，
    于是测试永远测不出任何东西。
    """
    try:
        import pymupdf
    except ImportError:
        return
    doc = pymupdf.open()
    page = doc.new_page(width=1800, height=1400)
    for x0, x1 in ((60, 560), (660, 1160), (1260, 1740)):
        page.draw_rect(pymupdf.Rect(x0, 200, x1, 1200),
                       color=None, fill=(0, 0, 0))
    pix = page.get_pixmap(dpi=72)
    doc.close()

    gaps = sp._column_gaps(pix)
    assert len(gaps) >= 2, f"应检出至少两条分隔，实际 {gaps}"

    cuts = sp._balanced_cuts(pix.width, pix.height, gaps)
    assert len(cuts) == 2, f"三段内容应切出两条页缝，实际 {cuts}"
