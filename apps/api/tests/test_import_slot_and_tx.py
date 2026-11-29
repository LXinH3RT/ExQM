"""重导的槽位/事务/答案一致性回归。

这一批缺陷的共同点：**都不报错**。题号没同步、答案填错槽位、
图片成孤儿、页索引翻倍——每一步都返回成功，错误在几周后才以
「答案对不上」「图库里多出一堆没人认识的文件」的形式浮现。
所以这些用例断言的全是「库里的最终状态」，不是「接口返回 200」。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-import-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.config import LIBRARY_DIR  # noqa: E402
from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.models import (  # noqa: E402
    PageAsset,
    Question,
    QuestionSource,
    ReviewQueue,
)
from app.services.answers import apply_answer_to_source, derive_answer  # noqa: E402
from app.services.bundle_import import import_bundle  # noqa: E402

PNG_A = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
         "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
PNG_B = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
         "AAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


def _textbook(**extra) -> dict:
    unit = {"seq": 13, "name": "三角形", "knowledge_points": ["三角形的概念"]}
    unit.update(extra)
    return {
        "schema_version": 1,
        "book": {"role": "textbook", "subject": "数学", "grade": 8, "semester": "上册",
                 "publisher": "人教版", "edition_year": 2025,
                 "title": "回归纲", "source_file": "gk.pdf"},
        "units": [unit],
    }


def _paper(questions, title="回归卷", source_file="p.pdf") -> dict:
    return {
        "schema_version": 1,
        "book": {"role": "paper", "subject": "数学", "grade": 8, "semester": "上册",
                 "publisher": "人教版", "edition_year": 2025,
                 "title": title, "source_file": source_file},
        "questions": questions,
    }


def _q(stem, qno, seq, **kw) -> dict:
    d = {"stem": stem, "q_type": "填空题", "difficulty": 3,
         "knowledge_points": ["三角形的概念"],
         "question_no": qno, "seq_in_batch": seq}
    d.update(kw)
    return d


def _nos() -> list[str]:
    with SessionLocal() as db:
        return [s.question_no for s in db.scalars(
            select(QuestionSource).order_by(QuestionSource.seq_in_batch)).all()]


def _files() -> set[Path]:
    return {p for p in LIBRARY_DIR.rglob("*") if p.is_file()} if LIBRARY_DIR.exists() else set()


# ---------------------------------------------------------------- 题号同步

ORIG_STEM = "某同学要计算三角形的面积，他先量出底边长与对应的高，再代入公式求解。"
EDIT_STEM = "某同学要计算三角形的面积，他先量出底边长与对应的高，再代入公式求结果。"


def test_revision_branch_syncs_question_no():
    """内容小改走 REVISION 时，题号修正也必须落库。

    REVISION 的判据是「题干相似度高、身份字段变了」，它只改内容。
    早先它不改题号，于是「把第 5 题的题号订正为 5-1、顺手改了错字」
    这一次重导之后，来源行还写着 5——补答案时按题号 `5` 匹配，
    答案就填到了原本占 5 号的另一道题上。
    """
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q(ORIG_STEM, "5", 1)]))
        db.commit()

    assert _nos() == ["5"]

    with SessionLocal() as db:
        r = import_bundle(db, _paper([_q(EDIT_STEM, "5-1", 1)]))
        db.commit()

    assert r["questions_updated"] == 1, "应当判为内容修订"
    assert _nos() == ["5-1"], "题号修正必须写回来源行"


def test_idempotent_branch_syncs_question_no():
    """完全幂等的重导，题号变了也要同步。"""
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q("内容完全不变的题干", "7", 1)]))
        db.commit()

    with SessionLocal() as db:
        import_bundle(db, _paper([_q("内容完全不变的题干", "7-1", 1)]))
        db.commit()

    assert _nos() == ["7-1"]


def test_slot_swap_does_not_violate_unique_index():
    """两题题号互换（1↔2）不能撞 uq_source_slot。

    改题号要先把旧槽位让出来再写新值；直接赋值的话，
    「1→2」在 2 还被占着时就会撞部分唯一索引。
    """
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q("互换测试甲题干", "1", 1),
                                  _q("互换测试乙题干", "2", 2)]))
        db.commit()

    with SessionLocal() as db:
        import_bundle(db, _paper([_q("互换测试甲题干", "2", 1),
                                  _q("互换测试乙题干", "1", 2)]))
        db.commit()

    assert sorted(_nos()) == ["1", "2"]


# ---------------------------------------------------------------- 对齐快照

def test_seq_align_uses_snapshot_not_live_count():
    """导入循环中途插入新题，不能让后续题目的按位置对齐失效。

    断言的是「第 3 题仍然按 seq 对齐到旧行并把题号改成 3-1」。
    用实时 COUNT 时，第 2 题插入新题使总数从 3 变 4，
    第 3 题的对齐条件静默不成立，题号就停在旧的 3。
    """
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q("旧题一题干内容", "1", 1),
                                  _q("旧题二题干内容", "2", 2),
                                  _q("旧题三题干内容", "3", 3)]))
        db.commit()

    with SessionLocal() as db:
        import_bundle(db, _paper([
            _q("旧题一题干内容", "1", 1),
            _q("被换掉的全新内容，与旧题二无关。", "2", 2),
            _q("旧题三题干内容稍作修改。", "3-1", 3),
        ]))
        db.commit()

    assert "3-1" in _nos(), "第 3 题应按 seq 对齐并同步题号"


# ---------------------------------------------------------------- 事务隔离

TARGET = "计算三角形的面积并说明原因。"
SIMILAR = "计算三角形的面积并说明理由。"
UNRELATED = "完全无关的另一道题，讨论四边形周长。"


def _seed_hash_conflict():
    """造出「乙卷某题改成甲卷已有内容」的局面。"""
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q(TARGET, "1", 1)], "甲卷", "jia.pdf"))
        import_bundle(db, _paper([_q(SIMILAR, "1", 1), _q(UNRELATED, "2", 2)],
                                 "乙卷", "yi.pdf"))
        db.commit()


def test_hash_conflict_does_not_abort_batch():
    """单题撞唯一约束只影响这一题，其余题照常导入。

    没有 SAVEPOINT 时，重新导入会因 IntegrityError 让整个事务作废，
    同一批里本来正常的题也全部丢失，而调用方看到的只是一个 500。
    """
    _seed_hash_conflict()

    with SessionLocal() as db:
        r = import_bundle(db, _paper([_q(TARGET, "1", 1), _q(UNRELATED, "2", 2)],
                                     "乙卷", "yi.pdf"))
        db.commit()      # 不应抛异常

    assert r["questions_to_review"] == 1, r
    assert any("重复" in w for w in r["warnings"]), r["warnings"]

    with SessionLocal() as db:
        kinds = [x.kind for x in db.scalars(select(ReviewQueue)).all()]
    assert "import_conflict" in kinds, "冲突必须进待复核，不能静默丢弃"


def test_hash_conflict_does_not_duplicate_question():
    """冲突处理不能凭空多出一道题。"""
    _seed_hash_conflict()

    with SessionLocal() as db:
        before = len(db.scalars(select(Question)).all())

    with SessionLocal() as db:
        import_bundle(db, _paper([_q(TARGET, "1", 1), _q(UNRELATED, "2", 2)],
                                 "乙卷", "yi.pdf"))
        db.commit()
        after = len(db.scalars(select(Question)).all())

    assert after == before, f"{before} -> {after}"


def test_failed_import_leaves_no_orphan_images():
    """一题失败时不能把它已写盘的图片留成孤儿。

    数据库能回滚，磁盘不能。写盘发生在 SAVEPOINT 之内，所以回滚后必须
    显式删掉本次新建的文件——否则页面报错、库里干净，但 data/library
    里躺着一个没人引用的文件，还会通过 /api/images 暴露出来。

    构造要点：让**带图的那道题自己**失败。若把图片放在前面的题、让它
    成功后由后面的题失败，前面的题会正常提交，图片本来就该留下——
    那不是孤儿。（带图的题会因 is_risky 走 HIGH_RISK 分支而不写盘，
    所以这里用 SLOT_SYNC 路径带图，它会真的写。）
    """
    before = _files()

    with SessionLocal() as db:
        import_bundle(db, _textbook())
        # 先占住 TARGET 的哈希
        import_bundle(db, _paper([_q(TARGET, "1", 1)], "甲卷", "jia.pdf"))
        # 乙卷这一题内容 = SIMILAR，带一张新图
        import_bundle(db, _paper([_q(SIMILAR, "1", 1, images=[{"data_url": PNG_A}])],
                                 "乙卷", "yi.pdf"))
        db.commit()

    mid = _files()
    assert mid - before, "前置条件：第一次导入应已落盘一张图"

    # 重导乙卷：同一题同时「换图」和「把内容改成撞哈希的 TARGET」。
    # 图片会先写盘，随后哈希冲突让 savepoint 回滚 → 新图必须被清掉。
    with SessionLocal() as db:
        import_bundle(db, _paper([_q(TARGET, "1", 1, images=[{"data_url": PNG_B}])],
                                 "乙卷", "yi.pdf"))
        db.commit()

    after = _files()
    with SessionLocal() as db:
        referenced = set()
        for q in db.scalars(select(Question)).all():
            for img in (q.images or []):
                if isinstance(img, dict) and img.get("path"):
                    referenced.add((LIBRARY_DIR / img["path"]).resolve())

    orphans = {p for p in after - before if p.resolve() not in referenced}
    assert not orphans, f"留下了孤儿图片：{[p.name for p in orphans]}"


# ---------------------------------------------------------------- 答案一致性

def test_answer_matcher_ignores_unbound_sources():
    """答案匹配不能命中已废弃（unbound=1）的来源行。

    废弃行的题号不再代表这道题在这个文档里的位置，
    拿它去回填答案就是错配。
    """
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q("答案匹配用题干", "1", 1)]))
        db.commit()

    with SessionLocal() as db:
        live = db.scalar(select(QuestionSource))
        dead = QuestionSource(
            question_id=live.question_id, batch_id=live.batch_id,
            question_no="1", seq_in_batch=99, doc_date=live.doc_date,
            answer="废弃答案", answer_status="present", unbound=1)
        db.add(dead)
        db.commit()
        batch_id, live_id = live.batch_id, live.id

    from app.services import answer_matcher

    with SessionLocal() as db:
        items = answer_matcher.parse_answer_text("1. 正确的新答案")
        res = answer_matcher.match_answers(db, items, batch_id=batch_id)

    cand = res[0].candidates[0]
    assert cand.source_id == live_id, "应命中有效行，而不是废弃行"


def test_derive_answer_status_matches_answer_source():
    """答案与它的可信度必须来自同一条来源行。

    早先答案取「期次最新」，状态取「全部来源的并集」，于是会展示
    一段 2026 年的 AI 草稿、同时标着 present（因为另一条旧行是 present）。
    用户看到未核对的草稿却被告知它已确认。
    """
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q("状态一致性题干", "1", 1)]))
        db.commit()

    with SessionLocal() as db:
        src = db.scalar(select(QuestionSource))
        qid = src.question_id
        src.answer, src.answer_status = "旧答案", "present"
        src.doc_date = "2025-01-01"
        db.add(QuestionSource(
            question_id=qid, batch_id=src.batch_id, question_no="1b",
            seq_in_batch=2, doc_date="2026-01-01",
            answer="AI草稿答案", answer_status="ai_draft", unbound=0))
        db.commit()

    with SessionLocal() as db:
        question = db.get(Question, qid)
        derive_answer(db, question)
        db.commit()
        assert question.answer == "AI草稿答案"
        assert question.answer_status == "ai_draft", \
            "状态必须跟随提供答案的那条来源行"


def test_derive_answer_ignores_unbound_answers():
    """废弃行里的答案不能成为派生来源。"""
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q("废弃答案派生题干", "1", 1)]))
        db.commit()

    with SessionLocal() as db:
        src = db.scalar(select(QuestionSource))
        qid = src.question_id
        src.answer, src.answer_status, src.unbound = "作废的答案", "present", 1
        db.commit()

    with SessionLocal() as db:
        question = db.get(Question, qid)
        derive_answer(db, question)
        db.commit()
        assert question.answer == "", "废弃行的答案不应被采用"
        assert question.answer_status == "missing"


def test_answer_status_only_update_is_effective():
    """只改 answer_status 必须真的写进去。

    用户可能只把一段 AI 草稿标成已确认。早先状态只在「新答案非空」时
    才写，于是这种请求返回成功、库里毫无变化。
    """
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q("只改状态用的题干", "1", 1)]))
        db.commit()

    with SessionLocal() as db:
        src = db.scalar(select(QuestionSource))
        assert (src.answer or "") == "", "前置条件：答案为空的来源行"

        changed = apply_answer_to_source(db, src, src.answer or "", None, "ai_draft")
        db.commit()

        assert changed is True
        assert src.answer_status == "ai_draft"


def test_answer_status_update_keeps_existing_answer():
    """只改状态时不能把已有答案抹掉。"""
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q("保住答案的题干", "1", 1)]))
        db.commit()

    with SessionLocal() as db:
        src = db.scalar(select(QuestionSource))
        src.answer, src.answer_status = "既有答案", "present"
        db.commit()

    with SessionLocal() as db:
        src = db.scalar(select(QuestionSource))
        apply_answer_to_source(db, src, "", None, "ai_draft")
        db.commit()
        assert src.answer == "既有答案", "空答案不覆盖旧答案"
        assert src.answer_status == "ai_draft"


def test_empty_answer_does_not_wipe_existing():
    """重导空白卷不能抹掉已补的答案（原有核心行为，别被上面的改动破坏）。

    注意要调用 derive_answer 才能把来源行的答案同步到题目上——
    直接改 source.answer 只动了来源行，题目上的派生字段还没更新。
    """
    with SessionLocal() as db:
        import_bundle(db, _textbook())
        import_bundle(db, _paper([_q("答案保护题干", "1", 1)]))
        db.commit()

    with SessionLocal() as db:
        src = db.scalar(select(QuestionSource))
        src.answer, src.answer_status = "已经补好的答案", "present"
        derive_answer(db, src.question)
        db.commit()

    with SessionLocal() as db:
        import_bundle(db, _paper([_q("答案保护题干", "1", 1)]))   # 重导，答案为空
        db.commit()

    with SessionLocal() as db:
        q = db.scalar(select(Question))
        assert q.answer == "已经补好的答案"


# ---------------------------------------------------------------- 页索引

def test_catalog_reimport_does_not_duplicate_pages():
    """纲重导时扫描页索引必须去重。

    units 与 lessons 都做了 upsert，唯独 pages 之前是无条件 add：
    重导一次多一份，页列表在界面上重复出现，
    「这本书有几页」这类统计翻倍，但没有任何报错。
    """
    cat = _textbook(pages=[
        {"page_no": 1, "kind": "scan", "path": "scans/p1.png"},
        {"page_no": 2, "kind": "scan", "path": "scans/p2.png"},
    ])
    with SessionLocal() as db:
        import_bundle(db, cat)
        db.commit()

    with SessionLocal() as db:
        import_bundle(db, cat)
        db.commit()

    with SessionLocal() as db:
        assets = db.scalars(select(PageAsset).order_by(PageAsset.page_no)).all()
        assert len(assets) == 2, f"重导后应有 2 页，实际 {len(assets)}"
        assert [a.path for a in assets] == ["scans/p1.png", "scans/p2.png"]


def test_catalog_reimport_removes_stale_pages():
    """纲是「当前状态」的完整描述：本次没给的页要删掉。"""
    full = _textbook(pages=[
        {"page_no": 1, "path": "scans/p1.png"},
        {"page_no": 2, "path": "scans/p2.png"},
    ])
    trimmed = _textbook(pages=[{"page_no": 1, "path": "scans/p1.png"}])

    with SessionLocal() as db:
        import_bundle(db, full)
        db.commit()

    with SessionLocal() as db:
        import_bundle(db, trimmed)
        db.commit()

    with SessionLocal() as db:
        assets = db.scalars(select(PageAsset)).all()
        assert len(assets) == 1
        assert assets[0].path == "scans/p1.png"
