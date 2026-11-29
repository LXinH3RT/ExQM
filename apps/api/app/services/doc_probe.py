"""文档探针：从 PDF 里自动读出导入表单要填的元信息。

为什么要做这件事：导入表单有 7 个字段（科目、年级、学期、出版社、版别年份、
资料类型、标题），全部要人手填。其中六项在文件里其实是有线索的——
标题栏印着「八年级上学期期中数学试卷」，PDF 元数据里有 Title，
课本还带大纲。让用户把这六项从页面上抄一遍进表单，既慢又容易抄错，
而抄错之后的表现是「题全被判超纲」或「题进了错的册」，很难反查。

设计原则：**只给建议，不替用户决定**。
- 每项都返回 `value` 与 `evidence`（从哪句读出来的），界面预填但可改。
- 读不到就返回 None，不猜。宁可不填，也不要填一个看起来煞有介事的错值。
- 扫描件没有文字层时，明确返回 `has_text_layer=false`，让界面提示
  「这是扫描件，建议改用本地 Agent 拆解」。

依赖 PyMuPDF。本机项目虚拟环境里那份 `pymupdf` 的 DLL 不完整（导入即报
`_extra` 加载失败），需改用工作区下另安装的一份。因此这里做
「优先 `fitz`，失败再试 `pymupdf`，都失败则返回明确原因」的降级，
而不是让整个导入页 500。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# 中文数字年级 → 数字。只到初三/高三，小学到六年级，覆盖 1-12。
_CN_NUM = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10,
    "初": 0, "高": 0,     # 占位：初一=7、高一=10，由 _grade_from 单独处理
}
_ARABIC_GRADE = re.compile(r"([1-9]|1[0-2])\s*年\s*级")
_CN_GRADE = re.compile(r"([一二三四五六七八九])\s*年\s*级")
_JUNIOR = re.compile(r"初\s*([一二三])")
_SENIOR = re.compile(r"高\s*([一二三])")

SUBJECTS = ["数学", "语文", "英语", "物理", "化学", "生物",
            "历史", "地理", "政治", "道德与法治", "科学", "信息技术"]
# 科目词频计数时忽略的干扰：「数学」出现在「数学试卷」里是对的，
# 但「语文」出现在「语文数学」这种合卷名里也会各命中一次，由词频决胜。

PUBLISHERS = [
    "人教版", "统编版", "部编版", "北师大版", "苏教版", "沪科版",
    "浙教版", "湘教版", "沪教版", "冀教版", "青岛版", "外研版",
    "译林版", "仁爱版", "华师大版", "鲁教版", "北京版",
]
# 「人民教育出版社」这类全称归一为简称
PUBLISHER_ALIASES = {
    "人民教育出版社": "人教版",
    "课程教材研究所": "人教版",
    "北京师范大学出版社": "北师大版",
    "江苏凤凰教育出版社": "苏教版",
    "上海科学技术出版社": "沪科版",
    "浙江教育出版社": "浙教版",
    "湖南教育出版社": "湘教版",
    "上海教育出版社": "沪教版",
    "教育科学出版社": "教科版",
    "外语教学与研究出版社": "外研版",
}

SEMESTER_UP = ("上册", "上学期", "第一学期", "上编", "秋")
SEMESTER_DOWN = ("下册", "下学期", "第二学期", "下编", "春")

# 资料类型判据。顺序有意义：先判纲，再判卷，其余散题。
TEXTBOOK_HINTS = ("目录", "目 录", "CONTENTS", "本册教材", "编写说明")
PAPER_HINTS = ("期中", "期末", "月考", "单元测试", "单元检测", "模拟考",
               "考试时间", "满分", "答题卡", "注意事项", "第Ⅰ卷", "第Ⅱ卷",
               "试卷", "得分", "评卷人")

# 表结构里出现这些字样，基本可确定是课本而不是卷子
_CHAPTER_LINE = re.compile(r"^\s*第\s*[一二三四五六七八九十\d]+\s*[章单元]")

_YEAR = re.compile(r"(20\d{2})")
_EDITION = re.compile(r"(20\d{2})\s*年?\s*(?:版|秋|春|修订)")


@dataclass
class Probe:
    """探测结果。value 为 None 表示「没读到」，不是「读到了空值」。"""
    pages: int = 0
    has_text_layer: bool = False
    scanned_ratio: float = 0.0
    title: str | None = None
    subject: str | None = None
    grade: int | None = None
    semester: str | None = None
    publisher: str | None = None
    edition_year: int | None = None
    role: str | None = None
    toc_entries: int = 0
    evidence: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "pages": self.pages,
            "has_text_layer": self.has_text_layer,
            "scanned_ratio": round(self.scanned_ratio, 3),
            "title": self.title,
            "subject": self.subject,
            "grade": self.grade,
            "semester": self.semester,
            "publisher": self.publisher,
            "edition_year": self.edition_year,
            "role": self.role,
            "toc_entries": self.toc_entries,
            "evidence": self.evidence,
            "notes": self.notes,
        }


def _open_pdf(data: bytes):
    """拿到一个可用的 PDF 打开函数。DLL 缺失时抛 RuntimeError（带说明）。"""
    try:
        import fitz  # PyMuPDF
        return fitz, fitz.open(stream=data, filetype="pdf")
    except Exception:
        pass
    try:
        import pymupdf as fitz2  # 新版包名
        return fitz2, fitz2.open(stream=data, filetype="pdf")
    except Exception as e:
        raise RuntimeError(
            "读取 PDF 需要 PyMuPDF，但当前环境的 PyMuPDF 不可用"
            f"（{type(e).__name__}: {e}）。请在启动服务的环境里装好 "
            "pymupdf（或把可用的那份加入 PYTHONPATH）后重启，"
            "或直接手动填写元信息——拆解本身不依赖这一步。"
        ) from e


def _grade_from(text: str) -> tuple[int | None, str]:
    """从文本里读年级。返回 (年级, 证据)。"""
    m = _ARABIC_GRADE.search(text)
    if m:
        return int(m.group(1)), m.group(0)
    m = _CN_GRADE.search(text)
    if m:
        return _CN_NUM[m.group(1)], m.group(0)
    m = _JUNIOR.search(text)
    if m:
        return 6 + _CN_NUM[m.group(1)], m.group(0)     # 初一=7
    m = _SENIOR.search(text)
    if m:
        return 9 + _CN_NUM[m.group(1)], m.group(0)     # 高一=10
    return None, ""


def _pick_by_count(text: str, words: list[str]) -> tuple[str | None, str]:
    """按出现次数挑一个。并列时按列表顺序取靠前的（列表本身按常用度排序）。"""
    best, best_n, best_w = None, 0, ""
    for w in words:
        n = text.count(w)
        if n > best_n:
            best, best_n, best_w = w, n, w
    return best, (f"出现 {best_n} 次「{best_w}」" if best else "")


def _role_from(text: str, toc_entries: int) -> tuple[str | None, str]:
    """资料类型：纲 / 卷 / 散题。

    判据按可靠性排序：
    1. 有大纲（TOC）且大纲条目里有「第X章」→ 课本。
    2. 正文里出现「目录」且后面跟着连续的章节行 → 课本。
    3. 出现期中/期末/满分/答题卡这类卷面用语 → 试卷。
    4. 其余 → 散题（教辅、讲义、自制资料）。

    这个顺序不能反：很多教辅也印「目录」，但它们的目录是「第1讲」而不是
    「第X章」；反过来，试卷里几乎不会出现成片的章节行。
    """
    chapter_lines = sum(1 for line in text.splitlines() if _CHAPTER_LINE.match(line))

    if toc_entries >= 3:
        return "textbook", f"PDF 自带大纲 {toc_entries} 条"
    if chapter_lines >= 3 and any(h in text for h in TEXTBOOK_HINTS):
        return "textbook", f"出现 {chapter_lines} 行章节标题与「目录」字样"

    hits = [h for h in PAPER_HINTS if h in text]
    if len(hits) >= 2:
        return "paper", "出现卷面用语：" + "、".join(hits[:4])
    if hits:
        return "paper", "出现卷面用语：" + "、".join(hits[:2])
    return "misc", "未发现目录或卷面特征"


def _publisher_from(text: str) -> tuple[str | None, str]:
    for full, short in PUBLISHER_ALIASES.items():
        if full in text:
            return short, f"出现「{full}」"
    for p in PUBLISHERS:
        if p in text:
            return p, f"出现「{p}」"
    return None, ""


def _semester_from(text: str) -> tuple[str | None, str]:
    up = [w for w in SEMESTER_UP if w in text]
    down = [w for w in SEMESTER_DOWN if w in text]
    if up and not down:
        return "上册", f"出现「{up[0]}」"
    if down and not up:
        return "下册", f"出现「{down[0]}」"
    if up and down:
        # 两者都出现时看谁更靠前：标题通常在文首
        iu = min(text.find(w) for w in up)
        idn = min(text.find(w) for w in down)
        return ("上册", f"「{up[0]}」更靠前") if iu < idn else ("下册", f"「{down[0]}」更靠前")
    return None, ""


def probe_pdf(data: bytes, filename: str = "", max_pages: int = 8) -> dict:
    """探测一份 PDF 的元信息。不抛异常（除了解析器缺失）。

    只读前 max_pages 页正文：封面、标题栏、目录都在前几页，读全本对结果
    没有帮助，只会让一份 200 页的扫描件卡住十几秒。
    """
    fitz, doc = _open_pdf(data)
    out = Probe()
    try:
        out.pages = len(doc)
        # PDF 元数据里的 Title 往往最准（排版软件写入的真实书名）
        meta_title = (doc.metadata or {}).get("title") or ""
        toc = doc.get_toc() or []
        out.toc_entries = len(toc)

        chunks: list[str] = []
        empty = 0
        limit = min(len(doc), max_pages)
        for i in range(limit):
            t = doc.load_page(i).get_text() or ""
            if len(t.strip()) < 20:
                empty += 1
            chunks.append(t)
        body = "\n".join(chunks)
        out.has_text_layer = len(body.strip()) >= 80
        out.scanned_ratio = (empty / limit) if limit else 0.0
    finally:
        doc.close()

    # 标题：优先 PDF 元数据，其次首页第一行有意义的文本，最后用文件名
    if meta_title.strip():
        out.title = meta_title.strip()
        out.evidence["title"] = "PDF 元数据 Title"
    else:
        first_lines = [l.strip() for l in body.splitlines() if l.strip()]
        cand = next((l for l in first_lines if len(l) >= 6 and not l.isdigit()), None)
        if cand:
            out.title = cand[:80]
            out.evidence["title"] = "首页首行"
        elif filename:
            out.title = Path(filename).stem
            out.evidence["title"] = "文件名"

    # 探测用的检索文本：标题 + 正文前 4000 字。标题里的信息密度最高，
    # 正文太长时科目词频会被真题内容带偏（一道应用题里出现八次「数学」）。
    hay = (out.title or "") + "\n" + body[:4000]

    out.subject, ev = _pick_by_count(hay, SUBJECTS)
    if out.subject:
        out.evidence["subject"] = ev

    out.grade, ev = _grade_from(hay)
    if out.grade:
        out.evidence["grade"] = ev

    out.semester, ev = _semester_from(hay)
    if out.semester:
        out.evidence["semester"] = ev

    out.publisher, ev = _publisher_from(hay)
    if out.publisher:
        out.evidence["publisher"] = ev

    m = _EDITION.search(hay) or _YEAR.search(hay)
    if m:
        out.edition_year = int(m.group(1))
        out.evidence["edition_year"] = f"出现「{m.group(0)}」"

    out.role, ev = _role_from(body, out.toc_entries)
    out.evidence["role"] = ev

    if not out.has_text_layer:
        out.notes.append(
            "这份文件没有可读的文字层（扫描件或转曲件）：科目/年级等信息无法自动读取，"
            "且内置视觉拆解的成功率较低，建议改用本地 Agent 拆解。")
    if out.scanned_ratio and out.scanned_ratio > 0.5 and out.has_text_layer:
        out.notes.append(
            f"前 {limit} 页中有 {int(out.scanned_ratio * limit)} 页几乎没有文字，"
            "可能是图文混排或部分页为扫描图。")
    if not out.toc_entries:
        out.notes.append("PDF 没有内嵌大纲。若是课本，目录需要拆解时另行识别。")

    return out.as_dict()
