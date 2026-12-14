"""知识点双写：JSON 列与关系表必须同步。

## 为什么是「同步」而不是「只增不减」

关系表有 `source` 列区分 `import` 与 `manual`。人工标注的那条**不该被
一次重导入抹掉**，但导入带来的那些应当如实反映当前 JSON 列：

- JSON 列里的名字 → 保障 `kp_def` 有行、关联表有链接；
- `source='import'` 且已不在 JSON 列里的 → 删除；
- `source='manual'` 一律保留，即使 JSON 列里没有它。

最后一条很重要：人工补的考点往往是「这题其实也考这个」，而 JSON 列来自
拆解端、会被重导入覆盖。保留人工那条才不会让人白干。

## 为什么需要双写这一步

迁移只回填了迁移那一刻的数据。此后任何写入若只改 JSON 列，关系表就会
落后——而下一步「只读关系表」会因此丢掉所有新数据。

双写是那一步的前提，所以这一轮的测试重点不是「关系表能用」，而是
**每条写入路径都同时写了两边**。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "apps" / "api" / "tests"))

from conftest import build_migrated_db  # noqa: E402

from app.models import (  # noqa: E402
    Book, KPDef, Question, QuestionKP, Unit, UnitKP,
)
from app.services import scope as scope_svc  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}",
                           connect_args={"check_same_thread": False})
    build_migrated_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    session = factory()
    tb = Book(title="九上", subject="数学", grade=9, semester="上册",
              role="textbook", publisher="人教版", edition_year=2024)
    session.add(tb)
    session.flush()
    unit = Unit(book_id=tb.id, seq=25, name="一元二次方程",
                knowledge_points=["椭圆的标准方程"])
    session.add(unit)
    session.flush()
    q = Question(stem="题", q_type="单选题", difficulty=3,
                 knowledge_points=["椭圆的标准方程"], scope_status="ok",
                 scope_computed="ok", status="present", subject="数学",
                 grade=9, semester="上册", content_hash="h1", unit_id=unit.id,
                 options=["A", "B"])
    session.add(q)
    session.commit()
    ids = {"unit": unit.id, "question": q.id}
    session.close()

    yield factory, ids


def test_create_question_creates_links(env):
    """新题写入时关系表要跟着建。"""
    factory, ids = env
    session = factory()
    q = Question(stem="新题", q_type="解答题", difficulty=3,
                 knowledge_points=["积的乘方"], scope_status="ok",
                 scope_computed="ok", status="present", subject="数学",
                 grade=9, semester="上册", content_hash="new1",
                 unit_id=ids["unit"])
    session.add(q)
    session.flush()
    added = scope_svc.sync_question_kp(session, q)
    session.commit()

    links = session.query(QuestionKP).filter(
        QuestionKP.question_id == q.id).all()
    session.close()

    assert added == 1
    assert len(links) == 1, f"应建 1 条关联，实际 {len(links)}"


def test_edit_kp_adds_and_removes(env):
    """改知识点时，新增的加进来、去掉的（import 来源）删掉。"""
    factory, ids = env
    session = factory()
    q = session.get(Question, ids["question"])
    scope_svc.sync_question_kp(session, q)
    session.commit()

    q.knowledge_points = ["积的乘方", "同底数幂的乘法"]
    scope_svc.sync_question_kp(session, q)
    session.commit()

    names = sorted(r.kp.name for r in session.query(QuestionKP).filter(
        QuestionKP.question_id == q.id).all())
    session.close()

    assert names == ["同底数幂的乘法", "积的乘方"], names


def test_manual_link_survives_reexport(env):
    r"""人工补的关联不能被重导入抹掉。

    这是 `source` 列存在的理由：JSON 列来自拆解端、会被覆盖，
    而人工标注表达的是「这题其实也考这个」。
    """
    factory, ids = env
    session = factory()
    q = session.get(Question, ids["question"])
    scope_svc.sync_question_kp(session, q)
    session.commit()

    manual_kp = KPDef(name="人工补的考点")
    session.add(manual_kp)
    session.flush()
    session.add(QuestionKP(question_id=q.id, kp_id=manual_kp.id,
                           source="manual"))
    session.commit()

    q.knowledge_points = ["完全不同的知识点"]
    scope_svc.sync_question_kp(session, q)
    session.commit()

    still = session.query(QuestionKP).filter(
        QuestionKP.question_id == q.id,
        QuestionKP.kp_id == manual_kp.id).count()
    session.close()

    assert still == 1, "人工关联被自动同步删掉了"


def test_import_sourced_link_removed(env):
    """`import` 来源的关联在知识点去掉后要删——否则关系表越积越多。"""
    factory, ids = env
    session = factory()
    q = session.get(Question, ids["question"])
    scope_svc.sync_question_kp(session, q)
    session.commit()

    q.knowledge_points = []
    scope_svc.sync_question_kp(session, q)
    session.commit()

    left = session.query(QuestionKP).filter(
        QuestionKP.question_id == q.id).count()
    session.close()

    assert left == 0, f"应当全部清掉，还剩 {left} 条"


def test_unit_kp_sync(env):
    """单元纲改动要同步进 `unit_kp`，且 `seq` 反映顺序。"""
    factory, ids = env
    session = factory()
    unit = session.get(Unit, ids["unit"])
    scope_svc.sync_unit_kp(session, unit)
    session.commit()

    unit.knowledge_points = ["乙考点", "甲考点"]
    scope_svc.sync_unit_kp(session, unit)
    session.commit()

    rows = session.query(UnitKP).filter(
        UnitKP.unit_id == unit.id).order_by(UnitKP.seq).all()
    names = [r.kp.name for r in rows]
    session.close()

    assert names == ["乙考点", "甲考点"], names


def test_shared_kp_not_duplicated(env):
    r"""两个单元用同一个知识点时，`kp_def` 只有一行。

    这是升级的核心收益：JSON 数组时代两册各存一份字符串，
    改一处另一处不知道。
    """
    factory, ids = env
    session = factory()
    unit = session.get(Unit, ids["unit"])
    scope_svc.sync_unit_kp(session, unit)
    session.commit()

    unit2 = Unit(book_id=unit.book_id, seq=26, name="第二章",
                 knowledge_points=["椭圆的标准方程"])
    session.add(unit2)
    session.flush()
    scope_svc.sync_unit_kp(session, unit2)
    session.commit()

    defs = session.query(KPDef).filter(
        KPDef.name == "椭圆的标准方程").count()
    links = session.query(UnitKP).filter(
        UnitKP.kp_id == session.query(KPDef).filter(
            KPDef.name == "椭圆的标准方程").first().id).count()
    session.close()

    assert defs == 1, f"同名知识点建了 {defs} 行"
    assert links == 2, f"两个单元应共用同一 kp_id，关联 {links} 条"


def test_sync_is_idempotent(env):
    """重复同步不产生重复行。"""
    factory, ids = env
    session = factory()
    q = session.get(Question, ids["question"])
    scope_svc.sync_question_kp(session, q)
    session.commit()
    first = session.query(QuestionKP).filter(
        QuestionKP.question_id == q.id).count()

    scope_svc.sync_question_kp(session, q)
    session.commit()
    second = session.query(QuestionKP).filter(
        QuestionKP.question_id == q.id).count()
    session.close()

    assert first == second == 1
