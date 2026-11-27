"""把真实 docx 转成 ExQM 桥接 bundle 的参考实现（Python 原型）。

用途：验证 OMML → LaTeX → stem/stem_html 这条链路在真实教辅文档上可行，
并把结论沉淀为 ZhiTi 侧 TypeScript 移植的规格。

直接解析 word/document.xml 的 m:oMath，不经 docx-preview → MathML → LaTeX
两次有损转换。
"""
from __future__ import annotations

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
NS_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"

M = "{%s}" % NS_M
W = "{%s}" % NS_W
R = "{%s}" % NS_R
A = "{%s}" % NS_A
PIC = "{%s}" % NS_PIC

sys.path.insert(0, str(Path(__file__).parent))
from omml2latex import Unsupported, omml_to_latex  # noqa: E402

# 题号：行首 1. / 1、/ (1) / 第1题
QNO = re.compile(r"^\s*(?:第\s*)?(\d{1,3})\s*(?:题)?\s*[.．、)）]?\s*")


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


def _localname(el) -> str:
    return el.tag.split("}", 1)[1] if "}" in el.tag else el.tag


def _rel_targets(z: zipfile.ZipFile) -> dict[str, str]:
    """rId -> media 相对路径。"""
    try:
        rels = z.read("word/_rels/document.xml.rels").decode("utf-8")
    except KeyError:
        return {}
    out = {}
    for m in re.finditer(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', rels):
        rid, target = m.group(1), m.group(2)
        if "media/" in target:
            out[rid] = target.lstrip("/").replace("../", "")
    return out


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
                # 转不了就标记为图片：交给视觉识别兜底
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

        if tag in ("rPr", "pPr", "sectPr", "oMathParaPr", "drawing", "pict") and tag != "drawing":
            return

        for child in node:
            walk(child)

    for child in para:
        walk(child)
    return result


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
) -> dict:
    path = Path(path)
    z = zipfile.ZipFile(path)
    xml = z.read("word/document.xml").decode("utf-8")
    root = ET.fromstring(xml)
    body = root.find(W + "body")
    rels = _rel_targets(z)

    paragraphs: list[Para] = []
    for p in body.findall(W + "p"):
        paragraphs.append(_extract_paragraph(p, rels))

    # 按题号切分题目：题号出现在新段落且段落非空
    questions: list[dict] = []
    current: list[Para] = []
    current_no: str | None = None

    def flush():
        nonlocal current, current_no
        if not current:
            return
        text = "\n".join(p.plain() for p in current if p.plain())
        if not text.strip():
            current = []
            return
        has_math = any(p.has_math for p in current)
        has_image = any(p.has_image for p in current)
        images = []
        for p in current:
            for kind, value in p.runs:
                if kind == "image" and value:
                    images.append({"path": value})
        q = {
            "stem": text,
            "q_type": _guess_type(text),
            "difficulty": 3,
            "knowledge_points": ["待标注"],
            "content_format": "omml" if has_math else ("ocr" if has_image else "text"),
        }
        if current_no:
            q["question_no"] = current_no
        if images:
            q["images"] = images
        questions.append(q)
        current = []
        current_no = None

    for p in paragraphs:
        text = p.plain()
        if not text:
            continue
        m = QNO.match(text)
        if m and current:
            flush()
        if m and m.group(1):
            current_no = m.group(1)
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


def _guess_type(text: str) -> str:
    if re.search(r"[A-D][.．、]", text):
        return "单选题"
    if re.search(r"[（(]\s*[)）]|____", text):
        return "填空题"
    if "证明" in text or "求" in text:
        return "解答题"
    return "其他"


if __name__ == "__main__":
    src = sys.argv[1]
    out = sys.argv[2]
    meta = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
    bundle = docx_to_bundle(
        src,
        title=meta.get("title") or Path(src).stem,
        subject=meta.get("subject", "数学"),
        grade=int(meta.get("grade", 8)),
        semester=meta.get("semester", "上册"),
        publisher=meta.get("publisher", "人教版"),
        edition_year=int(meta.get("edition_year", 2024)),
        role=meta.get("role", "paper_set"),
    )
    Path(out).write_text(json.dumps(bundle, ensure_ascii=False, indent=1), encoding="utf-8")
    math_count = sum(1 for q in bundle["questions"] if q.get("content_format") == "omml")
    print(f"题目 {len(bundle['questions'])} 道，含公式 {math_count} 道 -> {out}")
