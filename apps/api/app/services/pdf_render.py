"""试卷渲染：HTML 打印视图（保底）+ Playwright 导出 PDF（可选增强）。

公式处理：题目 snapshot 里的 stem_html 已由服务端清洗且 KaTeX 渲染完毕，
直接内联；纯文本时退化为转义文本。PDF 无 base URL，KaTeX 的相对字体路径
必须改写为 file:// 绝对地址（见 katex_assets.py）。
"""
from __future__ import annotations

import base64
import html
import io
import logging
import re
from pathlib import Path

from sqlalchemy.orm import Session

from ..config import DATA_DIR, LIBRARY_DIR
from ..models import Paper
from . import katex_assets, math_render
from .paper_builder import MISSING_ANSWER_TEXT

log = logging.getLogger(__name__)


def _esc(s) -> str:
    return html.escape(str(s)) if s is not None else ""


def _img_src(path: str) -> str:
    """题图 URL。

    库里统一存正斜杠相对路径；早期版本写进库的是 Windows 反斜杠，
    这里一并归一，否则浏览器把 `images\\xxx\\a.png` 当成一个文件名，直接 404。
    """
    return "/api/images/" + str(path).replace("\\", "/").lstrip("/")


def _data_url(path: str) -> str | None:
    """把题图内联成 data URL。

    Playwright 走 `page.set_content()`，页面基准是 about:blank，
    浏览器会以「跨源 file:// 子资源」为由**静默拒绝**加载 file:// 图片
    （实测导出后题图全是碎图标）。内联成 data URL 才能绕开来源限制。
    """
    rel = str(path).replace("\\", "/").lstrip("/")
    f = (LIBRARY_DIR / rel).resolve()
    base = LIBRARY_DIR.resolve()
    if not f.is_relative_to(base) or not f.is_file():
        return None
    suffix = f.suffix.lower().lstrip(".")
    # **不含 svg。** 导入端已经不收 svg 了（见 bundle_import._MIME_TO_EXT），
    # 这里也不能放行——历史文件或手工塞进图库的 .svg 会被内联进 PDF 的 HTML，
    # 由 Playwright 当文档渲染，等于在导出流程里执行脚本。
    mime = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "gif": "gif",
            "webp": "webp"}.get(suffix)
    if mime is None:
        return None
    b64 = base64.b64encode(f.read_bytes()).decode("ascii")
    return f"data:image/{mime};base64,{b64}"


# 拆解端用 `[图]` 占位，图片实际列在 images 里。渲染时按出现顺序就地替换，
# 否则图片会全部堆到题尾，且正文里残留一串无意义的「[图]」。
_PLACEHOLDER = re.compile(r"\[图\]")


def _fill_placeholders(text: str, images: list[dict], cursor: list[int],
                       img_tag) -> str:
    """把 text 里的 `[图]` 依次换成图片。cursor 是跨片段共享的消费指针。

    指针必须跨题干与选项共享：选择题的四个图形原本就写在 A/B/C/D 里，
    各片段独立从头取图会把同一张图重复贴到每个选项上。
    """
    if not images or "[图]" not in text:
        return text
    # split 会在每个占位符处切开，末尾必然多出一个「占位符之后」的残余段。
    # 只有前面那些段后面才真的跟着一个占位符，若对每一段都追加图片，
    # 末尾那段也会附图——一个 `[图]` 于是吃掉两张图，选项里出现重复图。
    chunks = _PLACEHOLDER.split(text)
    out: list[str] = []
    for idx, chunk in enumerate(chunks):
        out.append(chunk)
        if idx < len(chunks) - 1 and cursor[0] < len(images):
            out.append(img_tag(images[cursor[0]]))
            cursor[0] += 1
    return "".join(out)


def _stem_html(item, inline_images: bool = False) -> str:
    snap = item.snapshot
    images = snap.get("images") or []

    def img_tag(img: dict) -> str:
        raw = img.get("path") or ""
        src = _data_url(raw) if inline_images else _img_src(raw)
        if not src:
            return ""
        return f'<span class="qimg"><img src="{_esc(src)}" alt="题图"/></span>'

    stem_html = snap.get("stem_html")
    # 指针跨题干/选项共享；富文本已自带排版，不再做占位替换
    cursor = [0]

    if stem_html:
        stem = stem_html
    else:
        stem = _esc(snap.get("stem"))
        # 手工换行保留。纯文本里的 $...$ 由页面内联的 KaTeX 脚本就地渲染，
        # 这里只需保证不被转义破坏。
        #
        # 注意：这里对整段做 `\n` → `<br>` 是**安全**的，因为此时还没有 KaTeX
        # 输出（公式还是 `$...$` 原文），而后面内联脚本的 walk 只处理文本节点。
        # 前端 math.js 的情况不同：那里是先渲染公式再拼串，整段 replace 会破坏
        # SVG path 属性里的换行（见 math.js 中 renderMathText 的注释）。
        stem = stem.replace("\n", "<br/>")
        stem = _fill_placeholders(stem, images, cursor, img_tag)

    options = snap.get("options") or []
    if options:
        # 选项在 bundle 里不含标号（标号属于卷面排版），渲染时补回 A/B/C/D。
        # 布局按「选项内容形态」分三种：
        # - 全是图形占位 → 等宽四列网格（各图宽高不一，空格分隔会参差）
        # - 文字较短但数量多 → 弹性换行，单项不拆行
        # - 文字较长 → 顺序排列
        # 判据必须是「每一项都是图形」，不能是「存在图形」也不该是「文案很短」：
        # 文字选项后面偶尔跟一个题图占位（图属于题干），据此判成图形会把四个
        # 短文案塞进等宽窄列；而 15、70° 这类极短数字选项应当横排而非网格。
        graphic = all("[图]" in (o or "") for o in options)
        compact = max((len(o or "") for o in options), default=0) <= 24
        parts = []
        for i, o in enumerate(options):
            label = f"{chr(ord('A') + i)}．" if i < 26 else ""
            text = _esc(o)
            if not stem_html:
                text = _fill_placeholders(text, images, cursor, img_tag)
            parts.append(f'<span class="opt">{label}{text}</span>')
        if graphic:
            cls = "opts grid4"
        elif compact:
            cls = "opts rows"
        else:
            cls = "opts"
        stem += f'<div class="{cls}">{"".join(parts)}</div>'

    # 没被任何占位消费掉的图片（占位缺失或多图），补在题尾，不丢内容
    for img in images[cursor[0]:]:
        stem += img_tag(img)
    return stem


def _answer_html(item) -> tuple[str, str]:
    snap = item.snapshot
    ans = snap.get("answer") or ""
    analysis = snap.get("analysis") or ""
    return _esc(ans), _esc(analysis)


def _answer_display(snap: dict) -> tuple[str, str, str]:
    """答案区显示内容。返回 (答案, 解析, 提示类型)。

    提示类型："" 正常 / "missing" 无答案印了「略」 / "ai" AI 生成待核。

    规则：
    - `present` 且有内容 → 原样印出来。
    - `ai_draft` 且有内容 → **也印出来**，末尾加淡色「（AI 生成，待核）」
      提示读者这不是老师给的答案。有答案总比只有「略」有用，
      错的地方后期到题目页改即可。
    - 其余（`missing` 或内容为空）→ 只印「略」。

    无答案就印一个「略」，不再附「（暂无答案，待补）」之类的说明：
    「略」本身就是中文教材的通行写法，读者一看就懂；每道题后面缀一句
    解释性括号，一份卷子会重复几十遍同样的话，反而把卷面弄花。
    当前阶段只承诺排版，不承诺答案，这个取舍是明确的。
    """
    ans = (snap.get("answer") or "").strip()
    analysis = (snap.get("analysis") or "").strip()
    status = snap.get("answer_status") or ("present" if ans else "missing")

    if ans and status in ("present", "ai_draft"):
        hint = "ai" if status == "ai_draft" else ""
        return _esc(ans), _esc(analysis), hint
    return MISSING_ANSWER_TEXT, _esc(analysis), "missing"


def render_paper_html(session: Session, paper: Paper, inline_images: bool = False) -> str:
    """渲染打印视图。

    inline_images=True 供 PDF 导出使用：题图内联为 data URL，
    因为 set_content() 的页面基准是 about:blank，file:// 图片会被拒载。
    网页打印视图用 False，走 /api/images/ 相对路径，体积更小。
    """
    by_type: dict[str, list] = {}
    for it in paper.items:
        by_type.setdefault(it.snapshot.get("q_type", "其他"), []).append(it)

    q_rows: list[str] = []
    a_rows: list[str] = []
    # 全卷连续编号：每节重新从 1 开始会让「第 11 题」印成「1.」，
    # 与题干里自带的 (1)(2) 小问混在一起，无法对答案。
    seq = 0
    for t, items in by_type.items():
        score = sum(it.score for it in items)
        q_rows.append(
            f"<div class='section-title'>{_esc(t)}（共 {len(items)} 题，{score:g} 分）</div>")
        q_rows.append("<div class='qs'>")
        a_rows.append(f"<div class='section-title'>{_esc(t)}</div><div class='qs anslist'>")
        for it in items:
            seq += 1
            q_rows.append(
                f"<div class='q'><span class='qno'>{seq}.</span>"
                f"<div class='stem'>{_stem_html(it, inline_images=inline_images)}"
                f"<span class='score'>({it.score:g}分)</span></div></div>")
            ans, analysis, hint = _answer_display(it.snapshot)
            unit = it.snapshot.get("unit_name") or ""
            a_rows.append(
                f"<div class='q'><span class='qno'>{seq}.</span>"
                f"<div class='ans'><b>答案：</b>{ans}"
                + (f"　<b>解析：</b>{analysis}" if analysis else "")
                + (f"　<span class='src'>[{_esc(unit)}·{_esc(it.snapshot.get('source_book_title'))}]</span>" if unit else "")
                + ("　<span class='todo'>（AI 生成，待核）</span>" if hint == "ai" else "")
                + "</div></div>")
        q_rows.append("</div>")
        a_rows.append("</div>")
    q_body = "\n".join(q_rows)
    a_body = "\n".join(a_rows)

    note = ""
    if (paper.config or {}).get("shortage"):
        note = "<p class='warn'>配额提示：" + _esc("；".join(paper.config["shortage"])) + "</p>"
    # 范围与难度印在卷头：家长拿到卷子最先问的就是「这是考到哪一章的」。
    # 范围取复选的章号列表（新卷）或 from~to 区间（旧卷），不能只印 from~to，
    # 那会把「13、15、16 章」印成「13~16 章」，凭空多出第 14 章。
    from .paper_builder import unit_seqs as _unit_seqs

    seqs = _unit_seqs(paper)
    unit_word = "章" if (paper.grade or 7) >= 7 else "单元"
    scope_bits = []
    if seqs:
        scope_bits.append("范围：" + _range_join(seqs, unit_word))
    cfg = paper.config or {}
    dmin, dmax = cfg.get("difficulty_min"), cfg.get("difficulty_max")
    if dmin is not None and dmax is not None and not (dmin == 1 and dmax == 5):
        labels = {1: "很容易", 2: "较容易", 3: "中等", 4: "较难", 5: "很难"}
        if dmin == dmax:
            scope_bits.append("难度：" + labels.get(dmin, str(dmin)))
        else:
            scope_bits.append(
                "难度：" + labels.get(dmin, str(dmin)) + "~" + labels.get(dmax, str(dmax)))
    scope_line = (
        f"<div class='meta'>{_esc(' · '.join(scope_bits))}</div>" if scope_bits else "")

    # KaTeX 字体必须走 file:// 绝对路径：page.set_content() 没有 base URL，
    # 相对路径的 @font-face 会全部 404，公式退化成方框。
    katex_css = katex_assets.katex_css_for_pdf()
    # 纯文本题干里的 $...$ 由内联脚本就地渲染（见 services/math_render.py）
    katex_js = math_render.katex_inline_script()

    return f"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<title>{_esc(paper.title)}</title>
<style>
{katex_css}
  @page {{ size: A4; margin: 16mm 14mm; }}
  html {{ color-scheme: light; }}
  body {{ background: #fff; color: #111; font-family: "KaiTi","楷体","STKaiti","SimSun",serif; font-size: 13.5pt; line-height: 2; }}
  h1 {{ text-align:center; font-size: 19pt; margin: 0 0 4px; }}
  .meta {{ text-align:center; color:#333; font-size: 11pt; margin-bottom: 8px; }}
  .headrow {{ display:flex; justify-content: space-between; font-size: 12pt; margin: 10px 0 4px; }}
  .note {{ text-align:center; color:#555; font-size: 10.5pt; margin-bottom: 6px; }}
  .warn {{ color:#b00; font-size: 10.5pt; }}
  .section-title {{ font-weight: bold; font-size: 14pt; margin: 14px 0 2px; }}
  .qs {{ margin: 0; padding: 0; }}
  .q {{ display: flex; gap: 6px; margin-bottom: 10px; }}
  .qno {{ flex: 0 0 auto; font-weight: bold; }}
  .stem {{ flex: 1 1 auto; line-height: 2.1; }}
  .score {{ color:#666; font-size: 10.5pt; }}
  .opts {{ margin-top: 4px; }}
  .opts .opt {{ margin-right: 1.6em; }}
  /* 纯文字短选项：弹性换行，但单个选项整体不拆行。
     flex 项默认可收缩（flex-shrink:1），不显式禁止就会把
     「中线、角平分线、高线」从中间劈成两行，读起来像两个选项。 */
  .opts.rows {{ display: flex; flex-wrap: wrap; gap: 0 1.6em; }}
  .opts.rows .opt {{ flex: 0 0 auto; margin-right: 0; }}
  /* 图形选项：等宽四列，标号在图形上方单独一行。
     若标号与图形同行，图形一宽就会把标号挤到图片上方参差不齐，
     四个选项看起来像错位。 */
  .opts.grid4 {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px 10px; align-items: start; }}
  .opts.grid4 .opt {{ margin-right: 0; display: flex; flex-direction: column;
                      align-items: flex-start; gap: 2px; }}
  /* 选项内题图必须给绝对值上限。百分比限宽在这里无效：.qimg 是
     inline-block，宽度由图片自身撑开，max-width:100% 变成了「不超过自己」，
     图形会溢出格子并把后面的选项挤到下一行。A4 四列每列约 42mm，取 32mm。 */
  /* 选项内题图恢复成行内块：选项是 flex 纵向布局，
     块级图片会把标号与图片拆成两行。 */
  .opts .qimg {{ display: inline-block; max-width: 32mm; }}
  .opts .qimg img {{ max-width: 32mm; max-height: 32mm; }}
  /* 题干里的题图必须独占一行并居中。
     若用 inline-block，图片放不进当前行时会跳到下一行行首，
     其后的文字接着排在图片右侧——看起来像句子被图从中间劈开
     （实测「……（用[图]含 m、n 的式子表示）」）。 */
  .qimg {{ display: block; text-align: center; margin: 4px 0; }}
  /* 同时限宽限高：竖长的题图只限宽时会占掉大半页，
     一道填空题被推到下一页，卷面页数凭空翻倍。 */
  .qimg img {{ max-width: 44%; max-height: 55mm; }}
  .cap {{ font-size: 10pt; color:#666; text-align:center; }}
  .ans {{ font-size: 10.5pt; color:#060; border-left: 3px solid #9c9; padding-left: 8px; margin: 2px 0 6px; }}
  /* 无答案题在答案区只印「略」。解释性的说明只在答案页标题下说一次——
     每题都缀一句，一份卷子会重复几十遍同样的话，把卷面弄花。 */
  .todo {{ color:#999; font-size: 9.5pt; }}
  .src {{ color:#999; }}
  .anssheet {{ page-break-before: always; }}
  .anssheet h2 {{ text-align:center; font-size: 16pt; }}
  .blank {{ border-bottom: 1px solid #333; display:inline-block; min-width: 3em; }}
  .katex {{ font-size: 1.05em; }}
  .katex-display {{ margin: 0.4em 0; }}
  @media screen {{
    body {{ max-width: 800px; margin: 0 auto; padding: 24px; }}
    .toolbar {{ position: fixed; top: 8px; right: 8px; }}
    .toolbar button {{ font-size: 14px; padding: 6px 14px; cursor: pointer; }}
  }}
  @media print {{ .toolbar {{ display: none }} }}
</style></head>
<body>
<div class="toolbar"><button onclick="window.print()">打印 / 另存为 PDF</button></div>
<h1>{_esc(paper.title)}</h1>
<div class="meta">{_esc(paper.subject)} · 满分 {paper.total_score:g} 分 · 限时 {paper.duration_minutes} 分钟</div>
{scope_line}
<div class="headrow"><span>姓名：＿＿＿＿＿＿</span><span>班级：＿＿＿＿＿＿</span><span>评分：＿＿＿＿＿＿</span></div>
<div class="note">（打印建议：A4 纵向；答案在最后一页，可单独不打印）</div>
{note}
<div class="questions">
{q_body}
</div>
<div class="anssheet">
<h2>参考答案（家长用）</h2>
<div class="note">（未录入答案的题印「略」）</div>
<div class="questions">
{a_body}
</div>
</div>
{katex_js}
</body></html>"""


def _range_join(seqs: list[int], unit_word: str) -> str:
    """把章号列表压成短串：`第13、15~17章`。与前端 rangeText 同口径。"""
    arr = sorted({int(s) for s in seqs})
    if not arr:
        return ""
    runs: list[tuple[int, int]] = []
    start = prev = arr[0]
    for s in arr[1:]:
        if s == prev + 1:
            prev = s
            continue
        runs.append((start, prev))
        start = prev = s
    runs.append((start, prev))
    return "、".join(
        f"第{a}{unit_word}" if a == b else f"第{a}~{b}{unit_word}"
        for a, b in runs)


def _ensure_writable_temp() -> None:
    """把 TEMP/TMP 指到可写目录。

    本机系统 TEMP 目录不可写，Playwright 启动时 `mkdtemp('playwright-artifacts-')`
    直接 EPERM，表现为「没有可用的浏览器内核」这一误导性报错。
    改 `tempfile.tempdir` 没用——Playwright 的 Node 侧读环境变量，必须改 TEMP/TMP。
    """
    import os
    import tempfile

    def writable(p: str | None) -> bool:
        if not p:
            return False
        try:
            Path(p).mkdir(parents=True, exist_ok=True)
            probe = Path(p) / ".exqm-write-probe"
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
            return True
        except OSError:
            return False

    if writable(os.environ.get("TEMP")) and writable(os.environ.get("TMP")):
        tempfile.tempdir = os.environ.get("TEMP")
        return

    fallback = DATA_DIR / "tmp"
    fallback.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(fallback)
    tempfile.tempdir = str(fallback)
    log.info("系统 TEMP 不可写，已切换到 %s", fallback)


def export_pdf(session: Session, paper: Paper) -> bytes:
    """用 Playwright 把打印视图转成 PDF。未安装时抛 RuntimeError。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise RuntimeError(
            "未安装 playwright：请执行 pip install playwright && playwright install chromium，"
            "或直接使用网页打印视图。") from e
    _ensure_writable_temp()
    # 题图必须内联：set_content() 的基准是 about:blank，file:// 子资源会被拒载
    html_doc = render_paper_html(session, paper, inline_images=True)
    buf = io.BytesIO()
    try:
        with sync_playwright() as p:
            browser = None
            # 优先用 playwright 自带 Chromium；没有就借用系统已装的 Edge/Chrome（免下载）
            for kwargs in ({}, {"channel": "msedge"}, {"channel": "chrome"}):
                try:
                    browser = p.chromium.launch(**kwargs)
                    break
                except Exception:
                    continue
            if browser is None:
                raise RuntimeError("没有可用的浏览器内核")
            page = browser.new_page()
            page.set_content(html_doc, wait_until="networkidle")
            # 页面内联脚本负责把 $...$ 就地渲染成 KaTeX；不等它跑完会截到原始 LaTeX
            try:
                page.wait_for_function(
                    "document.documentElement.getAttribute('data-katex') === 'done'",
                    timeout=15000)
            except Exception:
                log.warning("KaTeX 就绪标记未出现，PDF 中公式可能未渲染")
            pdf = page.pdf(format="A4", print_background=True)
            browser.close()
            buf.write(pdf)
    except Exception as e:
        raise RuntimeError(
            f"PDF 导出失败（{e}）。可执行 playwright install chromium，"
            "或直接用网页打印视图（/view 页面里点『打印』）。") from e
    return buf.getvalue()
