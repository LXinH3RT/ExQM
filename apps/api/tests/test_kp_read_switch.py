"""对纲标尺读关系表，关系表为空时回退 JSON 列。

## 为什么现在可以切换到关系表

前三步做完之后条件才成立：

1. v15 迁移回填存量（真实库：185 个知识点、`unit_kp` 185 行）；
2. 导入 / PATCH / 单元纲编辑**四条写入路径都双写**；
3. 真实库实测 `unit_kp` 与 JSON 列**完全一致**，0 处差异；
4. 切换后 99 道已确认题的判定与库内 `computed` **0 处差异**。

没有第 2、3 步就切换，新导入的数据会全部判成「超纲」——因为关系表里
没有它。那是一个只在用户下次导入时才发作的缺陷。

## 为什么保留 JSON 列兜底

万一有绕过双写的写入路径（第三方脚本直接改库、回滚到旧版本后写的），
关系表会是空的。此时用旧的 JSON 列至少不会立刻判错。

**只在关系表为空时回退**，不合并：合并会让「在关系表里删掉某知识点」
永远不生效——删了还会从 JSON 列冒出来。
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

from app.models import Book, Question, Unit, UnitKP  # noqa: E402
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
                knowledge_points=["一元二次方程的解法"])
    session.add(unit)
    session.flush()

    q = Question(stem="题", q_type="解答题", difficulty=3,
                 knowledge_points=["一元二次方程的解法"], scope_status="ok",
                 scope_computed="ok", status="confirmed", subject="数学",
                 grade=9, semester="上册", content_hash="h1", unit_id=unit.id)
    session.add(q)
    session.commit()
    ids = {"textbook": tb.id, "unit": unit.id, "question": q.id}
    session.close()

    yield factory, ids


def test_reads_from_relation_table(env):
    """关系表有内容时，标尺表用它。

    这里故意**清空 JSON 列**：若标尺表还读 JSON，索引会变空，
    对纲就会把题判成超纲——症状与「关系表没回填」一样。
    """
    factory, ids = env
    session = factory()
    unit = session.get(Unit, ids["unit"])
    scope_svc.sync_unit_kp(session, unit)
    unit.knowledge_points = []
    session.commit()

    textbook = session.get(Book, ids["textbook"])
    index = scope_svc.build_kp_index(textbook)
    session.close()

    assert "一元二次方程的解法" in index, (
        f"关系表有内容却没读到：{list(index)}")


def test_falls_back_to_json_when_links_empty(env):
    """关系表为空时回退 JSON 列——保护绕过双写的写入路径。"""
    factory, ids = env
    session = factory()
    unit = session.get(Unit, ids["unit"])
    session.query(UnitKP).filter(UnitKP.unit_id == unit.id).delete()
    session.commit()

    textbook = session.get(Book, ids["textbook"])
    index = scope_svc.build_kp_index(textbook)
    session.close()

    assert "一元二次方程的解法" in index, "关系表为空时没有回退到 JSON 列"


def test_removed_from_links_takes_effect(env):
    r"""在关系表里删掉的知识点必须真的消失，不能从 JSON 列冒回来。

    这检测的是「二选一」而非「合并」：合并实现下，删掉关系表那条之后
    JSON 列还在，索引里就仍然有它，于是「删掉的知识点仍被判在纲内」。
    """
    factory, ids = env
    session = factory()
    unit = session.get(Unit, ids["unit"])
    scope_svc.sync_unit_kp(session, unit)
    session.commit()

    session.query(UnitKP).filter(UnitKP.unit_id == unit.id).delete()
    session.add(UnitKP(unit_id=unit.id, kp_id=_make_kp(session, "另一个考点")))
    session.commit()

    textbook = session.get(Book, ids["textbook"])
    index = scope_svc.build_kp_index(textbook)
    session.close()

    assert "另一个考点" in index
    assert "一元二次方程的解法" not in index, (
        "关系表里已删掉，却从 JSON 列冒回来了——说明是合并而非二选一")


def _make_kp(session, name: str) -> int:
    """建一个知识点行并返回 id。"""
    from app.models import KPDef

    kp = session.query(KPDef).filter(KPDef.name == name).first()
    if kp is None:
        kp = KPDef(name=name)
        session.add(kp)
        session.flush()
    return kp.id


def test_judgment_unchanged_after_switch(env):
    """切换读源后，判定结果必须与库内 `computed` 一致。"""
    factory, ids = env
    session = factory()
    unit = session.get(Unit, ids["unit"])
    scope_svc.sync_unit_kp(session, unit)
    session.commit()

    textbook = session.get(Book, ids["textbook"])
    index = scope_svc.build_kp_index(textbook)
    q = session.get(Question, ids["question"])

    detail = scope_svc.classify_detail(
        q.knowledge_points, index, grade=q.grade, semester=q.semester)
    session.close()

    assert detail["status"] == "ok", detail


def test_unknown_kp_still_suspect(env):
    """纲外的知识点仍要判超纲——切换读源不能让判定变宽。"""
    factory, ids = env
    session = factory()
    unit = session.get(Unit, ids["unit"])
    scope_svc.sync_unit_kp(session, unit)
    session.commit()

    textbook = session.get(Book, ids["textbook"])
    index = scope_svc.build_kp_index(textbook)

    detail = scope_svc.classify_detail(
        ["完全陌生的考点"], index, grade=9, semester="上册")
    session.close()

    assert detail["status"] == "suspect", detail
    assert "完全陌生的考点" in detail["unmatched"]
