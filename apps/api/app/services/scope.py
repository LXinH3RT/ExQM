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

import re

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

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

    ## 优先读关系表，回退旧 JSON 列

    v15 起知识点在 `unit_kp` / `kp_def` 里。但**关系表可能没有某个单元的行**：

    - 迁移只回填了迁移那一刻已存在的数据；
    - 之后再导入、或人工在界面上改单元纲，旧代码路径只写 JSON 列。

    所以这里以 JSON 列为**主**、关系表只作补充来源的名字集合。等双写那步
    完成、且确认所有写入都覆盖两张表之后，才谈得上「只读关系表」。

    注意别名（`kp_alias`）是**查询时**展开的，不能混进标尺表：标尺表是
    「纲里写了什么」，别名是「用户怎么写」。混进来会让「同一个知识点」在
    索引里出现多个键，`kps.issubset()` 就会判错。
    """
    index: dict[str, dict] = {}
    for textbook in textbooks:
        for unit in session_units(textbook):
            entry = {
                "unit_id": unit.id,
                "unit_seq": unit.seq,
                "unit_name": unit.name,
                "book_id": textbook.id,
                "book_title": textbook.title,
                "grade": textbook.grade,
                "semester": textbook.semester,
            }
            for kp in _unit_kp_names(unit):
                index.setdefault(kp, entry)
    return index


def _unit_kp_names(unit: Unit) -> list[str]:
    """这个单元包含的知识点名。**优先关系表**，为空才回退 JSON 列。

    ## 为什么现在可以优先关系表

    前三步做完之后：

    - v15 迁移回填了存量（真实库验证：185 个知识点、`unit_kp` 185 行）；
    - 导入、PATCH、单元纲编辑**四条写入路径都双写**（`sync_unit_kp`）；
    - 真实库实测 `unit_kp` 与 JSON 列**完全一致**，0 处差异。

    所以关系表已是权威来源。切换后 99 道已确认题的判定与库内 `computed`
    0 处差异。

    ## 为什么仍然保留 JSON 列兜底

    万一有绕过双写的写入路径（第三方脚本直接改库、回滚到旧版本后写的），
    关系表会是空的。此时用 JSON 列至少不会立刻判错。

    **只在关系表为空时回退**，不合并：合并会让「在关系表里删掉某知识点」
    永远不生效——删了还会从 JSON 列冒出来。

    ## 为什么关系表用显式查询而不是 `unit.kp_links`

    同一 session 里若先读过 `kp_links`，ORM 会缓存那个（可能是空的）
    集合，之后再改库也读不到更新。实测就是这样：同步完 `unit_kp` 后
    `build_kp_index` 仍看到空集合，于是索引为空、题目全被判超纲。

    显式查询每次都读库，代价是每个单元一条 SELECT——纲是每册几十个单元，
    可以忽略。
    """
    session = object_session(unit)
    if session is not None:
        from ..models import KPDef, UnitKP

        rows = session.execute(
            select(KPDef.name)
            .join(UnitKP, UnitKP.kp_id == KPDef.id)
            .where(UnitKP.unit_id == unit.id)
            .order_by(UnitKP.seq)).all()
        names = [str(r[0]) for r in rows if r[0]]
        if names:
            return names

    return [str(k) for k in (unit.knowledge_points or []) if k]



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


VALID_OVERRIDES = ("include", "extend", "exclude")

EXTENSION = "extension"


def effective_scope(computed: str | None, override: str | None,
                    legacy: str | None = None) -> tuple[str, bool]:
    """合成有效状态：返回 (展示用状态, 是否可进组卷池)。

    ## 为什么要有这个函数

    早先一个 `scope_status` 同时承载「自动结论」与「人工决定」，于是为了
    不让自动重判覆盖人工结论，代码里散着三处
    `if scope_status == "extension": continue` 的豁免。每加一处判据就要
    再写一次——这不会收敛。

    拆成两列之后，读的地方一律经过这个纯函数，「人工决定优先」这条规则
    只写一遍。

    ## 真值表

        computed  override   展示状态     进池
        ok        NULL       ok           是
        ok        extend     extension    是
        ok        exclude    excluded     否
        ok        include    ok           是
        suspect   NULL       suspect      否
        suspect   include    ok           是   ← 人工放行
        suspect   extend     extension    是
        suspect   exclude    excluded     否
        pending   NULL       pending      否
        pending   include    ok           是   ← 人工放行
        pending   extend     extension    是
        pending   exclude    excluded     否

    `pending` 表示「没有纲可判」。它**不可进池**，但必须在待审核页单列
    一块——否则就像实测里那 4 道 `数与式` 的题，沉默地被永久排除。

    ## 兼容旧数据

    `legacy` 是还没回填的 `scope_status`。迁移已回填，但有两类场景仍会有值：

    - 测试与脚本直接构造 `Question(scope_status="extension")`，不碰新列；
    - 回滚后重跑旧代码写回的值。

    **`legacy='extension'` 优先于 `computed`**：它表达的是「人工认定这是
    提优题」，而 `computed` 只是自动结论。若让 computed 覆盖它，人工判断
    就丢了——正是拆分要解决的问题。
    """
    comp = (computed or "").strip()
    over = (override or "").strip()
    leg = (legacy or "").strip()

    if not over and leg == EXTENSION:
        return EXTENSION, True

    if not comp and leg:
        if leg == EXTENSION:
            return EXTENSION, True
        comp = leg

    if comp == EXTENSION:
        comp, over = "ok", over or "extend"

    if not comp:
        comp = "pending"

    if over == "exclude":
        return "excluded", False
    if over == "extend":
        return EXTENSION, True
    if over == "include":
        return "ok", True
    if comp == "ok":
        return "ok", True
    return comp, False


def pool_admitted(question) -> bool:
    """这道题能不能进组卷池。组卷与统计统一走这里。"""
    _status, ok = effective_scope(
        getattr(question, "scope_computed", None),
        getattr(question, "scope_override", None),
        getattr(question, "scope_status", None))
    return ok


def classify(kps: list[str], kp_index: dict[str, dict],
             unit_hint: dict | None = None,
             grade: int | None = None,
             semester: str | None = None,
             aliases: dict[str, str] | None = None,
             ) -> tuple[str, int | None, str | None]:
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
    approximate: dict[str, str] = {}
    overlap: dict[int, int] = {}
    for kp in kps:
        hit = kp_index.get(kp)
        if not hit and aliases:
            canonical = resolve_alias(kp, aliases)
            if canonical != kp:
                hit = kp_index.get(canonical)
                if hit is not None:
                    approximate[kp] = canonical
        if not hit:
            hit, matched = match_approximate(kp, kp_index)
            if hit is not None:
                approximate[kp] = matched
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
        detail = _matched_detail(known, earlier, approximate)
        if detail:
            reason += "（已匹配：%s）" % detail
        return "suspect", unit_id, reason
    return "ok", unit_id, _approximate_reason(approximate)


def classify_detail(kps: list[str], kp_index: dict[str, dict],
                    unit_hint: dict | None = None,
                    grade: int | None = None,
                    semester: str | None = None,
                    aliases: dict[str, str] | None = None) -> dict:
    """`classify` 的完整版：额外给出未命中的知识点原文。

    `scope_unmatched` 存下来是为了让用户**直接看到差在哪**，而不是只有
    一句「知识点不在教材纲内」。审核页可以据此提示「要不要登记为别名」或
    「这个知识点在纲里写作什么」。

    ## 为什么这里重复了一遍命中判定

    早先的注释说「与 classify 共用同一份判定逻辑」，但实现是**再遍历一遍**
    同一个列表、调同样的 `match_approximate`。两处必须保持一致，而
    `classify` 里还多一步别名展开——漏同步就会出现「主判定用别名命中、
    unmatched 里却仍列着它」的自相矛盾。

    现在两处都把 `aliases` 传进去，且这里的命中顺序与 `classify` 完全一致。
    抽出共用函数会把 `classify` 的返回值打散成内部对象，二十余处调用点
    都要改，收益不抵风险。
    """
    status, unit_id, reason = classify(
        kps, kp_index, unit_hint=unit_hint, grade=grade, semester=semester,
        aliases=aliases)

    unmatched: list[str] = []
    for kp in kps:
        if kp_index.get(kp):
            continue
        if aliases:
            canonical = resolve_alias(kp, aliases)
            if canonical != kp and kp_index.get(canonical):
                continue
        hit, _matched = match_approximate(kp, kp_index)
        if not hit:
            unmatched.append(kp)

    return {
        "status": status,
        "unit_id": unit_id,
        "reason": reason,
        "unmatched": unmatched,
    }


def _matched_detail(known: list[str], earlier: list[str],
                    approximate: dict[str, str]) -> str:
    """拼「已匹配」那半句：本学段命中、前序学段命中、近似命中。"""
    exact = [k for k in known if k not in earlier]
    parts = []
    if exact:
        parts.append("本学段：%s" % "、".join(exact))
    if earlier:
        parts.append("前序学段已学：%s" % "、".join(earlier))
    if approximate:
        parts.append("近似命中：%s" % "、".join(
            "%s≈%s" % (mine, theirs)
            for mine, theirs in sorted(approximate.items())))
    return "；".join(parts)


def _approximate_reason(approximate: dict[str, str]) -> str | None:
    """全部命中但有近似命中时，把对照写进 reason 供审核页抽查。

    这种情况下结论已经是 ok，reason 不影响判定，只是让用户能看出
    「这条是通过近似匹配过的」。
    """
    if not approximate:
        return None
    return "近似命中：%s" % "、".join(
        "%s≈%s" % (mine, theirs)
        for mine, theirs in sorted(approximate.items()))


_FILLER_WORDS = (
    "标准", "一般", "基本", "常见", "简单", "初步", "初步认识",
    "的意义", "的应用", "及其应用", "相关", "有关",
)


def normalize_kp(name: str) -> str:
    r"""知识点名的比较形态：去空白、去括号补充、去标点、去修饰词。

    两侧名字由两个独立的拆解过程各自归纳，写法差异是必然的
    （实测同一概念出现过「椭圆的方程」与「椭圆的标准方程」）。比较前先清掉
    这些**不含概念差别的**成分：

    - 空白与全角空格；
    - 括号里的补充说明（`比大小（＞＜＝）` → `比大小`）——括号内容常是
      运算符号或范围提示，不是概念本身；
    - 全角/半角标点与连接号；
    - 修饰词（`标准` `一般` `基本` …，见 `_FILLER_WORDS`）。

    ## 为什么必须去修饰词

    「椭圆的方程」与「椭圆的标准方程」并不互为子串——中间插了「标准」，
    纯包含判定会漏掉。而去掉「标准」之后两者都是「椭圆的方程」，
    包含关系才成立。

    这正是不做「相似度打分」的原因：复合词的插入让编辑距离也不可靠
    （「椭圆的方程」与「椭圆的标准方程」编辑距离不小，但说的是一个东西）。

    **保守边界**：只去这张固定表里的词。表里都是「有没有都不改变所指」
    的泛用修饰，不是实词。「相似」「全等」「直角」这类**会改变概念**的
    词绝不能进表。
    """
    if not name:
        return ""
    text = str(name)
    text = re.sub(r"[（(][^）)]*[）)]", "", text)
    text = re.sub(r"[\s\u3000]+", "", text)
    text = re.sub(r"[，,。.、；;：:！!？?·\-—_/]", "", text)
    for filler in _FILLER_WORDS:
        text = text.replace(filler, "")
    return text


def match_approximate(kp: str, kp_index: dict[str, dict]) -> tuple[dict | None, str | None]:
    r"""按**包含关系**在纲里找一条近似命中，返回 (条目, 命中的纲名)。

    ## 为什么是包含而不是相似度

    实测的误判都是同一个概念的不同详略：

        「椭圆的方程」     ⊂ 「椭圆的标准方程」
        「三角形面积」     ⊂ 「三角形的面积」

    一侧是另一侧的子串，包含关系判得准、无需维护词表、也不会把
    「相似三角形」与「全等三角形」这种**不同**概念误合并（两者互不包含）。

    ## 判据的边界

    - 取**最长**的那条包含命中：纲里同时有「椭圆」和「椭圆的标准方程」时，
      归到更具体的那个，单元归属才不至于落到上一层；
    - 太短的公共部分不算命中（见 `MIN_APPROX_LEN`）：单字或两字的包含
      几乎必然是巧合（「数」会命中一切含「数」的知识点）；
    - 完全相等不走这里（调用方先做精确查找）。

    返回 `None` 表示没有可接受的近似命中，该知识点仍判未知。
    """
    target = normalize_kp(kp)
    if len(target) < MIN_APPROX_LEN:
        return None, None

    best_name: str | None = None
    best_entry: dict | None = None
    for name, entry in kp_index.items():
        candidate = normalize_kp(name)
        if len(candidate) < MIN_APPROX_LEN:
            continue
        if target == candidate:
            return entry, name
        shorter = min(len(target), len(candidate))
        if shorter < MIN_APPROX_LEN:
            continue
        if target in candidate or candidate in target:
            if best_name is None or len(candidate) > len(normalize_kp(best_name)):
                best_name, best_entry = name, entry
    return best_entry, best_name


MIN_APPROX_LEN = 4


def build_alias_index(session: Session) -> dict[str, str]:
    """`{别名: 正名}`。人工登记与自动登记都在里面。

    对纲时先查这张表：命中就直接用正名，不再走 `match_approximate` 的
    字符串比较。这是 `kp_alias` 表的**唯一**用途，也是最关键的一步——
    没有它，新表只是一份冗余副本。

    ## 为什么要区分来源

    `manual` 是人工确认过的映射，**永不被自动流程改动**；`approx` 是
    自动登记的，算法改进时可以重算。

    这个区分是必要的：自动登记的别名可能比人工的更"新"，但人工的那条
    往往纠正过自动算法的错误。

    ## 为什么不用缓存

    别名是低频人工维护的（几十条量级），一次 JOIN 比维护缓存失效便宜得多，
    而缓存失效错了会产出静默错误的判据。
    """
    from ..models import KPAlias, KPDef

    rows = session.execute(
        select(KPAlias.alias, KPDef.name)
        .join(KPDef, KPDef.id == KPAlias.kp_id)).all()

    out: dict[str, str] = {}
    for alias, name in rows:
        if alias and name and alias != name:
            out[str(alias)] = str(name)
    return out


def resolve_alias(kp: str, aliases: dict[str, str]) -> str:
    """把知识点写法换成正名；没有登记就原样返回。

    正名本身也登记为别名（迁移时）是可以的，但这里 `alias != name` 已过滤，
    不会自指。
    """
    key = str(kp or "").strip()
    if not key:
        return key
    return aliases.get(key, key)



    r"""按**包含关系**在纲里找一条近似命中，返回 (条目, 命中的纲名)。

    ## 为什么是包含而不是相似度

    实测的误判都是同一个概念的不同详略：

        「椭圆的方程」     ⊂ 「椭圆的标准方程」
        「三角形面积」     ⊂ 「三角形的面积」

    一侧是另一侧的子串，包含关系判得准、无需维护词表、也不会把
    「相似三角形」与「全等三角形」这种**不同**概念误合并（两者互不包含）。

    ## 判据的边界

    - 取**最长**的那条包含命中：纲里同时有「椭圆」和「椭圆的标准方程」时，
      归到更具体的那个，单元归属才不至于落到上一层；
    - 太短的公共部分不算命中（见 `MIN_APPROX_LEN`）：单字或两字的包含
      几乎必然是巧合（「数」会命中一切含「数」的知识点）；
    - 完全相等不走这里（调用方先做精确查找）。

    返回 `None` 表示没有可接受的近似命中，该知识点仍判未知。
    """
    target = normalize_kp(kp)
    if len(target) < MIN_APPROX_LEN:
        return None, None

    best_name: str | None = None
    best_entry: dict | None = None
    for name, entry in kp_index.items():
        candidate = normalize_kp(name)
        if len(candidate) < MIN_APPROX_LEN:
            continue
        if target == candidate:
            return entry, name
        shorter = min(len(target), len(candidate))
        if shorter < MIN_APPROX_LEN:
            continue
        if target in candidate or candidate in target:
            if best_name is None or len(candidate) > len(normalize_kp(best_name)):
                best_name, best_entry = name, entry
    return best_entry, best_name


MIN_APPROX_LEN = 4


def sync_question_kp(session: Session, question) -> int:
    """把 `question.knowledge_points` 同步进 `question_kp`。

    ## 为什么是「同步」而不是「只增不减」

    关系表里有 `source` 列区分 `import` 与 `manual`。人工标注过的那条
    **不该被一次重导入抹掉**，但导入带来的那些应当如实反映当前 JSON 列。

    这里的规则：

    - JSON 列里的每个名字 → 保障 `kp_def` 有行、`question_kp` 有链接；
    - `question_kp` 里 `source='import'` 且已不在 JSON 列里的 → 删除；
    - `source='manual'` 的一律保留，即使 JSON 列里没有它。

    最后一条很重要：人工补的考点往往是「这题其实也考这个」，而 JSON 列
    来自拆解端、会被重导入覆盖。保留人工那条才不会让人白干。

    返回实际新增的链接数，供导入统计使用。
    """
    from ..models import KPDef, QuestionKP

    names = [str(k).strip() for k in (question.knowledge_points or [])
             if str(k).strip()]
    existing = {row.kp_id: row for row in session.query(QuestionKP).filter(
        QuestionKP.question_id == question.id).all()}

    wanted_ids: set[int] = set()
    added = 0
    for name in names:
        kp = session.query(KPDef).filter(KPDef.name == name).first()
        if kp is None:
            kp = KPDef(name=name, subject=question.subject, grade=question.grade)
            session.add(kp)
            session.flush()
        wanted_ids.add(kp.id)
        if kp.id not in existing:
            session.add(QuestionKP(question_id=question.id, kp_id=kp.id,
                                   source="import"))
            added += 1

    for kp_id, row in existing.items():
        if row.source == "import" and kp_id not in wanted_ids:
            session.delete(row)

    return added


def sync_unit_kp(session: Session, unit) -> int:
    """把 `unit.knowledge_points` 同步进 `unit_kp`。规则同 `sync_question_kp`。

    纲的 `source` 恒为 `import`（纲只有导入与人工编辑两种来源，后者也走
    同一条 JSON 写入路径），所以这里全量对齐即可。
    """
    from ..models import KPDef, UnitKP

    names = [str(k).strip() for k in (unit.knowledge_points or [])
             if str(k).strip()]
    existing = {row.kp_id: row for row in session.query(UnitKP).filter(
        UnitKP.unit_id == unit.id).all()}

    wanted: dict[int, int] = {}
    added = 0
    for pos, name in enumerate(names):
        kp = session.query(KPDef).filter(KPDef.name == name).first()
        if kp is None:
            kp = KPDef(name=name)
            session.add(kp)
            session.flush()
        wanted[kp.id] = pos
        row = existing.get(kp.id)
        if row is None:
            session.add(UnitKP(unit_id=unit.id, kp_id=kp.id, seq=pos))
            added += 1
        elif row.seq != pos:
            row.seq = pos

    for kp_id, row in existing.items():
        if kp_id not in wanted:
            session.delete(row)

    return added



    """把知识点写法换成正名；没有登记就原样返回。

    正名本身也登记为别名（迁移时）是可以的，但这里 `alias != name` 已过滤，
    不会自指。
    """
    key = str(kp or "").strip()
    if not key:
        return key
    return aliases.get(key, key)



    r"""按**包含关系**在纲里找一条近似命中，返回 (条目, 命中的纲名)。

    ## 为什么是包含而不是相似度

    实测的误判都是同一个概念的不同详略：

        「椭圆的方程」     ⊂ 「椭圆的标准方程」
        「三角形面积」     ⊂ 「三角形的面积」

    一侧是另一侧的子串，包含关系判得准、无需维护词表、也不会把
    「相似三角形」与「全等三角形」这种**不同**概念误合并（两者互不包含）。

    ## 判据的边界

    - 取**最长**的那条包含命中：纲里同时有「椭圆」和「椭圆的标准方程」时，
      归到更具体的那个，单元归属才不至于落到上一层；
    - 太短的公共部分不算命中（见 `MIN_APPROX_LEN`）：单字或两字的包含
      几乎必然是巧合（「数」会命中一切含「数」的知识点）；
    - 完全相等不走这里（调用方先做精确查找）。

    返回 `None` 表示没有可接受的近似命中，该知识点仍判未知。
    """
    target = normalize_kp(kp)
    if len(target) < MIN_APPROX_LEN:
        return None, None

    best_name: str | None = None
    best_entry: dict | None = None
    for name, entry in kp_index.items():
        candidate = normalize_kp(name)
        if len(candidate) < MIN_APPROX_LEN:
            continue
        if target == candidate:
            return entry, name
        shorter = min(len(target), len(candidate))
        if shorter < MIN_APPROX_LEN:
            continue
        if target in candidate or candidate in target:
            if best_name is None or len(candidate) > len(normalize_kp(best_name)):
                best_name, best_entry = name, entry
    return best_entry, best_name


MIN_APPROX_LEN = 4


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
