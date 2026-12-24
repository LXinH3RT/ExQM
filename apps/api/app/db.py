"""数据库连接、初始化与轻量迁移框架。

迁移策略：无 Alembic。一张 schema_meta 表记录版本号，一组按序执行的 SQL 步骤。
每步幂等（IF NOT EXISTS / 先查 PRAGMA 再 ALTER），因此重复启动无副作用。

为什么需要它：库一旦开始积累真实题目，就必须能安全升级表结构。
现在埋十几行，比事后补建便宜一个数量级。
"""
from __future__ import annotations

import logging

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import DATA_DIR, DB_PATH, ensure_dirs

log = logging.getLogger(__name__)

ensure_dirs()
engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    """SQLite 连接设置。

    WAL 提升并发读，busy_timeout 避免写冲突直接报错，外键约束让
    ondelete 真正生效。

    ## `temp_store=MEMORY`：不是优化，是必需的

    SQLite 在 **savepoint 内做外键检查**时可能创建语句级日志临时文件。
    若系统临时目录不可写（本机实测 `%TEMP%` 就是 `PermissionError`），
    创建失败后 SQLite 报的是：

        OperationalError: unable to open database file

    **这个报错指向数据库文件，实际是临时目录**——排查时会在库路径上
    绕很久。触发条件也隐蔽：只有「在 savepoint 里新建父表行 + 子表行」
    这种组合才会走到那条路径，所以 `sync_question_kp` 一接进导入就
    炸出 91 个无关失败。

    放内存后不再依赖外部目录，行为只随事务语义走。
    """
    cur = dbapi_conn.cursor()
    try:
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA temp_store=MEMORY")
    finally:
        cur.close()


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _columns(conn, table: str) -> set[str]:
    rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").all()
    return {r[1] for r in rows}


def _add_column(conn, table: str, name: str, ddl: str) -> bool:
    """缺列才加。返回是否真的加过。"""
    if table not in _tables(conn):
        return False
    if name in _columns(conn, table):
        return False
    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    log.info("migrate: %s.%s added", table, name)
    return True


def _tables(conn) -> set[str]:
    rows = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='table'").all()
    return {r[0] for r in rows}


def _indexes(conn) -> set[str]:
    rows = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='index'").all()
    return {r[0] for r in rows}


def _mig_0001_baseline(conn) -> None:
    """基线版本。旧库（tiku 原版五表）在此处补齐缺失列，供后续迁移接手。"""
    for name, ddl in (
        ("answer_status", "TEXT NOT NULL DEFAULT 'missing'"),
        ("answer_image", "TEXT"),
        ("stem_html", "TEXT"),
        ("content", "JSON"),
        ("content_format", "TEXT NOT NULL DEFAULT 'text'"),
        ("source_project", "TEXT"),
        ("source_question_id", "TEXT"),
        ("question_no", "TEXT"),
        ("updated_at", "DATETIME"),
    ):
        _add_column(conn, "questions", name, ddl)
    _add_column(conn, "books", "source_file", "TEXT NOT NULL DEFAULT ''")
    _add_column(conn, "books", "doc_date", "TEXT")


def _mig_0002_source_partial_unique(conn) -> None:
    """题号在同一文档内唯一。部分索引：question_no IS NULL 的行不参与。

    这是题号唯一性的唯一保证来源，不在模型声明式里重复声明——
    create_all() 对已存在的表不会补加约束，两套并存只会造成命名混乱。
    """
    if "question_sources" not in _tables(conn):
        return
    if "uq_source_slot" in _indexes(conn):
        return
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX uq_source_slot "
        "ON question_sources (batch_id, question_no) "
        "WHERE question_no IS NOT NULL AND unbound = 0")
    log.info("migrate: uq_source_slot created")


def _mig_0003_legacy_answer_backfill(conn) -> None:
    """旧库回填：空答案题的 answer_status 置 missing，避免无答案题静默进组卷池。"""
    if "questions" not in _tables(conn):
        return
    cols = _columns(conn, "questions")
    if "answer_status" not in cols:
        return
    conn.exec_driver_sql(
        "UPDATE questions SET answer_status='missing' "
        "WHERE (answer IS NULL OR trim(answer)='') AND answer_status='present'")


def _mig_0004_review_queue_scope(conn) -> None:
    """待复核队列补 batch_id / book_id：支持「补全单题」与「换整份源文件」。

    没有这两列时，队列里的条目只能靠 question_id 反查批次，而「整题不入库」
    的情形恰恰还没有 question_id——那时无从判断它属于哪份文档。
    """
    for name, ddl in (
        ("batch_id", "INTEGER REFERENCES import_batches(id) ON DELETE SET NULL"),
        ("book_id", "INTEGER REFERENCES books(id) ON DELETE SET NULL"),
    ):
        _add_column(conn, "review_queue", name, ddl)


def _mig_0005_normalize_roles(conn) -> None:
    """把 books.role 与 import_batches.doc_kind 的旧五档收敛为三档 + answer。

    textbook→textbook, paper_set/self_made→paper, workbook/lecture→misc。
    幂等：已经是新值的行不会被改动。
    """
    for table, col, mapping in (
        ("books", "role", (
            ("paper_set", "paper"), ("self_made", "paper"),
            ("workbook", "misc"), ("lecture", "misc"),
        )),
        ("import_batches", "doc_kind", (
            ("workbook", "misc"), ("lecture", "misc"),
            ("answer", "answer"),
        )),
    ):
        if table not in _tables(conn) or col not in _columns(conn, table):
            continue
        for old, new in mapping:
            if old == new:
                continue
            conn.exec_driver_sql(
                f"UPDATE {table} SET {col}=? WHERE {col}=?", (new, old))


def _record_raw_q_type(conn, old_type: str) -> None:
    """把某个旧题型名的原始写法记进 content.raw_q_type，再让调用方改 q_type。

    只写「非空且 content 里还没有 raw_q_type」的行：幂等，重跑不会覆盖
    已有记录；若 content 为 NULL 才新建一个对象，否则就地补键。

    content 列在 SQLite 里可能存 JSON `null` 字面量（早期导入写的），
    那与 SQL NULL 不是一回事，json_extract 会拿到 NULL 值，此时按「没有」处理。
    """
    import json

    rows = conn.exec_driver_sql(
        "SELECT id, content FROM questions WHERE q_type=? AND ("
        " content IS NULL OR json_extract(content, '$.raw_q_type') IS NULL)",
        (old_type,)).all()
    for qid, content in rows:
        base = {}
        if content:
            try:
                loaded = json.loads(content)
                if isinstance(loaded, dict):
                    base = loaded
            except (TypeError, ValueError):
                base = {}
        base["raw_q_type"] = old_type
        conn.exec_driver_sql(
            "UPDATE questions SET content=? WHERE id=?",
            (json.dumps(base, ensure_ascii=False), qid))


def _mig_0006_four_qtypes(conn) -> None:
    """题型从 25 类收敛为四类，并重算受影响题目的 content_hash。

    两件事必须一起做，而且要按这个顺序：

    1. `questions.q_type` 的旧值（口算/计算/填空/选择/计算题/作文题 …）折叠为
       单选题/多选题/填空题/解答题。
    2. 重算 `content_hash`。哈希的输入包含 q_type，若不重算，
       库里存的是「按旧题型算的哈希」，此后任何一次重导都会算出不同的哈希，
       于是同一道题被判成新题再入库一遍。

    重算必须用与 Python 侧完全一致的序列化方式（紧凑分隔符、ensure_ascii=False、
    sort_keys=True），否则算出来的哈希与运行时不符，问题只会推迟到下次导入才暴露。
    """
    if "questions" not in _tables(conn):
        return

    alias = {
        "选择": "单选题", "选择题": "单选题", "单选": "单选题", "单项选择题": "单选题",
        "多选": "多选题", "多项选择题": "多选题", "不定项选择题": "多选题",
        "填空": "填空题", "判断": "填空题", "判断题": "填空题",
        "默写": "填空题", "听写": "填空题", "字词": "填空题", "拼音": "填空题",
        "笔画": "填空题", "古诗": "填空题", "字谜": "填空题", "连线": "填空题",
        "口算": "填空题",
        "解答": "解答题", "计算": "解答题", "计算题": "解答题",
        "应用": "解答题", "应用题": "解答题", "看图列式": "解答题",
        "操作": "解答题", "实验题": "解答题", "阅读理解": "解答题",
        "作文题": "解答题", "作图题": "解答题", "证明题": "解答题",
        "其他": "解答题", "其它": "解答题",
    }
    for old, new in alias.items():
        _record_raw_q_type(conn, old)
    for old, new in alias.items():
        conn.exec_driver_sql(
            "UPDATE questions SET q_type=? WHERE q_type=?", (new, old))

    conn.exec_driver_sql(
        "UPDATE questions SET q_type='解答题' "
        "WHERE q_type NOT IN ('单选题','多选题','填空题','解答题')")

    import hashlib
    import json

    rows = conn.exec_driver_sql(
        "SELECT id, subject, grade, stem, q_type, options FROM questions").all()
    for qid, subject, grade, stem, q_type, options in rows:
        try:
            opts = json.loads(options) if options else None
        except (TypeError, ValueError):
            opts = None
        raw = json.dumps([subject, grade, stem or "", q_type or "", opts],
                         ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
        conn.exec_driver_sql(
            "UPDATE questions SET content_hash=? WHERE id=?", (digest, qid))
    log.info("migrate: %d 条题目的题型与 content_hash 已按四类重算", len(rows))


def _mig_0007_calc_to_blank(conn) -> None:
    """「计算题」从解答题改判为填空题，并重算受影响题目的 content_hash。

    来由：v6 把 25 类题型收敛为四类时，`计算题` 折成了**解答题**（按「要写过程」
    的直觉）。2026-11-29 用户改定口径：归**填空题**。这是产品取舍而非归类
    纠错，所以单独开一条迁移，而不是回头去改 v6——v6 是历史快照，它记录的是
    当时确实执行过的变换，改它就等于伪造历史。

    只动「原本印的就叫计算题」的那些行，判据是 `content.raw_q_type='计算题'`。
    v6 已把原始写法留档，这正是它存在的意义：没有这份记录，此刻就无法
    区分「本来就是解答题」与「由计算题折过来的解答题」，只能二选一地猜。

    哈希必须重算，因为它的输入含 q_type。不重算的话，库里存的是按解答题算的
    哈希，下次任何一次重导都会算出不同的值，同一道题被判成新题再入库一遍。
    """
    if "questions" not in _tables(conn):
        return

    import hashlib
    import json

    targets = conn.exec_driver_sql(
        "SELECT id FROM questions WHERE json_extract(content, '$.raw_q_type')=?",
        ("计算题",)).all()
    if not targets:
        log.info("migrate: 没有 raw_q_type=计算题 的题目，跳过改判")
        return

    conn.exec_driver_sql(
        "UPDATE questions SET q_type='填空题' "
        "WHERE q_type<>'填空题' AND json_extract(content, '$.raw_q_type')=?",
        ("计算题",))

    rows = conn.exec_driver_sql(
        "SELECT id, subject, grade, stem, q_type, options FROM questions").all()
    for qid, subject, grade, stem, q_type, options in rows:
        try:
            opts = json.loads(options) if options else None
        except (TypeError, ValueError):
            opts = None
        raw = json.dumps([subject, grade, stem or "", q_type or "", opts],
                         ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
        conn.exec_driver_sql(
            "UPDATE questions SET content_hash=? WHERE id=?", (digest, qid))
    log.info("migrate: %d 条计算题改判为填空题，全库 %d 条哈希已重算",
             len(targets), len(rows))


def _mig_0008_book_exam_year(conn) -> None:
    """给 books 补 `exam_year`（考学年份，如「2026-2027」）并从标题回填。

    为什么需要它：资料库要按年份筛，但原来的 `edition_year` 是**教材版别**
    （人教版 2025 版），而用户说的「年份」是**考学年份**（2026-2027 学年
    期中卷）——两者是不同的东西，混用会让「2026」同时命中教材和试卷。

    回填只从标题解析，不猜：解析不出就留空，界面上按「未标注」筛。
    宁可不标，也不要写一个看起来煞有介事的错年份。
    """
    import re

    _add_column(conn, "books", "exam_year", "VARCHAR(16)")
    year_range = re.compile(r"(20\d{2})\s*[-—－~至]\s*(20\d{2})")
    single = re.compile(r"(20\d{2})\s*学?年?")
    rows = conn.exec_driver_sql(
        "SELECT id, title FROM books WHERE exam_year IS NULL OR exam_year=''").all()
    n = 0
    for bid, title in rows:
        if not title:
            continue
        m = year_range.search(title)
        if m:
            value = f"{m.group(1)}-{m.group(2)}"
        else:
            m = single.search(title)
            if not m:
                continue
            value = m.group(1)
        conn.exec_driver_sql(
            "UPDATE books SET exam_year=? WHERE id=?", (value, bid))
        n += 1
    log.info("migrate: books.exam_year 已补列，回填 %d 本", n)


def _mig_0009_answer_images(conn) -> None:
    """答案图从单张改为可多张：新增 `answer_images` JSON 列。

    ## 为什么新增列而不是改原列

    原来的 `answer_image` 存**一个**字符串（data URL 或资料库相对路径），
    只能挂一张图。实际使用里一道题的答案常常要两三类图：解法、几何图、
    答题卡截图，塞不进一列。

    新增数组列而不是把原列改成数组：旧库里的 `answer_image` 数据保持原样
    可用，读取时两者合并（见 `routers/questions._answer_images_of`），
    不需要一次性迁移数据、也不会因为迁移脚本出错而丢图。

    ## 为什么 `answer_status` 不动

    它的语义是「有没有答案」，不是「有几张图」。原来单图也靠它标记
    `present`，多图沿用同一判据，不新增状态。
    """
    _add_column(conn, "questions", "answer_images", "JSON")


def _mig_0010_answer_crops(conn) -> None:
    """答案图的裁切来源：新增 `answer_crops` JSON 列。

    ## 为什么需要记住「从哪裁的」

    `answer_images` 存的是裁好的成品（data URL 或资料库路径）。成品一旦
    落库就**没有原始坐标**了，于是「把这个框往左挪 20 像素」做不到——
    只能回到卷面图从头再裁一遍，而且对不准上一次的位置。

    新增 `answer_crops` 存每个成品的来历：

        [{"url": "/api/images/pages/某卷/p001.png",
          "x": 120, "y": 340, "w": 600, "h": 220,
          "image": "<与 answer_images 同序的那一项>"}, …]

    坐标是**原图字节像素**（前端按 `naturalWidth / 显示宽度` 换算过），
    与显示尺寸无关，换机器、换缩放都能精确还原同一个框。

    ## 为什么单独一列而不是塞进 answer_images

    `answer_images` 的元素有纯字符串（本地直接上传、没有裁切来源），
    改成对象会破坏所有已写的读取方。单独一列可以「有就记、没有就当固定图」。
    """
    _add_column(conn, "questions", "answer_crops", "JSON")


def _mig_0011_difficulty_auto(conn) -> None:
    """难度自动分：新增 `difficulty_auto` REAL 列与人工校准表。

    ## 为什么单独一列而不是覆盖 `difficulty`

    `difficulty` 承载的是「拆解端与人工认为它是几档」，是给人看的最终值。
    自动分是另一个来源，两者必须并存才能对比——尤其是先观察一段真实效果、
    确认特征与人工判断对得上，再决定组卷要不要切过去。

    直接覆盖的后果是：一旦自动分算得不好，人工判断过的值就没了。

    ## `difficulty_labels` 的用途

    老师在编辑页改难度时静默记一条（人工值 + 当时的自动分 + 当时的特征快照）。
    攒够样本后用这些记录拟合权重。特征快照是必需的：特征算法会演进，
    没有当时的快照，旧记录在新算法下无法复现，拟合就是错的。
    """
    _add_column(conn, "questions", "difficulty_auto", "REAL")

    conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS difficulty_labels (
            id INTEGER PRIMARY KEY,
            question_id INTEGER NOT NULL
                REFERENCES questions(id) ON DELETE CASCADE,
            auto REAL,
            human INTEGER NOT NULL,
            features TEXT,
            at DATETIME NOT NULL
        )
    """)
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_dl_question "
        "ON difficulty_labels(question_id)")


def _mig_0012_hash_without_answer(conn) -> None:
    """哈希不再受 answer 影响的纠正性重算。

    ## 为什么必须重算

    `compute_content_hash` 的注释写着「不含 answer」，但代码把
    `q.get("answer")` 传进了 `normalize_q_type`，而后者会用答案把单选升为
    多选（`qtypes.py` 那条纠错规则）。于是 answer **间接**影响哈希。

    实测后果：「先导空白卷、后补答案 ABD」→ 哈希变 → 同一题入库两遍。

    改成 `canonical_q_type`（只看写法与 options）之后，必须把库里已存的
    哈希全部按新算法重算。不重算的话，库里存的是「按含 answer 算法算的
    值」，此后任何重导都会算出不同哈希，重复入库的问题只是换了触发条件。

    ## 序列化改为调用 `services.content_hash`

    早先这里抄了一份运行时的实现（v6 也抄过一份）。四份拷贝都要求
    「紧凑分隔符、ensure_ascii=False、sort_keys=True」逐字节一致——靠人记不住。

    `services/content_hash.py` 只依赖标准库与 `qtypes`（同为纯函数），
    所以迁移可以安全 import；`identity.py` 会拉模型，不能用。
    """
    if "questions" not in _tables(conn):
        return

    import json

    from .services import content_hash as hash_svc

    rows = conn.exec_driver_sql(
        "SELECT id, subject, grade, stem, q_type, options, content_hash "
        "FROM questions").all()

    changed = 0
    for qid, subject, grade, stem, q_type, options, stored in rows:
        try:
            opts = json.loads(options) if options else None
        except (TypeError, ValueError):
            opts = None
        digest = hash_svc.content_hash_from_dict(
            subject, grade, {"stem": stem, "q_type": q_type, "options": opts})
        if digest != stored:
            conn.exec_driver_sql(
                "UPDATE questions SET content_hash=? WHERE id=?", (digest, qid))
            changed += 1

    if changed:
        log.info("migrate: %d 条题目的 content_hash 已按「不含 answer」重算",
                 changed)


def _mig_0013_answer_images_normalize(conn) -> None:
    """把存量的 `answer_image` 并入 `answer_images`，然后清空单图列。

    ## 为什么现在做

    上一版引入 `answer_images` 时保留了 `answer_image` 兼容列，读取时
    「数组为空则用单图兜底」。兜底本身没问题，但它让两列长期并存，
    而两列并存必然产生「以谁为准」的分歧——实测过一次：删掉的图因为
    单图列还有值又冒出来。

    归一之后只有一套数据，不再有兜底路径的隐式行为。单图列保留但始终为空，
    仅作为「这一列曾存在过」的痕迹，不再参与读写。
    """
    if "questions" not in _tables(conn):
        return

    import json

    rows = conn.exec_driver_sql(
        "SELECT id, answer_image, answer_images FROM questions "
        "WHERE answer_image IS NOT NULL AND answer_image != ''").all()

    moved = 0
    for qid, single, packed in rows:
        try:
            current = json.loads(packed) if packed else []
        except (TypeError, ValueError):
            current = []
        images = [str(x) for x in current if str(x).strip()]
        if single not in images:
            images.insert(0, single)
        conn.exec_driver_sql(
            "UPDATE questions SET answer_images=?, answer_image=NULL WHERE id=?",
            (json.dumps(images, ensure_ascii=False), qid))
        moved += 1

    if moved:
        log.info("migrate: %d 条题目的答案图已归一为数组", moved)


def _mig_0014_scope_split(conn) -> None:
    """把 `scope_status` 拆成「自动结论」与「人工决定」两列。

    ## 为什么必须拆

    一个字段同时承载两件事：

    - **事实**：这道题的知识点在不在纲内（纯函数产物，可随时整库重算）；
    - **决定**：人要它进不进组卷池（人工判断，绝不能被自动判据覆盖）。

    于是 `extension` 既是「自动判定的第四种状态」（其实它从不自动产生），
    又是「人工声明放行」。为了不让自动重判覆盖人工结论，代码里写了三处
    `if scope_status == "extension": continue` 的豁免（`scope.py`、
    `questions.py`、`answers.py`）。**每加一处判据就要再写一次豁免**，
    这不会收敛。

    `pending` 更含糊：既是「没有纲可判」，又是新建行的默认值（`models.py`）。
    实测库里 4 道 `数与式` 的题正是这样——既不在任何纲里，也不出现在
    待审核主视图，**沉默地被永久排除**。

    ## 拆法

        scope_computed  ok|suspect|pending   自动结论，可整库重算
        scope_override  include|extend|exclude|NULL   人工决定
        scope_unmatched JSON                 未命中的知识点原文

    有效状态 = `override or computed`，由一个纯函数合成。自动重判只写
    `scope_computed`，人工决定只写 `scope_override`，两者永不同时写一列，
    豁免分支全部可以删掉。

    ## 回填

    `scope_status='extension'` 的行 → `computed='ok'` + `override='extend'`；
    其余原样搬到 `computed`。`scope_status` 列保留不动，供旧代码与回滚。
    """
    _add_column(conn, "questions", "scope_computed", "TEXT")
    _add_column(conn, "questions", "scope_override", "TEXT")
    _add_column(conn, "questions", "scope_unmatched", "JSON")

    if "questions" not in _tables(conn):
        return

    conn.exec_driver_sql(
        "UPDATE questions SET scope_computed = "
        "CASE WHEN scope_status = 'extension' THEN 'ok' ELSE scope_status END, "
        "scope_override = CASE WHEN scope_status = 'extension' THEN 'extend' "
        "ELSE NULL END "
        "WHERE scope_computed IS NULL")

    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_questions_scope_computed "
        "ON questions(scope_computed)")


def _mig_0015_kp_tables(conn) -> None:
    """知识点从 JSON 字符串数组升级为四张关系表。

    ## 为什么必须升级

    知识点现在只是 `units.knowledge_points` 与 `questions.knowledge_points`
    里的字符串数组。三个能力因此做不出来：

    - **别名**：「椭圆的标准方程」与「椭圆方程」是同一个考点，现在只能靠
      `match_approximate` 去修饰词做字符串比较。而修饰词表既不能收
      `相似`/`全等` 这类会误并的词，又永远漏掉新的写法。有了 `kp_alias`
      表，一次人工确认就能永久生效。
    - **共享**：同一个知识点在两册课本里各存一份字符串，改一处另一处不知道。
    - **统计**：「这个知识点出过多少题」只能扫全部行反序列化 JSON。

    ## 四张表

        kp_def        id, name(唯一), subject, grade, stage, created_at
        kp_alias      id, kp_id, alias(唯一索引), source(manual|approx), created_at
        unit_kp       unit_id, kp_id, seq            （哪一册的哪一章含它）
        question_kp   question_id, kp_id, source      （题与考点，多对多）

    `source` 区分「人工登记」与「近似命中自动登记」：前者永不被自动流程
    改动，后者可以随算法改进重算。

    ## 这一步只建表与回填，不改读写

    报告要求四步走：**建表回填 → 按纲走 JOIN → 双写 → 读数切换**。
    这一迁移是第一步，`units.knowledge_points` 与
    `questions.knowledge_points` **原样保留**，所有既有代码路径不受影响。

    这样即使后续某步出问题，回退只需忽略新表——不涉及数据还原。
    """
    conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS kp_def (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            subject TEXT,
            grade INTEGER,
            stage TEXT,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )""")
    conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS kp_alias (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kp_id INTEGER NOT NULL REFERENCES kp_def(id) ON DELETE CASCADE,
            alias TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual',
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )""")
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_kp_alias_alias "
        "ON kp_alias(alias)")
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_kp_alias_kp ON kp_alias(kp_id)")
    conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS unit_kp (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            unit_id INTEGER NOT NULL REFERENCES units(id) ON DELETE CASCADE,
            kp_id INTEGER NOT NULL REFERENCES kp_def(id) ON DELETE CASCADE,
            seq INTEGER
        )""")
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_unit_kp "
        "ON unit_kp(unit_id, kp_id)")
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_unit_kp_kp ON unit_kp(kp_id)")
    conn.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS question_kp (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
            kp_id INTEGER NOT NULL REFERENCES kp_def(id) ON DELETE CASCADE,
            source TEXT NOT NULL DEFAULT 'import'
        )""")
    conn.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_question_kp "
        "ON question_kp(question_id, kp_id)")
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_question_kp_kp ON question_kp(kp_id)")

    if "units" in _tables(conn):
        _backfill_kp_rows(conn, "units", "unit_kp", "unit_id")
    if "questions" in _tables(conn):
        _backfill_kp_rows(conn, "questions", "question_kp", "question_id")


def _backfill_kp_rows(conn, src_table: str, link_table: str,
                      fk_column: str) -> None:
    """把 `knowledge_points` 里的字符串铺进 `kp_def` 与关联表。

    同名知识点只建一行（`kp_def.name` 唯一），所以两册课本共用的考点
    会自动收敛成一条——这正是升级想要的效果。

    学科/年级的取法按表不同：`questions` 自己有这两列；`units` 没有，
    要经 `books` 取。`INSERT OR IGNORE` 保证先到的那条留下——它是「这个
    考点首次被登记的位置」，不参与任何判定。

    ## `INSERT OR IGNORE` 必须把 NOT NULL 列全部显式传值

    实测踩过一次：`question_kp.source` 声明了 `default='import'`，但
    `exec_driver_sql` 走原生 SQL，**模型默认值不生效**。于是插入因
    `NOT NULL` 约束失败，又被 `OR IGNORE` 静默吞掉——建表成功、回填 0 行、
    没有任何报错。

    这类「OR IGNORE + 缺列」是最难发现的形态：它看起来像回填逻辑没跑到。
    这里所有 NOT NULL 列一律显式给值。
    """
    import json

    if src_table == "units":
        sql = (
            "SELECT u.id, u.knowledge_points, b.subject, b.grade "
            "FROM units u LEFT JOIN books b ON b.id = u.book_id "
            "WHERE u.knowledge_points IS NOT NULL "
            "AND u.knowledge_points != ''")
    else:
        sql = (
            f"SELECT id, knowledge_points, subject, grade FROM {src_table} "
            "WHERE knowledge_points IS NOT NULL AND knowledge_points != ''")

    rows = conn.exec_driver_sql(sql).all()

    inserted = 0
    for row_id, packed, subject, grade in rows:
        try:
            names = json.loads(packed) if packed else []
        except (TypeError, ValueError):
            continue
        clean = [str(n).strip() for n in names if str(n).strip()]
        if not clean:
            continue
        for pos, name in enumerate(clean):
            conn.exec_driver_sql(
                "INSERT OR IGNORE INTO kp_def(name, subject, grade) "
                "VALUES (?, ?, ?)", (name, subject, grade))
            kp_id = conn.exec_driver_sql(
                "SELECT id FROM kp_def WHERE name = ?", (name,)).fetchone()[0]
            if src_table == "units":
                conn.exec_driver_sql(
                    "INSERT OR IGNORE INTO unit_kp(unit_id, kp_id, seq) "
                    "VALUES (?, ?, ?)", (row_id, kp_id, pos))
            else:
                conn.exec_driver_sql(
                    "INSERT OR IGNORE INTO question_kp"
                    "(question_id, kp_id, source) VALUES (?, ?, ?)",
                    (row_id, kp_id, "import"))
            inserted += 1

    if inserted:
        log.info("migrate: 知识点关系表回填 %d 条关联", inserted)


def _mig_0016_review_source_dir(conn) -> None:
    """待复核项记下导入时的基准目录。

    `bad_question` 在导入时被隔离，人工补全后走 `import_question_one` 采纳。
    该题的 `images` 若用 `path`（CLI 拆解的常态），采纳时需要原始 bundle
    所在目录来解析；没有它 `_save_image(..., source_dir=None)` 会直接报错，
    于是「补全后入库」对 CLI 拆解产物永远失败。存下该目录，采纳时即可
    按同一基准解析，且仍受 `_resolve_source_image` 的穿越防线约束。
    """
    _add_column(conn, "review_queue", "source_dir", "TEXT")


MIGRATIONS: list[tuple[int, str, callable]] = [
    (1, "baseline: 补列兜底（旧库升级用）", _mig_0001_baseline),
    (2, "question_sources 题号部分唯一索引", _mig_0002_source_partial_unique),
    (3, "旧库空答案回填 missing", _mig_0003_legacy_answer_backfill),
    (4, "review_queue 补 batch_id / book_id", _mig_0004_review_queue_scope),
    (5, "role / doc_kind 收敛为三档", _mig_0005_normalize_roles),
    (6, "题型收敛为四类并重算 content_hash", _mig_0006_four_qtypes),
    (7, "计算题改判为填空题并重算 content_hash", _mig_0007_calc_to_blank),
    (8, "books 补 exam_year 并从标题回填", _mig_0008_book_exam_year),
    (9, "questions 补 answer_images（答案图可多张）", _mig_0009_answer_images),
    (10, "questions 补 answer_crops（裁切可再调整）", _mig_0010_answer_crops),
    (11, "difficulty_auto 列与人工校准表", _mig_0011_difficulty_auto),
    (12, "content_hash 按「不含 answer」重算", _mig_0012_hash_without_answer),
    (13, "答案图归一为数组", _mig_0013_answer_images_normalize),
    (14, "scope 拆分为自动结论与人工决定", _mig_0014_scope_split),
    (15, "知识点关系表（kp_def/kp_alias/unit_kp/question_kp）", _mig_0015_kp_tables),
    (16, "review_queue 记下导入基准目录（补全后采纳题图用）", _mig_0016_review_source_dir),
]

SCHEMA_VERSION = MIGRATIONS[-1][0]


def _current_version(conn) -> int:
    if "schema_meta" not in _tables(conn):
        return 0
    row = conn.exec_driver_sql(
        "SELECT value FROM schema_meta WHERE key='version'").first()
    if not row or row[0] is None:
        return 0
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return 0


def _set_version(conn, version: int) -> None:
    conn.exec_driver_sql(
        "INSERT INTO schema_meta(key, value) VALUES('version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(version),))


def _backup_before_migrate(before: int) -> Path | None:
    """升级前把库备份到 `data/backup/`，返回备份路径。

    ## 为什么迁移要有退路

    `MIGRATIONS` 是单向列表，没有降级。v6→v7 那种「改口径」的迁移一旦出
    问题，只能再开一条往前修，历史永久累积。有备份至少能退回去。

    ## 为什么用 `sqlite3.backup()` 而不是复制文件

    WAL 模式下直接 `copy2` 可能拷到一个「主文件已更新、日志还没合并」的
    中间态，恢复回来是坏的。`backup()` 走的是 SQLite 自己的快照协议，
    保证一致。

    ## 只保留最近 5 份

    单个库几十 MB，无限留着会撑爆磁盘。按时间戳排序保留最新的 5 份。
    """
    if before <= 0:
        return None

    try:
        import sqlite3
        from datetime import datetime, timezone

        backup_dir = DATA_DIR / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target = backup_dir / f"tiku-v{before}-{stamp}.db"

        source = sqlite3.connect(str(DB_PATH))
        try:
            dest = sqlite3.connect(str(target))
            try:
                source.backup(dest)
            finally:
                dest.close()
        finally:
            source.close()

        old = sorted(backup_dir.glob("tiku-v*.db"))
        for path in old[:-5]:
            try:
                path.unlink()
            except OSError:
                pass
        return target
    except Exception:                                       # noqa: BLE001
        log.warning("migrate: 备份失败，继续升级", exc_info=True)
        return None


def migrate() -> None:
    """按序执行未应用的迁移。幂等，可重复运行。迁移前自动备份。

    备份只在**确实要升级**时做：已经是最新版本时什么都不改，不该产生
    备份文件，否则每次启动都会多出一份。

    备份在事务外先做：若备份失败，`_backup_before_migrate` 只记录警告、
    继续升级——「备份不上」不该让服务起不来，那是比数据风险更糟的可用性
    问题。用户能从日志看到警告。
    """
    with engine.connect() as probe:
        pending = _current_version(probe) if "schema_meta" in _tables(probe) else 0
    if pending < SCHEMA_VERSION and DB_PATH.exists():
        backup = _backup_before_migrate(pending)
        if backup is not None:
            log.info("migrate: 已备份到 %s", backup.name)

    with engine.begin() as conn:
        base_exists = "schema_meta" in _tables(conn)
        if not base_exists:
            conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS schema_meta ("
                "key TEXT PRIMARY KEY, value TEXT)")
        current = _current_version(conn)
        for version, label, fn in MIGRATIONS:
            if version <= current:
                continue
            fn(conn)
            _set_version(conn, version)
            log.info("migrate: v%d applied — %s", version, label)


def init_db() -> None:
    from . import models  # noqa: F401

    Base.metadata.create_all(engine)
    migrate()


def info() -> dict:
    """调试用：当前库版本与表清单。"""
    with engine.connect() as conn:
        return {
            "version": _current_version(conn),
            "expected": SCHEMA_VERSION,
            "tables": sorted(_tables(conn)),
        }
