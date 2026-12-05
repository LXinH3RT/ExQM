"""对纲校验：以『单元→知识点』映射为标尺，判定每道题的范围属性。

## 什么算「在纲内」

判据是**「这些知识点学生到这个学段时已经学过了吗」**，而不是
「这些知识点恰好出现在本册书里吗」。后者会把大量正常题判成超纲：

- 九年级上册的综合题用到八年级的「等腰三角形的性质」「角平分线的判定」；
- 期末复习卷回头考七年级的「定义、命题、定理」；
- 函数的题同时用到八年级下册的「一次函数」和本册的「反比例函数」。

这些题在真实题库里是主体，不是例外。它们被判 suspect 之后用户要在待审核页
逐条放行，而真正的超纲题（知识点在本学段及之前都没教过）反而被淹没在里面。

所以标尺由两部分组成：

1. **本学段**：同 (科目, 年级, 学期) 下所有课本的知识点（可能不止一本，
   见下节）；
2. **前序学段**：严格早于本学段的所有年级/学期，一路回溯到一年级上册。

「前序」只往后看，不往前看。七年级上册的题引用了八年级的「一元二次方程」
仍然判超纲——那才是用户真正需要处理的「超纲」。

## 一个学段可能有多本教材

早期实现还假设「一个学段只有一本课本」：`find_textbook()` 挑出一本，
`build_kp_index()` 只读那一本。同一个学期同时有人教版和北师大版时，
**只有第一本被当作标尺**，第二本的知识点全被判超纲。

现在按学段汇总：同 (科目, 年级, 学期) 下所有 `role=textbook` 的单元知识点
合并成一个标尺。优先级由 `textbooks_for()` 决定——`source_textbook_title`
指定的那本、或同出版社的那本排在最前，冲突时它的单元说了算。

## 合并的边界

跨学期合并仅限于「更早的学期」。一年级下册的「认识钟表」与二年级上册的
「认识时间」是两个不同的教学内容，但二年级学生确实学过前者，所以后者
的题引用前者是合理的；反过来则不是。

## 归属单元怎么定

`unit_id` 一律指向**本学段**的单元。前序学段的知识点只用于判定「没超纲」，
不参与归属——把一道九年级的题挂到八年级的单元上，会让组卷时按单元筛选
的逻辑彻底错乱（在八年级单元里选到了九年级的题）。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Book, Unit

AUTO_MATCH_PUBLISHERS = ("人教版", "统编版", "部编版", "北师大版", "苏教版")

SEMESTER_ORDER = ("上册", "下册")

_SEMESTER_ALIASES = {
    "上册": 0, "上学期": 0, "第一学期": 0, "秋": 0,
    "下册": 1, "下学期": 1, "第二学期": 1, "春": 1,
    "全一册": 0, "全册": 0, "上册全": 0,
}


def semester_index(semester: str | None) -> int | None:
    """把学期名映射成 0/1。认不出返回 None。

    用别名表而不是字符串比较：拆解产物的学期字段写法不统一
    （「上册」/「上学期」/「第一学期」都出现过），按字面比会把
    同一学期认成不同学期，于是前序判定整段失效。
    """
    if not semester:
        return None
    return _SEMESTER_ALIASES.get(semester.strip())


def stage_key(grade: int, semester: str | None) -> int | None:
    """把 (年级, 学期) 压成一个可比较的整数：越小越早。

    学期认不出时返回 None，调用方据此**退回「只认同学段」**的保守判定，
    而不是猜一个顺序——猜错会让不存在的「前序」放行真正的超纲题。
    """
    sem = semester_index(semester)
    if sem is None or grade is None:
        return None
    return int(grade) * 2 + sem


def is_earlier_stage(grade: int, semester: str | None,
                     other_grade: int, other_semester: str | None) -> bool:
    """`other` 是否严格早于 `(grade, semester)`。任一学期认不出则返回 False。"""
    mine = stage_key(grade, semester)
    theirs = stage_key(other_grade, other_semester)
    if mine is None or theirs is None:
        return False
    return theirs < mine


def textbooks_for(session: Session, subject: str, grade: int, semester: str,
                  title: str | None = None,
                  publisher: str | None = None) -> list[Book]:
    """同一学段的全部课本，**首选的排在第一位**。

    顺序决定知识点归属冲突时谁说了算（`build_kp_index` 用 setdefault）：
    标题精确匹配的书最优先，其次是同出版社的，其余按 id 升序。
    """
    books = list(session.scalars(select(Book).where(
        Book.role == "textbook",
        Book.subject == subject,
        Book.grade == grade,
        Book.semester == semester,
    ).order_by(Book.id)).all())
    if not books:
        return []

    def rank(b: Book) -> tuple[int, int]:
        if title and b.title == title:
            return (0, b.id)
        if publisher and b.publisher == publisher:
            return (1, b.id)
        return (2, b.id)

    books.sort(key=rank)
    return books


def earlier_textbooks(session: Session, subject: str, grade: int,
                      semester: str) -> list[Book]:
    """本学段之前的所有课本（同一科目）。

    按「越早越靠前」排序，使 `build_kp_index_many` 在知识点重名时
    优先归到**先学的**那一次——同名知识点在教材里常常跨越多个学期复现
    （如「数轴」在七年级上、八年级下都出现），归到最早的那个更符合
    「这个知识点是什么时候引入的」。
    """
    rows = list(session.scalars(select(Book).where(
        Book.role == "textbook",
        Book.subject == subject,
    )).all())

    out = []
    for b in rows:
        if is_earlier_stage(grade, semester, b.grade, b.semester):
            out.append(b)

    def order(b: Book) -> tuple[int, int]:
        key = stage_key(b.grade, b.semester)
        return (key if key is not None else 10 ** 6, b.id)

    out.sort(key=order)
    return out


def find_textbook(session: Session, subject: str, grade: int, semester: str,
                  title: str | None = None, publisher: str | None = None) -> Book | None:
    """找出**首选**的那本教材。

    保留这个函数是因为两处调用点要的是「用哪本书做默认值」（导出 bundle
    时写 `source_textbook_title`），不是「有哪些书」。对纲校验本身应该用
    `build_scope_index()`。

    优先按标题精确匹配，其次按 年级+科目+学期（publisher 仅作排序偏好）。
    """
    if title:
        book = session.scalar(select(Book).where(Book.role == "textbook", Book.title == title))
        if book:
            return book
    books = textbooks_for(session, subject, grade, semester, publisher=publisher)
    return books[0] if books else None


def build_kp_index(textbook: Book) -> dict[str, dict]:
    """单本课本的 `{知识点名: {unit_id, unit_seq, unit_name}}`。

    保留给「就是要这本书」的场合（单元管理页、知识点筛选）。对纲校验用
    `build_scope_index()`，否则前序学段与同学段的其他教材都会被判超纲。
    """
    return build_kp_index_many([textbook])


def build_kp_index_many(textbooks: list[Book]) -> dict[str, dict]:
    """把多本课本的纲合并成一张标尺表。

    冲突处理：同名知识点以**先出现的那本**为准（`setdefault`）。顺序由
    调用方决定（`textbooks_for()` 把首选的排在前，`earlier_textbooks()`
    把最早学的排在前）。

    每个条目带 `book_id` / `book_title`：审核页要能说清「这条知识点
    来自哪本书」，否则用户看到「疑似超纲」却不知道该去核对哪册。
    """
    index: dict[str, dict] = {}
    for textbook in textbooks:
        for unit in session_units(textbook):
            for kp in unit.knowledge_points or []:
                index.setdefault(kp, {
                    "unit_id": unit.id,
                    "unit_seq": unit.seq,
                    "unit_name": unit.name,
                    "book_id": textbook.id,
                    "book_title": textbook.title,
                    "grade": textbook.grade,
                    "semester": textbook.semester,
                })
    return index


def build_scope_index(session: Session, subject: str, grade: int,
                      semester: str, title: str | None = None,
                      publisher: str | None = None) -> dict[str, dict]:
    """**对纲校验真正该用的标尺**：本学段 + 前序学段。

    本学段的书排在前面，所以归属单元（`unit_id`）总是落在本学段——
    这是刻意的，见模块说明「归属单元怎么定」。

    前序学段的知识点也进表，但调用方 `classify()` 会区分两者：
    落在前序学段的命中只证明「没超纲」，不参与单元归属。
    """
    current = textbooks_for(session, subject, grade, semester,
                            title=title, publisher=publisher)
    before = earlier_textbooks(session, subject, grade, semester)
    return build_kp_index_many(current + before)


def session_units(textbook: Book) -> list[Unit]:
    return sorted(textbook.units, key=lambda u: u.seq)


def classify(kps: list[str], kp_index: dict[str, dict],
             unit_hint: dict | None = None,
             grade: int | None = None,
             semester: str | None = None) -> tuple[str, int | None, str | None]:
    """返回 (scope_status, unit_id, reason)。

    规则：
    - 全部知识点都在纲内 → ok
    - 有知识点不在纲内 → suspect（超纲或版本不符），附原因
    - 纲缺失 → pending
    - unit_hint 可指定归属单元（教辅按自身单元目录对齐课本时使用）
    - 『提优拓展』不由自动判定产生：拆解方若明确知道是提优题，在 bundle 里显式给 scope_status=extension

    给了 `grade`/`semester` 时启用「前序学段」判定：命中前序学段的知识点
    算「没超纲」，但**不**据它定 `unit_id`——那会把本学段的题挂到前序
    单元上，破坏组卷时按单元筛选。没给时退回「只认同学段」的保守口径，
    与改动前一致。
    """
    if not kp_index:
        return "pending", None, "未找到对应教材纲（课本），无法对纲校验"

    current_units = _current_unit_ids(kp_index, grade, semester)

    unit_seq_hint = None
    unit_name_hint = None
    if unit_hint:
        unit_seq_hint = unit_hint.get("seq")
        unit_name_hint = unit_hint.get("name")

    unit_id: int | None = None
    if unit_seq_hint or unit_name_hint:
        for entry in kp_index.values():
            if entry["unit_id"] not in current_units:
                continue
            if (unit_seq_hint and entry["unit_seq"] == unit_seq_hint) or \
               (unit_name_hint and entry["unit_name"] == unit_name_hint):
                unit_id = entry["unit_id"]
                break

    known: list[str] = []
    earlier: list[str] = []
    unknown: list[str] = []
    overlap: dict[int, int] = {}
    for kp in kps:
        hit = kp_index.get(kp)
        if not hit:
            unknown.append(kp)
            continue
        known.append(kp)
        if hit["unit_id"] in current_units:
            overlap[hit["unit_id"]] = overlap.get(hit["unit_id"], 0) + 1
        else:
            earlier.append(kp)

    if unit_id is None and overlap:
        unit_id = max(overlap, key=overlap.get)

    if unknown:
        reason = "知识点不在教材纲内：%s" % "、".join(unknown)
        if known:
            detail = "本学段：%s" % "、".join(k for k in known if k not in earlier) \
                if len(known) > len(earlier) else ""
            if earlier:
                detail = ("；".join(x for x in (
                    detail, "前序学段已学：%s" % "、".join(earlier)) if x))
            if detail:
                reason += "（已匹配：%s）" % detail
        return "suspect", unit_id, reason
    return "ok", unit_id, None


def _current_unit_ids(kp_index: dict[str, dict], grade: int | None,
                      semester: str | None) -> set[int]:
    """哪些 unit_id 属于「本学段」。

    没给年级/学期时**全部算本学段**——这是改动前的口径，保证老调用方
    行为不变。给了就只留同学段（含同学段的其他教材）的单元。
    """
    if grade is None or semester is None:
        return {e["unit_id"] for e in kp_index.values()}
    return {e["unit_id"] for e in kp_index.values()
            if e.get("grade") == grade and e.get("semester") == semester}


def describe_scope(session: Session, subject: str, grade: int,
                   semester: str) -> dict:
    """给界面用：这个学段的对纲标尺由哪些书构成。

    用户看不到这段说明时，「合并对纲」会显得像判定变松了。显式列出来，
    才知道疑似超纲到底是在跟哪些书比。

    `current` 是本学段的（可能不止一本），`earlier` 是前序学段的。
    """
    current = textbooks_for(session, subject, grade, semester)
    before = earlier_textbooks(session, subject, grade, semester)
    return {
        "subjects": len(current),
        "books": [{"id": b.id, "title": b.title, "publisher": b.publisher}
                  for b in current],
        "knowledge_points": len(build_kp_index_many(current)) if current else 0,
        "earlier_books": [{"id": b.id, "title": b.title,
                           "grade": b.grade, "semester": b.semester}
                          for b in before],
        "earlier_knowledge_points": len(build_kp_index_many(before)) if before else 0,
        "scope_knowledge_points": len(build_scope_index(
            session, subject, grade, semester)),
    }
