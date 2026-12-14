"""把真实 docx 转成 ExQM 桥接 bundle（读取层）。

本文件只负责**读取**：ZIP → `word/document.xml` → `Para` 流。
切题、拆选项、判题型、图片落盘判据全部在 `word_common` 里，
与 `.doc` 共用同一套规则。

直接解析 `word/document.xml` 的 `m:oMath`，不经 docx-preview → MathML → LaTeX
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
import revsheaf_prep  # noqa: E402
from omml2latex import Unsupported, omml_to_latex  # noqa: E402
import mtef  # noqa: E402
import ole_formula  # noqa: E402
import wmf_render  # noqa: E402
from word_common import (  # noqa: E402
    FORMULA_PLACEHOLDER,
    AssetSink,
    Para,
    build_bundle,
    guess_type,
)
from word_numbering import Defs, Lvl, Numberer, question_prefix  # noqa: E402


def _localname(el) -> str:
    return el.tag.split("}", 1)[1] if "}" in el.tag else el.tag


def _rel_targets(z: zipfile.ZipFile) -> dict[str, str]:
    """rId -> zip 内路径（document.xml 的 Target 相对 `word/`，必须补前缀）。

    漏掉这一步会得到 `media/image1.png`，而 zip 里的实际条目是
    `word/media/image1.png`——`z.read()` 抛 KeyError，所有题图静默丢失。

    **必须同时收 `media/` 与 `embeddings/`。** 早先这里写着
    `if "media/" not in target: continue`，只保留题图，结果所有公式的
    OLE 对象引用都被丢掉：`_latex_of_ole` 查不到 rId，于是每个公式都退回
    图片渲染，Mac 上则全部变成占位符。这个遗漏在 Windows 上看不出来
    （还有 WMF 兜底），是跨平台验证才暴露的。
    """
    try:
        rels = z.read("word/_rels/document.xml.rels").decode("utf-8")
    except KeyError:
        return {}
    names = set(z.namelist())
    out = {}
    for m in re.finditer(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', rels):
        rid, target = m.group(1), m.group(2)
        if "media/" not in target and "embeddings/" not in target:
            continue
        if target.startswith("/"):
            zip_path = target.lstrip("/")
        else:
            zip_path = "word/" + target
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


_SKIP_TAGS = {"rPr", "pPr", "sectPr", "oMathParaPr", "txbxContent"}

_V_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"
_O_OLEOBJECT = "{urn:schemas-microsoft-com:office:office}OLEObject"
_W_OBJECT = W + "object"


def _find_descendant(node, tag: str):
    """在整棵子树里找第一个指定标签。

    **不能用 `node.find(tag)`**：它只查直接子节点，而 `v:imagedata` 与
    `o:OLEObject` 都藏在 `v:shape` / `v:group` 里面，层级不固定。
    早先用 `find` 的结果是 1518 个公式只认出 13 个，其余全部降级成 `□`——
    而这一步是静默的，只有对比数量才看得出来。
    """
    for el in node.iter():
        if el.tag == tag:
            return el
    return None


def _extract_formula(node, z, sink, rels) -> tuple[bool, str | None]:
    """把一个 `w:object`（OLE 公式）转成可用的内容。

    返回 `(是否公式, payload)`，payload 三种形态：
    - `"text:..."`  → LaTeX 源码，写进题干；
    - 相对路径      → 公式图；
    - `None`        → 拿不到，调用方放占位符。

    ## 为什么优先 MTEF 而不是图片

    公式对象旁边有 Word 存的 WMF 预览图，渲染它最省事，但**只有 Windows
    能渲染**：GDI 认 MathType 的私有 ESCAPE 记录，macOS 上没有任何可靠的
    WMF 渲染器（PyMuPDF 打不开，Pillow 字符重叠，libwmf 会静默丢可伸缩括号
    ——把 `sin(π/6-2α)` 画成 `sin π/6-2α`，数学意义就变了）。

    所以走 MTEF：它是公式本体，纯字节，任何平台都能读，解出来是语义
    （一个分数、一个上标），交给 KaTeX 排版。这样 Windows 与 macOS 产出
    完全一致，Mac 可以独立跑完整流程。

    实测 9563 个真实公式：产出 LaTeX 93%（v3 98%、v5 91%），单条 0.30 ms。
    MTEF 判不准则退回 WMF 图（仅 Windows 有效），再不行才放占位符。
    """
    ole_el = _find_descendant(node, _O_OLEOBJECT)
    image_el = _find_descendant(node, _V_IMAGEDATA)

    latex = _latex_of_ole(z, ole_el, rels)
    if latex:
        return True, "text:" + latex

    image_rel = _image_of_ole(z, sink, image_el, rels)
    if image_rel:
        return True, image_rel

    return (ole_el is not None or image_el is not None), None


def _latex_of_ole(z, ole_el, rels) -> str:
    """从 OLE 对象的 `Equation Native` 流解出 LaTeX。"""
    if ole_el is None:
        return ""
    rid = ole_el.get(R + "id")
    if not rid or rid not in rels:
        return ""
    path = rels[rid]
    if not path.lower().endswith(".bin"):
        return ""
    try:
        raw = z.read(path)
    except KeyError:
        return ""
    if not ole_formula.is_math_ole(raw):
        return ""
    mtef_bytes = ole_formula.mtef_of(raw)
    if not mtef_bytes:
        return ""
    return mtef.to_latex(mtef_bytes)


def _image_of_ole(z, sink, image_el, rels) -> str | None:
    """取 OLE 对象的预览图；WMF/EMF 就地渲染成 PNG。"""
    if image_el is None:
        return None
    rid = image_el.get(R + "id")
    if not rid or rid not in rels:
        return None
    preview = rels[rid]
    if preview.lower().endswith((".wmf", ".emf")):
        png = _render_preview(z, preview)
        return sink.save_bytes(png, "png") if png is not None else None
    return _save_zip_entry(sink, z, preview)


_render_cache: dict[str, bytes | None] = {}


def _render_preview(z: zipfile.ZipFile, zip_path: str) -> bytes | None:
    """WMF/EMF 预览图 → PNG。失败返回 None（调用方退回其它表示）。

    ## 缓存键必须是内容哈希，不能是 zip 内路径

    原先用 `zip_path` 做键。但 Word 给媒体的默认命名是
    `word/media/image1.wmf`——**每份文档都是这个名字**，而 `_render_cache`
    是模块级的、跨调用存活。于是批量拆解时第二份起的公式图直接命中第一份
    的缓存，张冠李戴。单份调试完全看不出来，只有连跑多份才会错。

    改用原始字节的 sha256 摘要做键：内容相同才复用，跨文档也安全。
    """
    try:
        raw = z.read(zip_path)
    except KeyError:
        return None

    key = hashlib.sha256(raw).hexdigest()[:16]
    if key in _render_cache:
        return _render_cache[key]

    result = wmf_render.render_wmf(
        raw, max_width=_FORMULA_MAX_WIDTH, max_height=_FORMULA_MAX_HEIGHT)
    png = result[0] if result else None
    _render_cache[key] = png
    return png


def reset_render_cache() -> None:
    """清空渲染缓存。每次拆解开始时调用，避免跨批次累积。

    缓存现在按内容哈希索引，正确性已不依赖清空；但一批卷子里的几百张
    公式图会一直占着内存，批次之间应当释放。
    """
    _render_cache.clear()


_FORMULA_MAX_WIDTH = 520
_FORMULA_MAX_HEIGHT = 150


def _save_zip_entry(sink: AssetSink, z: zipfile.ZipFile, zip_path: str) -> str:
    """把 zip 里的一条媒体条目按内容哈希落盘，返回 bundle 内相对路径。

    读不出字节时原样返回 zip 内路径，让下游自己决定怎么处理，
    **不中断整份文档的转换**：实测 3 份试卷的 `word/media/image2.jpeg`
    CRC 校验失败（文件是坏的），为此丢掉整卷的题目得不偿失。
    `BadZipFile` 与 `KeyError` 都要接住——前者是数据损坏，后者是条目缺失。

    **EMF/WMF 要先渲染成 PNG。** 导入端的图片白名单只收 png/jpg/gif/webp
    （svg/html 会被同源执行脚本，其余格式浏览器不认），而 Word 里插图
    常有 `.emf`——直接按原后缀落盘会让整份 bundle 被拒：
    `images[0] 指向的文件 'xxx.emf' 不是受支持的位图格式`。
    实测一份 24 题的试卷里有 4 张 EMF，整卷导不进去。
    渲染失败就跳过这张图（返回空串），不能让它阻塞其余题目。
    """
    if sink.out_dir is None:
        return zip_path
    try:
        raw = z.read(zip_path)
    except (KeyError, zipfile.BadZipFile, OSError):
        return zip_path
    ext = Path(zip_path).suffix.lstrip(".") or "png"
    if ext.lower() in ("emf", "wmf"):
        rendered = _emf_as_png(raw)
        if rendered is None:
            return ""
        raw, ext = rendered, "png"
    else:
        ext = _canonical_ext(ext)
    return sink.save_keyed(zip_path, raw, ext)


def _canonical_ext(ext: str) -> str:
    """把扩展名收敛成导入端白名单里的那四种。

    Word 里常见 `.jpeg` 与 `.jpg` 混用，而白名单只认 `jpg`——
    按原后缀落盘会让整份 bundle 被拒（`images[0] ... 不是受支持的
    位图格式`），一道题有问题就连累整卷导不进去。

    不认识的一律返回 `png`：导入端按扩展名判 MIME，扩展名与真实内容
    不符时由它自己的嗅探兜底；这里只保证「不会因为后缀写法被挡在门外」。
    """
    lowered = ext.lower()
    if lowered in ("png", "gif", "webp"):
        return lowered
    if lowered in ("jpg", "jpeg", "jpe", "jfif"):
        return "jpg"
    return "png"


def _emf_as_png(raw: bytes) -> bytes | None:
    """把 EMF/WMF 字节渲染成 PNG；失败返回 None。

    渲染器只在 Windows 有效（ctypes 直调 GDI）。其它平台返回 None，
    调用方据此跳过这张图——宁可少一张插图，也不要让整份 bundle 因
    文件格式不被接受而被拒。
    """
    try:
        rendered = wmf_render.render_wmf(raw)
    except (OSError, ValueError):
        return None
    if not rendered:
        return None
    png = rendered[0]
    return png or None


def _numbering_defs(z: zipfile.ZipFile) -> Defs:
    """读 `word/numbering.xml`，建立 `numId → abstractNumId → lvl` 三层映射。

    段落自己的 `numPr` 只给出 `numId`（还可能是 `0`，意思是「显式取消编号」），
    真正的 `numFmt`/`lvlText`/`start` 在这份文件里。不读它就只能知道
    「这一段有编号」，不知道编号长什么样，也就无从判断它是不是题号。
    """
    defs = Defs()
    if "word/numbering.xml" not in z.namelist():
        return defs
    root = ET.fromstring(z.read("word/numbering.xml").decode("utf-8"))

    for abstract in root.findall(W + "abstractNum"):
        abstract_id = abstract.get(W + "abstractNumId")
        levels: dict[int, Lvl] = {}
        for lv in abstract.findall(W + "lvl"):
            ilvl = int(lv.get(W + "ilvl", "0"))
            fmt = lv.find(W + "numFmt")
            text = lv.find(W + "lvlText")
            start = lv.find(W + "start")
            restart = lv.find(W + "lvlRestart")
            levels[ilvl] = Lvl(
                fmt=fmt.get(W + "val") if fmt is not None else "decimal",
                text=text.get(W + "val") if text is not None else "%1",
                start=int(start.get(W + "val")) if start is not None else 1,
                restart=int(restart.get(W + "val")) if restart is not None else None,
            )
        defs.abstracts[abstract_id] = levels

    for num in root.findall(W + "num"):
        num_id = int(num.get(W + "numId"))
        abstract = num.find(W + "abstractNumId")
        if abstract is not None:
            defs.nums[num_id] = abstract.get(W + "val")
        for override in num.findall(W + "lvlOverride"):
            ilvl = int(override.get(W + "ilvl", "0"))
            start = override.find(W + "startOverride")
            if start is not None:
                defs.starts.setdefault(num_id, {})[ilvl] = int(start.get(W + "val"))
    return defs


def _paragraph_numbering(para, defs: Defs) -> tuple[int, int] | None:
    """读段落的 `(numId, ilvl)`；不带编号返回 `None`。

    `numId=0` 是「本段不编号」，必须当成没有编号而不是编号组 0：
    实测大量段落写的就是 `0`，误当成编号组会让题号从 0 开始。
    """
    ppr = para.find(W + "pPr")
    if ppr is None:
        return None
    numpr = ppr.find(W + "numPr")
    if numpr is None:
        return None
    num_el = numpr.find(W + "numId")
    ilvl_el = numpr.find(W + "ilvl")
    num_id = int(num_el.get(W + "val")) if num_el is not None else 0
    ilvl = int(ilvl_el.get(W + "val")) if ilvl_el is not None else 0
    if not num_id or defs.lvl(num_id, ilvl) is None:
        return None
    return num_id, ilvl


def _extract_paragraph(para, rels: dict[str, str], z=None,
                       sink=None) -> Para:
    """按文档顺序抽取段落内容：文字、公式、图片。

    公式有三种形态，都要接住：

    1. `m:oMath` —— Word 自带公式，直接转 LaTeX；
    2. `w:object` + OLE —— 老版 MathType，从预览图或 MTEF 取内容
       （见 `_extract_formula`）；
    3. 纯图片（题干截图）。

    第 2 条曾经完全没有处理，`pict` 还被写进 `_SKIP_TAGS` 直接跳过，
    于是整篇的公式**静默消失**：实测一份 187 个公式的试卷产出 0 个公式、
    `content_format` 仍标 `text`、无任何报错。
    """
    result = Para()

    def walk(node):
        tag = _localname(node)
        if tag == "oMath":
            try:
                latex = omml_to_latex(ET.tostring(node, encoding="unicode"))
                result.runs.append(("math", latex))
                result.has_math = True
            except (Unsupported, ET.ParseError):
                result.runs.append(("text", FORMULA_PLACEHOLDER))
                return

        if tag == "object" and node.tag == _W_OBJECT:
            if z is not None and sink is not None:
                is_formula, payload = _extract_formula(node, z, sink, rels)
                if is_formula:
                    result.has_math = True
                if payload and payload.startswith("text:"):
                    result.runs.append(("math", payload[5:]))
                elif payload:
                    result.runs.append(("image", payload))
                    result.has_image = True
                else:
                    result.runs.append(("text", FORMULA_PLACEHOLDER))
                return
            return

        if tag == "t" and node.tag.startswith("{"):
            if node.tag == W + "t" and node.text:
                result.runs.append(("text", node.text))
            return

        if tag == "blip":
            rid = node.get(R + "embed")
            if rid and rid in rels:
                rel_path = _save_zip_entry(sink, z, rels[rid]) if sink and z else rels[rid]
                if rel_path:
                    result.runs.append(("image", rel_path))
                    result.has_image = True
            return

        if tag in _SKIP_TAGS:
            return

        for child in node:
            walk(child)

    for child in para:
        walk(child)
    return result


def _cell_html(cell, rels: dict[str, str], z=None, sink=None,
               images: list[str] | None = None) -> str:
    """把一个 `w:tc` 单元格转成 `<td>` 内容。

    单元格里可能同时有文字、公式与图片，所以复用 `_extract_paragraph`
    那套抽取逻辑，再包成 HTML。**不能只取文字**：统计题的表格里
    常把公式写在格子里（如 `$\\overline{x}$`）。

    `images` 用来把格内图片的相对路径带出去：题干 HTML 里只有 `[图]`
    占位，路径若不同时收集，题目层的 `images` 就会是空的，
    前端也就没有图可显示（实测「散点图」题 4 张图全丢）。
    """
    parts: list[str] = []
    for p in cell.findall(W + "p"):
        para = _extract_paragraph(p, rels, z, sink)
        if images is not None:
            images.extend(para.images())
        html = para.html()
        if html:
            parts.append(html)
    return "".join(parts)


def _table_html(tbl, rels: dict[str, str], z=None, sink=None,
                images: list[str] | None = None) -> str:
    """把 `w:tbl` 转成 HTML 表格。

    只保留结构（行列与内容），不带样式：样式进 HTML 会与前端主题打架，
    而卷面本来的边框粗细对做题没有信息量。

    合并单元格（`gridSpan` / `vMerge`）按「占位数」补齐空格子而不是
    生成 `colspan`/`rowspan`：题目的原意是「这张表长这样」，
    补齐后每行列数一致，渲染稳定；而 colspan 算错一格会让整表错位，
    在题图里看起来像另一个表。
    """
    rows_html: list[str] = []
    for tr in tbl.findall(W + "tr"):
        cells_html: list[str] = []
        for tc in tr.findall(W + "tc"):
            colspan = 1
            tc_pr = tc.find(W + "tcPr")
            if tc_pr is not None:
                span = tc_pr.find(W + "gridSpan")
                if span is not None:
                    try:
                        colspan = max(1, int(span.get(W + "val") or 1))
                    except (TypeError, ValueError):
                        colspan = 1
            content = _cell_html(tc, rels, z, sink, images)
            cells_html.append(f"<td>{content}</td>")
            for _ in range(colspan - 1):
                cells_html.append("<td></td>")
        if cells_html:
            rows_html.append("<tr>" + "".join(cells_html) + "</tr>")
    if not rows_html:
        return ""
    return ('<table class="qtable"><tbody>'
            + "".join(rows_html) + "</tbody></table>")


def read_paragraphs(path: str | Path, sink: AssetSink) -> list[Para]:
    """把 docx 读成 `Para` 流。这是本模块对外的唯一入口。"""
    z = zipfile.ZipFile(path)
    root = ET.fromstring(z.read("word/document.xml").decode("utf-8"))
    body = root.find(W + "body")
    rels = _rel_targets(z)
    defs = _numbering_defs(z)
    numberer = Numberer(defs)

    paragraphs: list[Para] = []

    def emit(node) -> None:
        """按文档顺序输出段落与表格。

        不能只遍历 `body.findall(W+"p")`：表格是 `w:tbl`，
        那样写会把整张表直接跳过（实测 447 份试卷共 1335 个表格全丢）。
        有些表格还套在 `w:sdt`（内容控件）里，所以递归一层再判断。
        """
        for child in node:
            if child.tag == W + "tbl":
                cell_images: list[str] = []
                html = _table_html(child, rels, z, sink, cell_images)
                if html:
                    tb = Para()
                    tb.runs.append(("table", html))
                    for rel_path in cell_images:
                        if rel_path:
                            tb.runs.append(("image", rel_path))
                            tb.has_image = True
                    paragraphs.append(tb)
                continue
            if child.tag == W + "sdt":
                content = child.find(W + "sdtContent")
                if content is not None:
                    emit(content)
                continue
            if child.tag != W + "p":
                continue
            para = _extract_paragraph(child, rels, z, sink)
            numbering = _paragraph_numbering(child, defs)
            if numbering is not None:
                rendered = numberer.advance(*numbering)
                para.prefix = question_prefix(rendered)
            paragraphs.append(para)

    emit(body)
    return paragraphs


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
    sink = AssetSink(Path(assets_dir) if assets_dir else None,
                     Path(bundle_path) if bundle_path else None)
    paragraphs = read_paragraphs(path, sink)
    book = {
        "role": role, "subject": subject, "grade": grade, "semester": semester,
        "publisher": publisher, "edition_year": edition_year,
        "title": title, "source_file": path.name,
    }
    return build_bundle(paragraphs, book=book, sink=sink,
                        knowledge_points=knowledge_points)


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    src, out = Path(argv[1]), Path(argv[2])
    meta = json.loads(Path(argv[3]).read_text(encoding="utf-8")) if len(argv) > 3 else {}
    prepared = revsheaf_prep.may_prepare(src)
    reset_render_cache()
    try:
        bundle = docx_to_bundle(
            prepared.document,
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
        out.write_text(json.dumps(bundle, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        page_note = prepared.attach_pages(out)
    finally:
        prepared.release()
    math_count = sum(1 for q in bundle["questions"] if q.get("content_format") == "omml")
    opt_count = sum(1 for q in bundle["questions"] if q.get("options"))
    img_count = sum(len(q.get("images", [])) for q in bundle["questions"])
    print(f"题目 {len(bundle['questions'])} 道（含公式 {math_count}、带选项 {opt_count}、"
          f"题图 {img_count} 张，{page_note}）-> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
