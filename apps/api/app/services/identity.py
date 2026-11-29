"""题目的身份判定与撞车处理。

核心概念（见 docs/数据模型与实施决策.md）：
- 身份：试卷题按 (batch_id, question_no) 槽位；无题号题按 (subject, grade, content_hash)
- 撞车：按「槽位关系」与「内容差异」判定，结果分六类
- 三层保护：内容按规则更新；答案「新空不覆盖旧非空」；人工判定永不覆盖

阈值标定说明见 docs/ 与 tests/test_identity_matrix.py。核心事实：内容相似度
在 0.71–0.94 区间内既包含「同一题被修改」也包含「同模板的不同题」，无法用
高档位阈值切开；能可靠区分的只有「完全不是同一题」（<0.55）。因此：
- 低于 0.55 → 判为两道题（重切后错位）
- 高于 0.55 → 视为同一题的修改，再按 content_format 决定是否允许自动覆盖
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import ImportBatch, Question, QuestionSource, ReviewQueue

# 「完全不是同一题」的判据。标定数据：
#   真实错位案例 0.000 / 0.065 / 0.400；同模板不同题 0.712 起
# 0.55 落在唯一的天然空隙内。
MISPLACED_THRESHOLD = 0.55

# 内容字段：修订时按规则更新
CONTENT_FIELDS = (
    "stem", "stem_html", "options", "analysis", "q_type", "difficulty",
    "knowledge_points", "images", "content", "content_format",
)

# 人工判定字段：永不覆盖
HUMAN_FIELDS = ("status", "scope_status", "unit_id", "scope_reason")

# 「答案/附属信息」字段：与身份无关，可安全同步
DETAIL_FIELDS = ("analysis", "difficulty", "knowledge_points", "images",
                 "stem_html", "content", "content_format")


# ---------------------------------------------------------------- 判定结果

IDEMPOTENT = "idempotent"            # 同槽位，内容与元数据全同 → 静默跳过
SLOT_SYNC = "slot_sync"             # 同槽位，内容同但题号/页码变了 → 只同步槽位元数据
DETAIL_UPDATE = "detail_update"     # 同槽位，身份相同（content_hash 同），附属字段变 → 原地补
REVISION = "revision"               # 同槽位，身份变了但可自动覆盖（纯文字 + 确定性来源）
HIGH_RISK = "high_risk"             # 同槽位，身份变了但不可自动覆盖 → 保留旧内容，转待复核
MISPLACED = "misplaced"             # 同槽位，内容完全不像 → 判为两道题
SOURCE_MERGE = "source_merge"       # 异槽位，内容相同 → 同一题的另一个来源
NEW = "new"                         # 异槽位，内容不同 → 新题


# ---------------------------------------------------------------- 基础工具

def compute_content_hash(subject: str, grade: int, q: dict) -> str:
    """内容身份哈希。

    不含 answer：空白卷入后补答案重导不应被判为新题。
    不含 stem_html：KaTeX 版本升级会让 HTML 变化。
    不含 difficulty/analysis/images：这些是人工频繁编辑的字段。

    q_type 先归一再用：`计算题` 与 `解答题` 是同一个类型的两个写法，
    若按原文入哈希，同一道题换个写法重导就会变成两道题。
    """
    from . import qtypes as qtypes_svc

    raw_type = q.get("q_type")
    q_type = (raw_type if raw_type in qtypes_svc.CANONICAL_TYPES
              else qtypes_svc.normalize_q_type(raw_type, q.get("options"), q.get("answer")))
    raw = json.dumps(
        [subject, grade, q.get("stem", ""), q_type, q.get("options")],
        ensure_ascii=False, sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


_PUNCT = re.compile(r"[\s，。、；：！？（）()\[\]【】\"'“”‘’,.;:!?\-—_]+")


def normalize_stem(s: str) -> str:
    """比对前归一：去掉空白与常见标点，保留实质字符。"""
    return _PUNCT.sub("", (s or "").lower())


def stems_similar(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize_stem(a), normalize_stem(b)).ratio()


def has_visual_content(q: dict) -> bool:
    """表面检测：内容是否涉及公式或图片。

    作为 content_format 的兜底校验——即使来源没标注，只要出现公式/图片
    就按高风险处理。三类信号都要查：
    - stem 中的 $ 定界符（桥接契约要求公式带定界符写在纯文本里）
    - stem_html 中的 KaTeX 输出
    - content 中的 math / figure 节点
    - images 非空
    """
    if q.get("images"):
        return True
    stem = q.get("stem") or ""
    if "$" in stem or "\\(" in stem or "\\[" in stem:
        return True
    html = q.get("stem_html") or ""
    if 'class="katex"' in html or "class='katex'" in html:
        return True
    content = q.get("content")
    if isinstance(content, dict):
        for node in content.get("content") or []:
            if not isinstance(node, dict):
                continue
            if node.get("type") in ("mathInline", "mathBlock", "figure"):
                return True
            for child in node.get("content") or []:
                if isinstance(child, dict) and child.get("type") in ("mathInline", "mathBlock", "figure"):
                    return True
    return False


def is_risky(q: dict) -> bool:
    """自动覆盖是否不安全。

    视觉识别的结果不是确定函数（同图两次可能得到不同 LaTeX），
    因此 OCR 来源一律转人工；含公式/图片的内容同样转人工。
    """
    return (q.get("content_format") == "ocr") or has_visual_content(q)


def _norm_qno(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


# ---------------------------------------------------------------- 查找

def find_question_by_content(session: Session, subject: str, grade: int,
                             content_hash: str) -> Question | None:
    return session.scalar(select(Question).where(
        Question.subject == subject,
        Question.grade == grade,
        Question.content_hash == content_hash,
    ))


def find_source_by_slot(session: Session, batch_id: int,
                        question_no: str | None) -> QuestionSource | None:
    """按题号槽位查已有来源行。question_no 为 None 时不参与槽位匹配。"""
    if question_no is None:
        return None
    return session.scalar(select(QuestionSource).where(
        QuestionSource.batch_id == batch_id,
        QuestionSource.question_no == question_no,
        QuestionSource.unbound == 0,
    ))


def find_source_by_seq(session: Session, batch_id: int,
                       seq_in_batch: int | None) -> QuestionSource | None:
    """按文档内排列序查已有来源行。

    这是重导对齐的正确依据：题号本身可能就是本次要修正的对象，
    拿它定位会漏掉旧槽位，导致一题占两个题号。
    """
    if seq_in_batch is None:
        return None
    return session.scalar(select(QuestionSource).where(
        QuestionSource.batch_id == batch_id,
        QuestionSource.seq_in_batch == seq_in_batch,
        QuestionSource.unbound == 0,
    ))


def batch_can_align_by_seq(session: Session, batch_id: int, incoming_count: int) -> bool:
    """题数与旧批次一致时才可按 seq 对齐，否则整体按内容哈希重比。"""
    total = session.scalar(select(func.count()).select_from(QuestionSource).where(
        QuestionSource.batch_id == batch_id,
        QuestionSource.unbound == 0,
    ))
    if not total:
        return False
    return total == incoming_count


# ---------------------------------------------------------------- 差异判定

def _image_keys(images) -> list[str]:
    """把 images 归一成「内容指纹 + 次序」的可比较序列。

    落盘文件名就是内容哈希（`bundle_import._save_image`），所以比较文件名
    等价于比较「这张图是不是同一张图」，而不受目录差异影响：
    库里存的是 `images/<册名>/<sha16>.png`，bundle 里写的是 `xxx_assets/q08.png`，
    两者字面永不相同，但经导入落盘后都会变成 `<sha16>.png`。
    """
    keys = []
    for item in images or []:
        if isinstance(item, str):
            path = item
        elif isinstance(item, dict):
            path = item.get("path") or item.get("data_url") or ""
        else:
            path = ""
        keys.append(path.replace("\\", "/").rsplit("/", 1)[-1])
    return keys


def _same_detail(q: Question, incoming: dict) -> bool:
    """除身份字段外，其余可见字段是否也一致（用于幂等判定）。

    images 必须参与比较：题图重裁、补拍、换图都不会改变 content_hash
    （哈希只含 stem/q_type/options），若不比较 images，「只换题图」的重导
    会被判成幂等而静默丢弃新图——库里还会多出一个再没人引用的孤儿文件。
    """
    if (q.analysis or None) != (incoming.get("analysis") or None):
        return False
    if (q.difficulty or 3) != (incoming.get("difficulty") or 3):
        return False
    if (q.knowledge_points or []) != (incoming.get("knowledge_points") or []):
        return False
    if (q.content_format or "text") != (incoming.get("content_format") or "text"):
        return False
    if _image_keys(q.images) != _image_keys(incoming.get("images")):
        return False
    return True


def classify(session: Session, batch: ImportBatch, incoming: dict,
             subject: str, grade: int,
             batch_size: int = 0) -> tuple[str, Question | None, QuestionSource | None]:
    """判定撞车类型。返回 (类型, 命中的题目, 命中的来源行)。

    查找顺序：先按题号槽位（最可靠），找不到再尝试按 seq 对齐——
    后者用于「题号被修正」的情形，因此必须加相似度护栏，否则会把
    「新增的一道题」误判成「第 N 个槽位被改写」。
    """
    question_no = _norm_qno(incoming.get("question_no"))
    seq = incoming.get("seq_in_batch")
    stem = incoming.get("stem") or ""

    source = find_source_by_slot(session, batch.id, question_no)
    if source is None and batch_can_align_by_seq(session, batch.id, batch_size):
        candidate = find_source_by_seq(session, batch.id, seq)
        # 护栏：只有内容确实像同一题时才认为这是「题号修正」
        if candidate is not None and candidate.question is not None and \
                stems_similar(candidate.question.stem, stem) >= MISPLACED_THRESHOLD:
            source = candidate

    content_hash = compute_content_hash(subject, grade, incoming)

    if source is not None:
        q = source.question
        same_identity = q.content_hash == content_hash
        if same_identity:
            # 身份未变：题号/页码变了只同步槽位，其余字段按明细更新
            slot_changed = (source.question_no != question_no) or \
                           (source.source_page != incoming.get("source_page"))
            if slot_changed or not _same_detail(q, incoming):
                return SLOT_SYNC, q, source
            return IDEMPOTENT, q, source

        if stems_similar(q.stem, stem) < MISPLACED_THRESHOLD:
            return MISPLACED, q, source
        q_visual = is_risky({"stem_html": q.stem_html,
                             "images": q.images,
                             "content": q.content,
                             "stem": q.stem})
        if is_risky(incoming) or q_visual:
            return HIGH_RISK, q, source
        return REVISION, q, source

    # 无槽位命中：按内容找同一题的另一个来源
    q = find_question_by_content(session, subject, grade, content_hash)
    if q is not None:
        return SOURCE_MERGE, q, None
    return NEW, None, None


# ---------------------------------------------------------------- 单题可用性

# 只含这些字符视为「没有实质内容」：占位符、空白、标点、括号。
# 刻意不设「最短长度」阈值——真实题面可以很短（`口算：2+3=`），
# 而任意长度阈值都会误伤这类题；能确定判死的只有「根本没有字」。
_MEANINGLESS = re.compile(
    r"^[\s\W_]*$|^(?:\[图\]|（\s*）|\(\s*\)|\s*_+\s*)+$", re.UNICODE)


def _has_substance(stem: str) -> bool:
    """题干是否有实质内容（至少一个字母、数字或汉字）。"""
    if not stem.strip():
        return False
    if _MEANINGLESS.match(stem):
        return False
    # 去掉占位符后再判：`[图]` + 标点 仍然不算题面
    body = stem.replace("[图]", "")
    return bool(re.search(r"[0-9A-Za-z\u4e00-\u9fff\u3040-\u30ff]", body))


def check_question_ready(q: dict) -> list[str]:
    """检查一道拆解产物是否具备入库条件。返回问题清单，空表示合格。

    判据刻意保守：只挡「明显不可用」的情形，不做质量评判。
    拆解方识别出一段乱码、漏了题型、或题面只剩一个占位符，这些拦；
    至于题目难不难、知识点标得准不准，那不归这里管。

    题型检查看的是**拆解端给的原始值**，不是归一后的值：归一函数对空串也会
    给出兜底类型，若在这里查归一结果，「缺少题型」这个缺陷就永远检不出来——
    一道没标题型的题会被悄悄塞进解答题，卷面排版随之出错。
    """
    from . import qtypes as qtypes_svc

    problems: list[str] = []

    stem = (q.get("stem") or "")
    if not stem.strip():
        problems.append("题干为空")
    elif not _has_substance(stem):
        problems.append(f"题干没有实质内容：{stem.strip()!r}")

    raw_type = (q.get("q_type") or "").strip()
    if not raw_type:
        problems.append("缺少题型")

    if not [k for k in (q.get("knowledge_points") or []) if str(k).strip()]:
        problems.append("缺少知识点（无法对纲，也无法进入组卷池）")

    # 选择题必须有两个以上选项，否则「选一个」无从谈起。
    # 判据用归一后的类型：`选择`、`多选`、`单项选择` 都算选择题。
    options = q.get("options") or []
    resolved = qtypes_svc.normalize_q_type(raw_type, options, q.get("answer"))
    if resolved in (qtypes_svc.SINGLE, qtypes_svc.MULTI) and len(options) < 2:
        problems.append(f"{resolved}只有 {len(options)} 个选项")

    # 图片路径存在性由 _save_image 兜底，但挂空图会让卷面出现破图
    for i, img in enumerate(q.get("images") or []):
        if isinstance(img, dict) and not (img.get("path") or img.get("data_url")):
            problems.append(f"第 {i + 1} 张题图既无 path 也无 data_url")

    return problems


# ---------------------------------------------------------------- 统计与写入

@dataclass
class ImportStats:
    new: int = 0
    updated: int = 0
    skipped: int = 0
    merged: int = 0
    review: int = 0
    misplaced: int = 0
    quarantined: int = 0        # 单题不合格，未入库，已进待复核
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "questions_new": self.new,
            "questions_updated": self.updated,
            "questions_skipped": self.skipped,
            "sources_merged": self.merged,
            "questions_to_review": self.review,
            "questions_misplaced": self.misplaced,
            "questions_quarantined": self.quarantined,
            "warnings": self.warnings,
        }


def apply_content(question: Question, incoming: dict) -> None:
    """写内容字段。人工判定字段不在 CONTENT_FIELDS 内，天然不会被覆盖。"""
    for f in CONTENT_FIELDS:
        if f not in incoming:
            continue
        value = incoming[f]
        if f == "content_format" and not value:
            continue
        if f in ("stem_html", "analysis") and value == "":
            value = None
        setattr(question, f, value)
    question.updated_at = datetime.now(timezone.utc)


def apply_detail(question: Question, incoming: dict) -> None:
    """只写附属字段，不动身份相关字段（stem / q_type / options）。"""
    for f in DETAIL_FIELDS:
        if f not in incoming:
            continue
        value = incoming[f]
        if f in ("stem_html", "analysis") and value == "":
            value = None
        setattr(question, f, value)
    question.updated_at = datetime.now(timezone.utc)


def apply_answer(source: QuestionSource, incoming: dict) -> bool:
    """写答案。新值为空而旧值非空时永不覆盖。返回是否发生变化。"""
    new_answer = (incoming.get("answer") or "").strip()
    old_answer = (source.answer or "").strip()
    if not new_answer and old_answer:
        return False
    changed = False
    if new_answer and (source.answer or "") != incoming.get("answer"):
        source.answer = incoming.get("answer") or ""
        changed = True
    if incoming.get("answer_image"):
        source.answer_image = incoming["answer_image"]
        changed = True
    if new_answer:
        new_status = incoming.get("answer_status") or "present"
        if source.answer_status != new_status:
            source.answer_status = new_status
            changed = True
    return changed


def raise_review(session: Session, kind: str, question: Question | None,
                 source: QuestionSource | None, incoming: dict,
                 current: dict | None = None, note: str | None = None,
                 batch_id: int | None = None,
                 book_id: int | None = None) -> ReviewQueue:
    item = ReviewQueue(
        question_id=question.id if question else None,
        source_id=source.id if source else None,
        kind=kind,
        incoming=_jsonable(incoming),
        current=_jsonable(current),
        note=note,
        batch_id=batch_id if batch_id is not None else (source.batch_id if source else None),
        book_id=book_id,
    )
    session.add(item)
    return item


def _jsonable(d) -> dict | None:
    if d is None:
        return None
    out = {}
    for k, v in d.items():
        if k.startswith("_"):
            continue
        try:
            json.dumps(v, ensure_ascii=False)
            out[k] = v
        except TypeError:
            out[k] = str(v)
    return out


def question_snapshot(q: Question) -> dict:
    return {
        "stem": q.stem,
        "stem_html": q.stem_html,
        "options": q.options,
        "answer": q.answer,
        "analysis": q.analysis,
        "q_type": q.q_type,
        "difficulty": q.difficulty,
        "knowledge_points": q.knowledge_points,
        "images": q.images,
        "content_format": q.content_format,
        "content_hash": q.content_hash,
    }
