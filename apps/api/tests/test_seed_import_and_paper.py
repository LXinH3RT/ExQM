"""核心链路测试：schema 校验 → 纲与样例题导入 → 对纲校验 → 组卷 → 换题。

跑法：cd 仓库根目录 && python -m pytest apps/api/tests -q
测试使用独立的临时数据库，绝不触碰 data/tiku.db。

## 夹具是运行时合成的，仓库里没有任何教材/试题内容

早先这个文件依赖 `seed/` 下的真实人教版纲与 `tests/fixtures/primary/` 下的
自编卷题目。那批文件随代码分发、进过 git、也打进过发布包——等于把受版权
保护的教学内容一路带到了用户端。现在改为由 `fixtures/synth.py` 现场生成
虚构教材与虚构题目。

生成器不只造数据，还**决定数量**：测试从生成器读回期望值再比对，而不是
在断言里写死「55 条来源」。数量随夹具变化时两边一起变，断言的含义不变。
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
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

import json  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

import synth  # noqa: E402
from app.config import SEED_DIR  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from conftest import build_migrated_db  # noqa: E402
from app.models import Book, Paper, Question  # noqa: E402
from app.schemas import PaperGenerate  # noqa: E402
from app.services import paper_builder  # noqa: E402
from app.services import scope as scope_svc  # noqa: E402
from app.services.bundle_import import import_bundle_file, validate_bundle  # noqa: E402


@pytest.fixture(scope="module")
def bundle_dir(tmp_path_factory) -> Path:
    """把合成 bundle 落成文件。

    走文件而不是内存 dict，是为了让「按 bundle 所在目录解析题图相对路径」
    那条分支也能被走到。
    """
    dest = tmp_path_factory.mktemp("bundles")
    synth.write_all(dest)
    return dest


@pytest.fixture(scope="module")
def _db():
    Base.metadata.drop_all(engine)
    build_migrated_db(engine)
    yield


@pytest.fixture(scope="module")
def seeded(_db, bundle_dir):
    with SessionLocal() as db:
        for p in sorted(bundle_dir.glob("*.json")):
            import_bundle_file(db, p)
        db.commit()
        yield db


def test_synth_bundles_validate(bundle_dir):
    """合成夹具本身必须过 schema——否则后面所有断言都在测错误的前提。"""
    for p in sorted(bundle_dir.glob("*.json")):
        kind = validate_bundle(json.loads(p.read_text(encoding="utf-8")))
        assert kind in ("catalog", "question")


def test_seed_dir_is_empty_of_bundles():
    """`seed/` 不得再含任何 bundle。

    **这是反向守卫，不是形状检查。** 仓库不再分发教材纲与样例题，用户
    用自己的资料建纲。谁往 `seed/` 里放回一份教材内容（不管是真实教材
    还是从别处导出的纲），这个测试就会失败——它是阻止同类内容再次
    混进仓库的唯一自动防线。
    """
    stray = sorted(SEED_DIR.glob("*.json")) if SEED_DIR.exists() else []
    assert not stray, (
        "seed/ 下不该再有 bundle：" + "、".join(p.name for p in stray)
        + "。教材纲与样例题不再随仓库分发，请改用 fixtures/synth.py 合成测试数据。")
    assert not SEED_DIR.exists() or SEED_DIR.is_dir()


def test_synth_dirs_hold_no_real_textbook_content():
    """合成夹具里不得出现真实教材/出版社标识。

    防的是「为了省事把真实数据复制回来」这种退化。判据取自 CI 的
    「内容守卫」job——两边必须一致，否则会出现「本地测试过了、CI 拦下」
    或者更糟的「CI 放了、本地也没报」。这里与 CI 那条一样按全文比对。
    """
    banned = ("人教版", "统编版", "部编版", "北师大版", "苏教版", "沪教版")
    path = Path(__file__).resolve().parent / "fixtures" / "synth.py"
    text = path.read_text(encoding="utf-8")
    for word in banned:
        assert word not in text, (
            f"fixtures/synth.py 里出现了真实出版社标识「{word}」。"
            "CI 的内容守卫会因此失败。合成夹具必须使用虚构名称"
            "（示例版 / 示例知识点-N）。")


def _count_in_book(db, book_id: int) -> int:
    """某份文档里的题目数（去重后的题目条数）。题目不直接挂 book，需经来源表统计。"""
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

    assert len(textbooks) == len(synth.all_catalogs())
    assert len(papers) == len(synth.all_papers())

    grades = {(b.subject, b.grade) for b in textbooks}
    assert {("数学", 1), ("数学", 7), ("数学", 8), ("数学", 9)} <= grades
    assert ("语文", 1) in grades

    math = seeded.scalar(select(Book).where(
        Book.title == "示例卷·数学一年级上"))
    chinese = seeded.scalar(select(Book).where(
        Book.title == "示例卷·语文一年级上"))
    assert math and chinese

    math_sources = _source_count_in_book(seeded, math.id)
    math_questions = _count_in_book(seeded, math.id)
    assert math_sources == synth.MATH_SOURCE_TOTAL, \
        f"数学卷应有 {synth.MATH_SOURCE_TOTAL} 条来源，实际 {math_sources}"
    assert math_questions == synth.MATH_QUESTION_TOTAL, \
        f"数学卷应有 {synth.MATH_QUESTION_TOTAL} 道题，实际 {math_questions}"
    assert math_sources - math_questions == synth.MATH_DUP_COUNT - 1

    chinese_sources = _source_count_in_book(seeded, chinese.id)
    chinese_questions = _count_in_book(seeded, chinese.id)
    assert chinese_sources == synth.CHINESE_TOTAL
    assert chinese_questions == synth.CHINESE_TOTAL


def test_scope_classification(seeded):
    """对纲校验：纲内题 ok；显式提优 extension；纲缺失才 pending。

    拆成两列后「提优」是**人工决定**，落在 `scope_override='extend'`，
    而 `scope_computed` 记自动结论（通常是 ok）。有效状态由
    `scope.effective_scope()` 合成——与各接口返回的 `scope_status` 一致。
    """
    from app.services import scope as scope_svc

    rows = seeded.scalars(select(Question)).all()
    statuses = {scope_svc.effective_scope(
        q.scope_computed, q.scope_override, q.scope_status)[0] for q in rows}
    assert "ok" in statuses
    assert "extension" in statuses
    assert "pending" not in statuses

    ext = [q for q in rows
           if scope_svc.effective_scope(
               q.scope_computed, q.scope_override, q.scope_status)[0]
           == "extension"]
    assert len(ext) == 3, f"应有 3 道显式提优题，实际 {len(ext)}"
    assert all(q.unit_id is not None for q in ext), "提优题也要有归属单元"
    assert all(q.scope_override == "extend" for q in ext), (
        "提优应记在人工决定列，否则下一次自动重判会覆盖它")


def test_generate_math_paper(seeded):
    """组卷按四类配额抽题。

    合成卷里的原始题型是 `口算`（raw_q_type），入库时已折叠为四类：
    口算→填空。所以这里按四类下单，断言也按四类核。原始写法留在
    `content.raw_q_type`。
    """
    textbook = seeded.scalar(select(Book).where(
        Book.title == synth.PRIMARY_MATH_TITLE))
    assert textbook is not None

    units = paper_builder.resolve_units(
        scope_svc.session_units(textbook),
        PaperGenerate(textbook_id=textbook.id, unit_from=1, unit_to=1))
    avail = paper_builder.pool_stats(seeded, textbook, [u.id for u in units])
    counts = {"填空题": min(8, avail.get("填空题", 0)),
              "解答题": min(3, avail.get("解答题", 0))}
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
    assert set(types) <= {"单选题", "多选题", "填空题", "解答题"}, \
        "卷面上不应出现四种之外的题型"
    assert sum(it.score for it in paper.items) == 100
    stems = [it.snapshot["stem"] for it in paper.items]
    assert len(stems) == len(set(stems)), "同一张卷不应出现重复题干"


def test_generate_chinese_paper_with_extension(seeded):
    """语文卷：单选→单选题，填空→填空题；勾不勾提优都要能出卷。"""
    textbook = seeded.scalar(select(Book).where(
        Book.title == synth.PRIMARY_CHINESE_TITLE))
    counts = {"单选题": 6, "填空题": 10}
    paper = paper_builder.generate_paper(seeded, PaperGenerate(
        textbook_id=textbook.id, unit_from=1, unit_to=2,
        counts=counts, total_score=100, duration_minutes=60, seed=3,
        include_extension=True,
    ))
    seeded.commit()
    assert len(paper.items) == synth.CHINESE_TOTAL
    assert sum(it.score for it in paper.items) == 100

    paper2 = paper_builder.generate_paper(seeded, PaperGenerate(
        textbook_id=textbook.id, unit_from=1, unit_to=2,
        counts=counts, total_score=100, duration_minutes=60, seed=3,
        include_extension=False,
    ))
    assert len(paper2.items) == 16
    ext_ids = {q.id for q in seeded.scalars(
        select(Question).where(Question.scope_override == "extend")).all()}
    assert ext_ids, "种子数据里应有提优题"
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


def test_reimport_is_idempotent(seeded, bundle_dir):
    """重复导入同一 bundle 不应产生重复题。"""
    target = None
    for p in sorted(bundle_dir.glob("*.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        if data.get("book", {}).get("title") == "示例卷·数学一年级上":
            target = p
            break
    assert target is not None, "没找到数学合成卷"

    before = seeded.scalar(select(func.count()).select_from(Question))
    import_bundle_file(seeded, target)
    seeded.commit()
    after = seeded.scalar(select(func.count()).select_from(Question))
    assert before == after


def test_catalogs_cover_whole_junior_math(seeded):
    """初中数学纲：章号跨学期连续（1~30），不能出现断号。

    对纲校验依赖单元存在；断号会让某一学期的题全部落到 pending。
    """
    chapters = []
    for b in seeded.scalars(select(Book).where(
            Book.role == "textbook", Book.subject == "数学",
            Book.grade >= 7)).all():
        chapters.extend(u.seq for u in b.units)
    chapters.sort()
    assert chapters == list(range(1, 31)), \
        f"初中数学章号应为 1~30 连续，实际 {chapters}"


def test_knowledge_point_names_are_unique_per_book(seeded):
    """初中数学纲里知识点名不得重复。

    导入端 build_kp_index 以「先出现的单元为准」（setdefault），重名会让
    题目被静默归到靠前的单元。小学纲的螺旋编排（同名知识点在不同单元
    复用）属于有意设计，故此处只约束初中纲。
    """
    for b in seeded.scalars(select(Book).where(
            Book.role == "textbook", Book.subject == "数学",
            Book.grade >= 7)).all():
        names: list[str] = []
        for u in b.units:
            names.extend(u.knowledge_points or [])
        dup = {n for n in names if names.count(n) > 1}
        assert not dup, f"{b.title} 有重复知识点：{sorted(dup)}"


def test_synth_fixture_matches_declared_structure():
    """合成夹具的自检：章号连续、知识点不重、题型合法。

    夹具本身出错会让上面所有断言失去意义，所以先钉住夹具的形状。
    """
    catalogs = synth.junior_math_catalogs()
    seqs = [u["seq"] for c in catalogs for u in c["units"]]
    assert sorted(seqs) == list(range(1, 31))

    for bundle in synth.all_papers():
        for q in bundle["questions"]:
            assert q["knowledge_points"], "每道题都要有知识点"
            assert q["q_type"] in ("单选题", "多选题", "填空题", "解答题")
            if q["q_type"] in ("单选题", "多选题"):
                assert len(q.get("options") or []) >= 2
