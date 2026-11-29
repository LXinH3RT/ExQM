"""四类题型的归一、复选单元范围、难度区间。

这三项都是「入库/组卷口径」的改动，表面上是界面调整，实际会静默影响
「这道题能不能被抽出来」：

- 题型不归一 → 库里留着一个第五种值，组卷配额按四类算，那道题永远抽不出来，
  但它在题库里真实存在、也计入统计，是最难查的一类缺陷。
- 复选单元若把不属于本册的 id 静默忽略 → 「我明明勾了第 15 章，卷里却没有
  一道 15 章的题」会长时间查不出来。
- 难度区间若选反（min>max）直接返回空池 → 用户只会看到「可用 0 题」，
  不知道是自己把滑杆拉反了。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="tiku-qtypes-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import Book, Question  # noqa: E402
from app.schemas import PaperGenerate  # noqa: E402
from app.services import paper_builder  # noqa: E402
from app.services import qtypes as qtypes_svc  # noqa: E402
from app.services.bundle_import import import_bundle  # noqa: E402


@pytest.fixture(autouse=True)
def _db():
    """每个测试一套干净的库。

    不能按模块共享：组卷相关的测试都要先铺一个可抽题的小题库，
    共用库的话前一个测试留下的题会混进后一个的「可用量」，
    断言数字就得跟着改，测试会变成维护负担而不再是护栏。
    """
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


def _catalog(units: list[tuple[int, str, list[str]]]) -> dict:
    return {
        "schema_version": 1,
        "book": {
            "role": "textbook", "subject": "数学", "grade": 8, "semester": "上册",
            "publisher": "人教版", "edition_year": 2025,
            "title": "测试用八上纲", "source_file": "test-catalog.json",
        },
        "units": [
            {"seq": seq, "name": name, "knowledge_points": kps}
            for seq, name, kps in units
        ],
    }


def _paper_bundle(questions: list[dict]) -> dict:
    return {
        "schema_version": 1,
        "book": {
            "role": "paper", "subject": "数学", "grade": 8, "semester": "上册",
            "publisher": "人教版", "edition_year": 2025,
            "title": "测试用八上卷", "source_file": "test-paper.json",
        },
        "source_textbook_title": "测试用八上纲",
        "questions": questions,
    }


def _q(no: str, stem: str, q_type: str, kps: list[str], **kw) -> dict:
    return {"question_no": no, "stem": stem, "q_type": q_type,
            "knowledge_points": kps, "difficulty": kw.pop("difficulty", 3), **kw}


# ------------------------------------------------------------------ 题型归一

@pytest.mark.parametrize("raw,want", [
    ("单选题", "单选题"),
    ("多选题", "多选题"),
    ("填空题", "填空题"),
    ("解答题", "解答题"),
    ("计算题", "填空题"),        # 现行口径：计算题归填空（用户 2026-11-29 决定）
    (" 计算 题 ", "填空题"),     # 空白容错
])
def test_normalize_q_type(raw, want):
    assert qtypes_svc.normalize_q_type(raw) == want


def test_normalize_still_tolerates_whitespace_in_canonical_names():
    """四类名的空白容错要保住：`填空 题` 是手工录入的常见笔误。"""
    assert qtypes_svc.normalize_q_type("填空 题") == "填空题"
    assert qtypes_svc.normalize_q_type("单 选题") == "单选题"


@pytest.mark.parametrize("removed", [
    "口算", "判断", "判断题", "拼音", "连线", "默写", "字词", "笔画",
    "选择", "选择题", "单选", "单项选择题", "填空",
    "多选", "多项选择题", "不定项选择题",
    "应用题", "作文题", "阅读理解", "其他",
])
def test_removed_aliases_are_no_longer_accepted(removed):
    """已删除的旧名不再是合法输入。

    这条盯的是「删干净了没有」。留着任何一条，就意味着库里仍可能出现
    第五种题型值，而组卷配额只认四类——那道题会永远抽不出来却又占着题库。
    """
    assert not qtypes_svc.is_accepted_q_type(removed)
    hint = qtypes_svc.explain_rejected_q_type(removed)
    assert hint, f"{removed} 应给出改写提示"


def test_calc_type_is_the_only_accepted_legacy_name():
    """兼容面收敛到只此一项，防止日后有人「顺手加回来」。"""
    assert qtypes_svc._Q_TYPE_ALIASES == {"计算题": "填空题"}


@pytest.mark.parametrize("raw,want_in", [
    ("口算", "填空题"),
    ("选择", "单选题"),
    ("多选", "多选题"),
    ("作文题", "解答题"),
    ("计算", ""),               # 无固定对应关系
    ("其他", ""),
])
def test_rejected_hint_points_to_four_classes(raw, want_in):
    """报错提示必须把人引向四类之一，不能引向另一个非法值。"""
    hint = qtypes_svc.explain_rejected_q_type(raw)
    if want_in:
        assert want_in in hint, hint
    else:
        assert "自行判断" in hint, hint


def test_rejected_hint_is_empty_for_good_values():
    for ok in qtypes_svc.CANONICAL_TYPES:
        assert qtypes_svc.explain_rejected_q_type(ok) == ""


def test_normalize_empty_falls_back_by_options():
    """题型缺失时按「有没有选项」兜底，不留空值。"""
    assert qtypes_svc.normalize_q_type("", ["A", "B"]) == "单选题"
    assert qtypes_svc.normalize_q_type("", None) == "解答题"


def test_normalize_promotes_single_with_multi_answer():
    """声明单选但答案是多个字母 → 升为多选（纠错，不是猜）。"""
    assert qtypes_svc.normalize_q_type("单选题", ["A", "B", "C"], "ABD") == "多选题"
    assert qtypes_svc.normalize_q_type("单选题", ["A", "B", "C"], "B") == "单选题"
    # 带文字的答案不算多选：`AD 边上的高` 是以字母命名的线段
    assert qtypes_svc.normalize_q_type("单选题", ["A", "B"], "AD边上的高") == "单选题"


def test_registry_self_check_passes():
    assert qtypes_svc.validate_registry() == []
    assert qtypes_svc.TYPE_ORDER == ["单选题", "多选题", "填空题", "解答题"]


def test_schema_accepts_every_alias():
    """schema 枚举必须覆盖别名表的全部键。

    这两处是分开维护的：schema 管「输入能不能进」，别名表管「进去以后算哪一类」。
    若某个别名只在别名表里而 schema 不收，那道题会在校验阶段整包被拒，
    报错信息是一串「不在枚举中」，与「题型要归一」这件事毫无关系，
    排查起来极费时——所以这里做一次交叉检查。
    """
    import json

    from app.config import SCHEMA_DIR

    schema = json.loads(
        (SCHEMA_DIR / "question-bundle.schema.json").read_text(encoding="utf-8"))
    enum = set(schema["$defs"]["question"]["properties"]["q_type"]["enum"])
    missing = set(qtypes_svc._Q_TYPE_ALIASES) - enum
    assert not missing, f"schema 未接受这些别名：{sorted(missing)}"
    assert set(qtypes_svc.CANONICAL_TYPES) <= enum


def test_schema_rejects_removed_aliases():
    """反向检查：已删除的旧名不能在 schema 枚举里复活。

    只查「别名表 ⊆ 枚举」这一侧不够——把旧名加回枚举也不会被发现，
    结果是 schema 放行、归一函数却按兜底改判，两者悄悄不一致。
    """
    import json

    from app.config import SCHEMA_DIR

    schema = json.loads(
        (SCHEMA_DIR / "question-bundle.schema.json").read_text(encoding="utf-8"))
    enum = set(schema["$defs"]["question"]["properties"]["q_type"]["enum"])
    allowed = set(qtypes_svc.CANONICAL_TYPES) | set(qtypes_svc._Q_TYPE_ALIASES)
    assert enum == allowed, f"schema 枚举与可接受写法不一致：多={sorted(enum - allowed)} 少={sorted(allowed - enum)}"


def test_precheck_names_the_question_and_the_fix():
    """旧题型在 schema 校验之前就被拦下，并指出题号与改法。

    直接交给 jsonschema 的话，报错是 `/questions/17/q_type: '口算' is not one
    of [...]`，既不说第几题（题号是人对着卷子核对的依据），也不说该改成什么。
    """
    from app.services.bundle_import import _precheck_qtypes

    data = {"questions": [
        {"question_no": "1", "q_type": "单选题"},
        {"question_no": "23", "q_type": "口算"},
    ]}
    with pytest.raises(ValueError) as ei:
        _precheck_qtypes(data)
    msg = str(ei.value)
    assert "23" in msg and "口算" in msg and "填空题" in msg


def test_precheck_passes_calc_type():
    """`计算题` 是唯一被接受的旧名，预检不得拦它。"""
    from app.services.bundle_import import _precheck_qtypes

    _precheck_qtypes({"questions": [{"question_no": "1", "q_type": "计算题"}]})


# ------------------------------------------------------------------ 入库归一

def test_import_normalizes_qtype_and_keeps_raw():
    """旧题型写法入库后变成四类之一，原始写法留在 content.raw_q_type。

    `计算题` 与 `填空题` 字面不同，所以要记 raw_q_type；若拆解端直接写
    `填空题`，归一后与原文一致，就没有记录的必要——这一条正是防
    「每道题都往 content 里塞一个同义字符串」的膨胀。
    """
    with SessionLocal() as db:
        import_bundle(db, _catalog([(13, "三角形", ["全等三角形", "勾股定理"])]))
        import_bundle(db, _paper_bundle([
            _q("1", "计算 $1+1$ 的值。", "计算题", ["全等三角形"]),
            _q("2", "下列各式中正确的是（　）", "单选题", ["勾股定理"],
               options=["A. 1", "B. 2", "C. 3", "D. 4"], answer="B"),
            _q("3", "已按四类书写的题", "填空题", ["勾股定理"]),
        ]))
        db.commit()
        qs = {q.stem: q for q in db.scalars(select(Question)).all()}
        calc = qs["计算 $1+1$ 的值。"]
        assert calc.q_type == "填空题"
        assert (calc.content or {}).get("raw_q_type") == "计算题"
        # 原始写法与归一值相同时不记 raw_q_type，避免 content 字段无谓膨胀
        assert not (qs["已按四类书写的题"].content or {}).get("raw_q_type")
        # 库里不应存在四类之外的值
        assert {q.q_type for q in qs.values()} <= set(qtypes_svc.CANONICAL_TYPES)


def test_content_hash_uses_normalized_type():
    """同一题写 `计算题` 或 `填空题`，哈希必须相同，重导不能变成两道题。"""
    base = {"stem": "求 $x$ 的值。", "options": None}
    h1 = __import__("app.services.identity", fromlist=["x"]).compute_content_hash(
        "数学", 8, {**base, "q_type": "计算题"})
    h2 = __import__("app.services.identity", fromlist=["x"]).compute_content_hash(
        "数学", 8, {**base, "q_type": "填空题"})
    assert h1 == h2


@pytest.mark.parametrize("existing_content", [
    None,                                  # 早期导入：content 为 SQL NULL
    "null",                                # 早期导入：content 为 JSON 字面 null
    '{"figures": []}',                     # 有内容但没有 raw_q_type
    '{"raw_q_type": "计算题"}',            # 已经有记录：不能被覆盖
])
def test_migration_keeps_raw_q_type(tmp_path, existing_content):
    """迁移 v6 改题型前，必须先把原始写法记进 content.raw_q_type。

    这条缺陷真实发生过一次：迁移直接 UPDATE q_type，把「这题原来是计算题」
    抹掉了。题目本身没坏，但卷面排版与日后核对拆解质量所需的那份信息
    永久丢失——而它当时只存在于那一列里。用一份独立的小库复现全过程。
    """
    import json as _json

    from sqlalchemy import create_engine, text

    from app.db import _record_raw_q_type

    engine2 = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    with engine2.begin() as conn:
        conn.execute(text(
            "CREATE TABLE questions (id INTEGER PRIMARY KEY, q_type TEXT, content TEXT)"))
        conn.execute(
            text("INSERT INTO questions VALUES (1, '计算题', :c)"),
            {"c": existing_content})
        _record_raw_q_type(conn, "计算题")
        row = conn.execute(
            text("SELECT content FROM questions WHERE id=1")).fetchone()
    engine2.dispose()

    content = _json.loads(row[0])
    assert content["raw_q_type"] == "计算题"
    # 原有键不能被冲掉
    if existing_content == '{"figures": []}':
        assert content["figures"] == []


def test_migration_is_idempotent_on_raw_q_type(tmp_path):
    """重跑迁移不覆盖已有 raw_q_type。

    幂等在这里不是洁癖：迁移只在版本号落后时执行，但开发期反复回滚、
    手工补跑 SQL 都很常见，一次重跑若把首次记录的真实原始题型冲成
    当前已归一的题型，就等于悄悄伪造了一份「原本就是四类」的假证据。
    """
    import json as _json

    from sqlalchemy import create_engine, text

    from app.db import _record_raw_q_type

    engine2 = create_engine(f"sqlite:///{tmp_path / 'mig2.db'}")
    with engine2.begin() as conn:
        conn.execute(text(
            "CREATE TABLE questions (id INTEGER PRIMARY KEY, q_type TEXT, content TEXT)"))
        conn.execute(
            text("INSERT INTO questions VALUES (1, '计算题', :c)"),
            {"c": '{"raw_q_type": "口算"}'})
        _record_raw_q_type(conn, "计算题")
        row = conn.execute(
            text("SELECT content FROM questions WHERE id=1")).fetchone()
    engine2.dispose()
    assert _json.loads(row[0])["raw_q_type"] == "口算"


# ------------------------------------------------------------------ 复选范围与难度

def _seed_pool(db) -> Book:
    import_bundle(db, _catalog([
        (13, "第十三章 三角形", ["全等三角形"]),
        (14, "第十四章 整式", ["整式乘法"]),
        (15, "第十五章 分式", ["分式方程"]),
    ]))
    import_bundle(db, _paper_bundle([
        _q("1", "三角形题一", "单选题", ["全等三角形"], difficulty=1,
           options=["A. 1", "B. 2"], answer="A"),
        _q("2", "三角形题二", "单选题", ["全等三角形"], difficulty=5,
           options=["A. 1", "B. 2"], answer="B"),
        _q("3", "整式题", "填空题", ["整式乘法"], difficulty=3),
        _q("4", "分式题", "解答题", ["分式方程"], difficulty=2),
    ]))
    db.commit()
    textbook = db.scalar(select(Book).where(Book.title == "测试用八上纲"))
    # 题目一律确认入池：组卷只看 confirmed
    for q in db.scalars(select(Question)).all():
        q.status = "confirmed"
    db.commit()
    return textbook


def test_unit_ids_allows_non_contiguous_selection():
    """复选第 13、15 章、跳过 14 章：卷里应有 13 与 15 的题，没有 14 的。"""
    with SessionLocal() as db:
        textbook = _seed_pool(db)
        units = {u.seq: u for u in textbook.units}
        paper = paper_builder.generate_paper(db, PaperGenerate(
            textbook_id=textbook.id,
            unit_ids=[units[13].id, units[15].id],
            counts={"单选题": 2, "解答题": 1},
            total_score=100, seed=1,
        ))
        db.commit()
        kps = {kp for it in paper.items for kp in it.snapshot["knowledge_points"]}
        assert "整式乘法" not in kps, "跳过的第 14 章不应出现在卷中"
        assert "全等三角形" in kps and "分式方程" in kps
        assert paper_builder.unit_seqs(paper) == [13, 15]
        # 断号范围在卷名里应压成 `第13、15章` 而不是 `第13~15章`
        assert "第13" in paper.title and "第15" in paper.title
        assert "13~15" not in paper.title


def test_unit_ids_rejects_foreign_unit():
    """不属于本册的单元 id 必须报错，不能静默忽略。"""
    with SessionLocal() as db:
        textbook = _seed_pool(db)
        other = Book(role="textbook", subject="数学", grade=9, semester="上册",
                     publisher="人教版", edition_year=2025, title="别的册",
                     source_file="other.json")
        db.add(other)
        db.flush()
        from app.models import Unit
        u = Unit(book_id=other.id, seq=1, name="别的章", knowledge_points=["x"])
        db.add(u)
        db.commit()
        with pytest.raises(ValueError, match="不属于该课本"):
            paper_builder.generate_paper(db, PaperGenerate(
                textbook_id=textbook.id, unit_ids=[u.id],
                counts={"填空题": 1}, seed=1))


def test_difficulty_range_filters_pool():
    """难度 1-2 时，难度 5 的题不应被抽到。"""
    with SessionLocal() as db:
        textbook = _seed_pool(db)
        units = {u.seq: u for u in textbook.units}
        stats = paper_builder.pool_stats(
            db, textbook, [units[13].id], difficulty=(1, 2))
        assert stats["单选题"] == 1          # 只有难度 1 那道
        stats5 = paper_builder.pool_stats(
            db, textbook, [units[13].id], difficulty=(5, 5))
        assert stats5["单选题"] == 1
        # 不限难度时两道都在
        assert paper_builder.pool_stats(db, textbook, [units[13].id])["单选题"] == 2


def test_difficulty_range_reversed_is_corrected():
    """min>max 自动纠正，不返回空池。"""
    with SessionLocal() as db:
        textbook = _seed_pool(db)
        units = {u.seq: u for u in textbook.units}
        cfg = PaperGenerate(textbook_id=textbook.id, difficulty_min=5,
                            difficulty_max=1, counts={"单选题": 1})
        assert paper_builder._difficulty_range(cfg) == (1, 5)
        stats = paper_builder.pool_stats(
            db, textbook, [units[13].id], difficulty=paper_builder._difficulty_range(cfg))
        assert stats["单选题"] == 2


def test_pool_stats_always_lists_four_types():
    """配额表要保持四行，某类为 0 也要出现。"""
    with SessionLocal() as db:
        textbook = _seed_pool(db)
        units = {u.seq: u for u in textbook.units}
        stats = paper_builder.pool_stats(db, textbook, [units[13].id])
        assert list(stats) == ["单选题", "多选题", "填空题", "解答题"]
        assert stats["多选题"] == 0


def test_deprecated_qtype_in_counts_is_rejected():
    """配额里写旧题型名必须报错，不能静默少出题。

    组卷配额只认四类。旧调用方仍会传 `{"计算题": 2}`——注意它虽然还是
    **可接受的入库写法**（别名折为填空题），却**不是**合法的配额键：
    配额按归一后的四类各占一行，写旧名那一行永远不会被读到。若静默跳过，
    「要求 18 题」会安静地变成「出 16 题」，而卷面看起来完全正常——
    这类缺陷只有数题数才能发现。本轮就是这样发现
    `scripts/make_sample_paper.py` 里还留着 `计算题` 的。
    """
    with SessionLocal() as db:
        textbook = _seed_pool(db)
        units = {u.seq: u for u in textbook.units}
        with pytest.raises(ValueError, match="已废弃的题型"):
            paper_builder.generate_paper(db, PaperGenerate(
                textbook_id=textbook.id, unit_ids=[units[13].id],
                counts={"单选题": 2, "计算题": 2}, seed=1))


def test_zero_valued_deprecated_key_is_tolerated():
    """配额为 0 的旧键不必报错：它事实上不要求出题。

    前端会把所有题型都放进 counts（某些留空即 0），若 0 也报错，
    正常请求就会失败。判据是「要出几题」，不是「键出现了没有」。
    """
    with SessionLocal() as db:
        textbook = _seed_pool(db)
        units = {u.seq: u for u in textbook.units}
        paper = paper_builder.generate_paper(db, PaperGenerate(
            textbook_id=textbook.id, unit_ids=[units[13].id],
            counts={"单选题": 1, "计算题": 0}, seed=1))
        db.commit()
        assert len(paper.items) == 1
