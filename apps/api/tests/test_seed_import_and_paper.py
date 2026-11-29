"""核心链路测试：schema 校验 → 纲与样例题导入 → 对纲校验 → 组卷 → 换题。

跑法：cd 仓库根目录 && python -m pytest apps/api/tests -q
测试使用独立的临时数据库，绝不触碰 data/tiku.db。

小学样例题库已从 seed/ 移入 tests/fixtures/primary/，仅作回归夹具：
它们曾由启动钩子自动导入真实库，混进用户的组卷池。现在 seed/ 只保留
初中数学纲（系统的对纲标尺），样例题必须显式指定路径才会被导入。
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="tiku-test-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import json  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.config import SEED_DIR  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import Book, Paper, Question  # noqa: E402
from app.schemas import PaperGenerate  # noqa: E402
from app.services import paper_builder  # noqa: E402
from app.services.bundle_import import import_bundle_file, validate_bundle  # noqa: E402

PRIMARY_DIR = Path(__file__).resolve().parent / "fixtures" / "primary"


def _all_bundles() -> list[Path]:
    """实际参与测试的全部 bundle：初中纲 + 小学回归夹具。"""
    return sorted(SEED_DIR.glob("*.json")) + sorted(PRIMARY_DIR.glob("*.json"))


@pytest.fixture(scope="module", autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield


@pytest.fixture(scope="module")
def seeded():
    with SessionLocal() as db:
        for p in _all_bundles():
            import_bundle_file(db, p)
        db.commit()
        yield db


def test_seed_bundles_validate():
    for p in _all_bundles():
        kind = validate_bundle(json.loads(p.read_text(encoding="utf-8")))
        assert kind in ("catalog", "question")


def test_seed_dir_has_no_primary_school_content():
    """seed/ 不得再含小学内容：它随代码分发，会被当成产品内置数据。"""
    for p in SEED_DIR.glob("*.json"):
        meta = json.loads(p.read_text(encoding="utf-8"))["book"]
        assert meta["grade"] >= 7, f"{p.name} 是小学生源，应留在 tests/fixtures/primary/"


def _count_in_book(db, book_id: int) -> int:
    """某份文档里的题目数（去重后的题目条数）。题目不再直接挂 book，需经来源表统计。"""
    from app.models import ImportBatch, QuestionSource

    return db.scalar(
        select(func.count(func.distinct(QuestionSource.question_id)))
        .join(ImportBatch, QuestionSource.batch_id == ImportBatch.id)
        .where(ImportBatch.book_id == book_id)) or 0


def _source_count_in_book(db, book_id: int) -> int:
    """某份文档里的来源行数（= 原文中的题目出现次数）。"""
    from app.models import ImportBatch, QuestionSource

    return db.scalar(
        select(func.count())
        .select_from(QuestionSource)
        .join(ImportBatch, QuestionSource.batch_id == ImportBatch.id)
        .where(ImportBatch.book_id == book_id)) or 0


def test_import_counts(seeded):
    books = seeded.scalars(select(Book)).all()
    textbooks = [b for b in books if b.role == "textbook"]
    papers = [b for b in books if b.role != "textbook"]
    # 纲的册数由 seed 目录决定，不在测试里写死「2 本」——
    # 每加一册教材纲都要改断言，会让测试变成维护负担而非护栏。
    catalog_files = [p for p in _all_bundles()
                     if "units" in json.loads(p.read_text(encoding="utf-8"))]
    question_files = [p for p in _all_bundles()
                      if "questions" in json.loads(p.read_text(encoding="utf-8"))]
    assert len(textbooks) == len(catalog_files)
    assert len(papers) == len(question_files)
    # 小学夹具与初中纲共存：跨学段共库是设计要求，不能被某个年级的纲挤掉
    grades = {(b.subject, b.grade) for b in textbooks}
    assert {("数学", 1), ("数学", 7), ("数学", 8), ("数学", 9)} <= grades
    math = seeded.scalar(select(Book).where(Book.title == "自编卷·数学一年级上（第一单元）"))
    chinese = seeded.scalar(select(Book).where(Book.title == "自编卷·语文一年级上（第一、二单元）"))
    assert math and chinese
    # 数学卷 55 条录入，其中「口算：3－3＝（ ）」在第五单元与第七单元各出现一次，
    # 按 content_hash 合并为一道题、保留两条来源 —— 这正是内容去重的预期行为。
    assert _source_count_in_book(seeded, math.id) == 55
    assert _count_in_book(seeded, math.id) == 54
    assert _source_count_in_book(seeded, chinese.id) == 35
    assert _count_in_book(seeded, chinese.id) == 35


def test_scope_classification(seeded):
    """对纲校验：纲内题 ok；显式提优 extension；纲缺失才 pending。"""
    statuses = {s for (s,) in seeded.execute(select(Question.scope_status)).all()}
    assert "ok" in statuses
    assert "extension" in statuses  # 数学智慧挑战 3 题
    assert "pending" not in statuses
    ext = seeded.scalars(select(Question).where(Question.scope_status == "extension")).all()
    assert len(ext) == 3
    assert all(q.unit_id is not None for q in ext)  # extension 也应归属到提示单元


def test_generate_math_paper(seeded):
    """组卷按四类配额抽题。

    小学数学自编卷里的原始题型是 `口算`/`连线`/`看图列式`/`应用`，
    入库时已折叠为四类：口算→填空、连线→填空、看图列式/应用→解答。
    所以这里按四类下单，断言也按四类核。原始写法留在 `content.raw_q_type`。
    """
    textbook = seeded.scalar(select(Book).where(
        Book.title == "人教版数学一年级上册（2024）"))
    # 配额从真实可选量取，不写死数字：写死会让「加了一道题」这类正常变化
    # 变成测试失败，而测试本该盯的是「按四类配额能否正确抽题」。
    units = paper_builder.resolve_units(
        __import__("app.services.scope", fromlist=["x"]).session_units(textbook),
        PaperGenerate(textbook_id=textbook.id, unit_from=1, unit_to=1))
    avail = paper_builder.pool_stats(seeded, textbook, [u.id for u in units])
    counts = {"填空题": min(18, avail.get("填空题", 0)),
              "解答题": min(7, avail.get("解答题", 0))}
    assert counts["填空题"] and counts["解答题"], f"第一单元可用量不足：{avail}"

    paper = paper_builder.generate_paper(seeded, PaperGenerate(
        textbook_id=textbook.id, unit_from=1, unit_to=1,
        counts=counts,
        total_score=100, duration_minutes=60, seed=7,
    ))
    seeded.commit()
    types = [it.snapshot["q_type"] for it in paper.items]
    assert types.count("填空题") == counts["填空题"]
    assert types.count("解答题") == counts["解答题"]
    assert set(types) <= {"单选题", "多选题", "填空题", "解答题"}, "卷面上不应出现四种之外的题型"
    assert sum(it.score for it in paper.items) == 100
    assert paper.title.startswith("1年级数学上册")
    stems = [it.snapshot["stem"] for it in paper.items]
    assert len(stems) == len(set(stems)), "同一张卷不应出现重复题干"


def test_generate_chinese_paper_with_extension(seeded):
    """语文卷：选择→单选、拼音/笔画/字谜/默写/听写/古诗/填空→填空、连线→填空。"""
    textbook = seeded.scalar(select(Book).where(
        Book.title == "统编版语文一年级上册（2024）"))
    counts = {"单选题": 6, "填空题": 10}
    paper = paper_builder.generate_paper(seeded, PaperGenerate(
        textbook_id=textbook.id, unit_from=1, unit_to=2,
        counts=counts, total_score=100, duration_minutes=60, seed=3,
        include_extension=True,
    ))
    seeded.commit()
    assert len(paper.items) == 16
    assert sum(it.score for it in paper.items) == 100
    # 没勾 include_extension 时，extension 不入池；这两类题本身在纲内，仍能出卷
    paper2 = paper_builder.generate_paper(seeded, PaperGenerate(
        textbook_id=textbook.id, unit_from=1, unit_to=2,
        counts=counts, total_score=100, duration_minutes=60, seed=3,
        include_extension=False,
    ))
    assert len(paper2.items) == 16
    ext_ids = {q.id for q in seeded.scalars(
        select(Question).where(Question.scope_status == "extension")).all()}
    assert not ({it.question_id for it in paper2.items} & ext_ids)


def test_replace_question(seeded):
    paper = seeded.scalars(select(Paper)).first()
    item = paper.items[0]
    old_qid = item.question_id
    new_item = paper_builder.replace_question(seeded, paper, item.id)
    seeded.commit()
    assert new_item is not None
    assert new_item.question_id != old_qid
    assert new_item.snapshot["q_type"] == item.snapshot["q_type"]


def test_reimport_is_idempotent(seeded):
    """重复导入同一 bundle 不应产生重复题。"""
    p = PRIMARY_DIR / "questions-自编卷-数学一年级上-第一单元.json"
    before = seeded.scalar(select(func.count()).select_from(Question))
    import_bundle_file(seeded, p)
    seeded.commit()
    after = seeded.scalar(select(func.count()).select_from(Question))
    assert before == after


def test_catalogs_cover_whole_junior_math(seeded):
    """初中数学纲：章号跨学期连续（七上 1~6 … 九上 25~30），不能出现断号。

    对纲校验依赖单元存在；断号会让某一学期的题全部落到 pending。
    """
    chapters = []
    for b in seeded.scalars(select(Book).where(
            Book.role == "textbook", Book.subject == "数学", Book.grade >= 7)).all():
        chapters.extend(u.seq for u in b.units)
    chapters.sort()
    assert chapters == list(range(1, 31)), f"初中数学章号应为 1~30 连续，实际 {chapters}"


def test_knowledge_point_names_are_unique_per_book(seeded):
    """初中数学纲里知识点名不得重复。

    导入端 build_kp_index 以「先出现的单元为准」（setdefault），重名会让题目被
    静默归到靠前的单元。小学纲的螺旋编排（`数序`、`比大小` 在 1~5 与 6~10 各出现
    一次）属于有意复用，故此处只约束初中纲——那些名字是逐章唯一的。
    """
    for b in seeded.scalars(select(Book).where(
            Book.role == "textbook", Book.subject == "数学", Book.grade >= 7)).all():
        names: list[str] = []
        for u in b.units:
            names.extend(u.knowledge_points or [])
        dup = {n for n in names if names.count(n) > 1}
        assert not dup, f"{b.title} 有重复知识点：{sorted(dup)}"
