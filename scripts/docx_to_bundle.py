"""把真实 docx 转成 ExQM 桥接 bundle 的参考实现（Python 原型）。

用途：验证 OMML → LaTeX → stem/stem_html 这条链路在真实教辅文档上可行，
并把结论沉淀为 ZhiTi 侧 TypeScript 移植的规格。

直接解析 word/document.xml 的 m:oMath，不经 docx-preview → MathML → LaTeX
两次有损转换。

产物形态：
- 题干为纯文本 + `$...$` 定界的内联公式，图片以 `[图]` 占位（与桥接契约一致）；
- 选项拆到 `options` 数组，便于前端与组卷按结构化字段使用；
- docx 内嵌图片按内容哈希落到 `<bundle名>_assets/`，bundle 里写相对路径，
  导入时由 `bundle_import._save_image` 收进资料库；
- `content_format` 只描述「内容是怎么产生的」：有公式 = omml，否则 text。
  带插图不等于 OCR —— 文字仍来自文字层，误标成 ocr 会让重导永久转人工。

用法：
    python scripts/docx_to_bundle.py 卷子.docx 产物/bundle.json meta.json
    # meta.json: {"title": "...", "subject": "数学", "grade": 8, ...}
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

NS_M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"

M = "{%s}" % NS_M
W = "{%s}" % NS_W
R = "{%s}" % NS_R
A = "{%s}" % NS_A

sys.path.insert(0, str(Path(__file__).parent))
from omml2latex import Unsupported, omml_to_latex  # noqa: E402

# 题号必须在数字之后带分隔符，否则会把 "2026-2027学年…" 的头三位当成第 202 题。
# 两种写法都收：`1.` / `1、` / `第1题`。
QNO_DOT = re.compile(r"^\s*(\d{1,3})\s*[.．、]\s*(?!\d)")
QNO_CN = re.compile(r"^\s*第\s*(\d{1,3})\s*题\s*[.．、:：]?\s*")

# 选项行：A．xxx B．xxx。不用「前一个字符不是字母数字」来界定——
# 形如 `A．3B．5C．9D．15` 的短选项，字母前面紧贴数字，那样会整块切不开。
# 改为：先收集全部候选字母位置，再要求 A→B→C→D 严格递增有序。
_OPT_MARK = re.compile(r"[A-D][.．、]")

# 填空题信号
BLANK_LINE = re.compile(r"_{2,}|＿{2,}|\(\s*\)|（\s*）")
# Word 里常用「连续空格 + 句号」留空，如「周长为          ．」
BLANK_TAIL = re.compile(r"(\s{4,}|＝|=)\s*[.．。]?\s*$")

# 解答题信号
PROOF_HINT = re.compile(r"求证|证明|探究|说明理由")
DRAW_HINT = re.compile(r"画出|作出|尺规作图|保留作图痕迹")
CALC_HINT = re.compile(r"计算|化简|求值|解方程|因式分解")
SOLVE_HINT = re.compile(r"求\s*\S*的")
SUB_ITEM = re.compile(r"^\s*[（(]\s*\d{1,2}\s*[)）]", re.M)


@dataclass
class Para:
    runs: list[tuple[str, str]] = field(default_factory=list)   # (kind, value): text | math | image
    has_math: bool = False
    has_image: bool = False

    def plain(self) -> str:
        out = []
        for kind, value in self.runs:
            if kind == "text":
                out.append(value)
            elif kind == "math":
                out.append(f"${value}$")
            else:
                out.append("[图]")
        return "".join(out).strip()

    def images(self) -> list[str]:
        return [v for k, v in self.runs if k == "image" and v]


def _localname(el) -> str:
    return el.tag.split("}", 1)[1] if "}" in el.tag else el.tag


def _rel_targets(z: zipfile.ZipFile) -> dict[str, str]:
    """rId -> zip 内路径（document.xml 的 Target 相对 `word/`，必须补前缀）。

    漏掉这一步会得到 `media/image1.png`，而 zip 里的实际条目是
    `word/media/image1.png`——`z.read()` 抛 KeyError，所有题图静默丢失。
    """
    try:
        rels = z.read("word/_rels/document.xml.rels").decode("utf-8")
    except KeyError:
        return {}
    names = set(z.namelist())
    out = {}
    for m in re.finditer(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', rels):
        rid, target = m.group(1), m.group(2)
        if "media/" not in target:
            continue
        if target.startswith("/"):            # 包内绝对路径
            zip_path = target.lstrip("/")
        else:                                  # 相对 word/
            zip_path = "word/" + target
        # 统一消掉 ../ 与 ./
        parts: list[str] = []
        for seg in zip_path.split("/"):
            if seg in ("", "."):
                continue
            if seg == "..":
                if parts:
                    parts.pop()
                continue
            parts.append(seg)
        resolved = "/".join(parts)
        if resolved in names:
            out[rid] = resolved
        elif zip_path in names:
            out[rid] = zip_path
    return out


_SKIP_TAGS = {"rPr", "pPr", "sectPr", "oMathParaPr", "pict", "txbxContent"}


def _extract_paragraph(para, rels: dict[str, str]) -> Para:
    """按文档顺序抽取段落内容：文字、公式、图片。"""
    result = Para()

    def walk(node):
        tag = _localname(node)
        if tag == "oMath":
            try:
                latex = omml_to_latex(ET.tostring(node, encoding="unicode"))
                result.runs.append(("math", latex))
                result.has_math = True
            except (Unsupported, ET.ParseError):
                # 转不了就标记为图片：交给视觉识别兜底，绝不产出错误 LaTeX
                result.runs.append(("image", ""))
                result.has_image = True
            return

        if tag == "t":
            if node.text:
                result.runs.append(("text", node.text))
            return

        if tag == "blip":
            rid = node.get(R + "embed")
            if rid and rid in rels:
                result.runs.append(("image", rels[rid]))
                result.has_image = True
            return

        if tag in _SKIP_TAGS:
            return

        for child in node:
            walk(child)

    for child in para:
        walk(child)
    return result


def _match_qno(text: str) -> str | None:
    for rx in (QNO_DOT, QNO_CN):
        m = rx.match(text)
        if m:
            return m.group(1)
    return None


def _split_options(text: str) -> tuple[str, list[str]]:
    """把「题干 + A．… B．… C．… D．…」拆成 (题干, 选项列表)。

    三道护栏，避免误切：
    1. 选项链必须以 A 开头并严格递增（`A．3B．5C．9D．15` 这类短选项也成立）；
    2. 第一个选项必须落在行首（前面是换行或整段开头）——题干里的
       「记作 A．B．」不是选项；
    3. 至少两个选项，否则保持整段题干。
    """
    marks = [(m.group(0)[0], m.start(), m.end()) for m in _OPT_MARK.finditer(text)]
    if not marks:
        return text, []

    order = "ABCD"
    best: list[tuple[str, int, int]] = []
    for i, first in enumerate(marks):
        if first[0] != "A":
            continue
        chain = [first]
        nxt = 1
        for m in marks[i + 1:]:
            if nxt < len(order) and m[0] == order[nxt]:
                chain.append(m)
                nxt += 1
        if len(chain) > len(best):
            best = chain

    if len(best) < 2:
        return text, []

    start = best[0][1]
    if start > 0 and text[start - 1] not in "\n\r":
        return text, []

    head = text[:start].rstrip()
    options: list[str] = []
    for k, (_, _, end) in enumerate(best):
        stop = best[k + 1][1] if k + 1 < len(best) else len(text)
        options.append(text[end:stop].strip())
    if not any(options):
        return text, []
    return head, options


def _strip_qno(text: str, qno: str) -> str:
    """去掉题干开头的题号前缀，题号单独存在 question_no 字段里。"""
    for rx in (QNO_DOT, QNO_CN):
        m = rx.match(text)
        if m and m.group(1) == qno:
            return text[m.end():].strip()
    return text


# 行尾留空作答的信号。公式以 `=$` 收尾时行末是 `$` 而非等号，故允许一个右定界符。
_ASSIGN_TAIL = re.compile(r"[=＝]\s*\$?\s*$", re.M)


def _guess_type(stem: str, options: list[str]) -> str:
    """题型粗判，**只产出四类名**（单选/多选/填空/解答）。

    只覆盖最常见的几种卷面形态。真实题型的最终裁定交给人工复核
    （导入后一律是 draft，待审核页可改），这里不追求全对。

    这里不再输出 `计算题`/`其他` 这类旧名：别名表虽然接得住它们，
    但新产物应当直接写四类，否则「库里只能有四类值」靠的是下游兜底
    而不是上游自律，日后去掉别名表就会立刻出问题。
    """
    if len(options) >= 2:
        return "单选题"
    if PROOF_HINT.search(stem):
        return "解答题"
    if CALC_HINT.search(stem):
        # 计算题按现行口径归填空题（见 services/qtypes.py 的别名表说明）
        return "填空题"
    body = stem.replace("[图]", "")
    subs = SUB_ITEM.findall(body)
    if len(subs) >= 2:
        # 一组小题里过半以等号结尾、留空作答 → 填空，否则是解答
        assigns = len(_ASSIGN_TAIL.findall(body))
        return "填空题" if assigns * 2 >= len(subs) else "解答题"
    if BLANK_LINE.search(body) or BLANK_TAIL.search(body):
        return "填空题"
    if DRAW_HINT.search(body) or SOLVE_HINT.search(body):
        return "解答题"
    # 兜底：认不出的形态按解答题，学生写过程总能作答
    return "解答题"


class _AssetSink:
    """把 docx 内嵌图片按内容哈希写盘，返回 bundle 内的相对路径。"""

    def __init__(self, out_dir: Path | None, bundle_path: Path | None):
        self.out_dir = out_dir
        self.bundle_path = bundle_path
        self.saved: dict[str, str] = {}

    def rel(self, zip_path: str, z: zipfile.ZipFile) -> str:
        if zip_path in self.saved:
            return self.saved[zip_path]
        if self.out_dir is None:
            self.saved[zip_path] = zip_path       # 不落盘：保留 zip 内路径待人工补
            return zip_path
        try:
            raw = z.read(zip_path)
        except KeyError:
            self.saved[zip_path] = zip_path
            return zip_path
        ext = Path(zip_path).suffix.lstrip(".") or "png"
        digest = hashlib.sha256(raw).hexdigest()[:16]
        self.out_dir.mkdir(parents=True, exist_ok=True)
        target = self.out_dir / f"{digest}.{ext}"
        if not target.exists():
            target.write_bytes(raw)
        base = self.bundle_path.parent if self.bundle_path else Path(".")
        rel = target.resolve().relative_to(base.resolve()) if base.resolve() in target.resolve().parents \
            else target
        self.saved[zip_path] = str(rel).replace("\\", "/")
        return self.saved[zip_path]


def docx_to_bundle(
    path: str | Path,
    *,
    title: str,
    subject: str,
    grade: int,
    semester: str,
    publisher: str,
    edition_year: int,
    role: str = "paper_set",
    assets_dir: str | Path | None = None,
    bundle_path: str | Path | None = None,
    knowledge_points: list[str] | None = None,
) -> dict:
    path = Path(path)
    z = zipfile.ZipFile(path)
    root = ET.fromstring(z.read("word/document.xml").decode("utf-8"))
    body = root.find(W + "body")
    rels = _rel_targets(z)
    sink = _AssetSink(Path(assets_dir) if assets_dir else None,
                      Path(bundle_path) if bundle_path else None)

    paragraphs = [_extract_paragraph(p, rels) for p in body.findall(W + "p") if p.tag == W + "p"]

    # 第一道带题号的段落之前是标题/考场说明，不是题目
    first_q = next((i for i, p in enumerate(paragraphs)
                    if p.plain() and _match_qno(p.plain())), None)
    preamble = len(paragraphs) if first_q is None else first_q

    questions: list[dict] = []
    current: list[Para] = []
    current_no: str | None = None

    def flush():
        nonlocal current, current_no
        if not current:
            return
        lines = [p.plain() for p in current if p.plain()]
        text = "\n".join(lines)
        if not text.strip():
            current, current_no = [], None
            return
        has_math = any(p.has_math for p in current)
        images: list[dict] = []
        for p in current:
            for zip_path in p.images():
                if zip_path:
                    images.append({"path": sink.rel(zip_path, z)})
        head, options = _split_options(text)
        if current_no:
            head = _strip_qno(head, current_no)
        stem = head or text
        q = {
            "stem": stem,
            "q_type": _guess_type(stem, options),
            "difficulty": 3,
            "knowledge_points": list(knowledge_points or ["待标注"]),
            "content_format": "omml" if has_math else "text",
        }
        if options:
            q["options"] = options
        if current_no:
            q["question_no"] = current_no
        if images:
            q["images"] = images
        questions.append(q)
        current, current_no = [], None

    for i, p in enumerate(paragraphs):
        text = p.plain()
        if i < preamble or not text:
            continue
        no = _match_qno(text)
        if no and current:
            flush()
        if no:
            current_no = no
        current.append(p)
    flush()

    return {
        "schema_version": 1,
        "book": {
            "role": role, "subject": subject, "grade": grade, "semester": semester,
            "publisher": publisher, "edition_year": edition_year,
            "title": title, "source_file": path.name,
        },
        "questions": questions,
    }


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    src, out = Path(argv[1]), Path(argv[2])
    meta = json.loads(Path(argv[3]).read_text(encoding="utf-8")) if len(argv) > 3 else {}
    bundle = docx_to_bundle(
        src,
        title=meta.get("title") or src.stem,
        subject=meta.get("subject", "数学"),
        grade=int(meta.get("grade", 8)),
        semester=meta.get("semester", "上册"),
        publisher=meta.get("publisher", "人教版"),
        edition_year=int(meta.get("edition_year", 2024)),
        role=meta.get("role", "paper_set"),
        assets_dir=out.parent / f"{out.stem}_assets",
        bundle_path=out,
        knowledge_points=meta.get("knowledge_points"),
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bundle, ensure_ascii=False, indent=1), encoding="utf-8")
    math_count = sum(1 for q in bundle["questions"] if q.get("content_format") == "omml")
    opt_count = sum(1 for q in bundle["questions"] if q.get("options"))
    img_count = sum(len(q.get("images", [])) for q in bundle["questions"])
    print(f"题目 {len(bundle['questions'])} 道（含公式 {math_count}、带选项 {opt_count}、"
          f"题图 {img_count} 张）-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
