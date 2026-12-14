"""难度落库：`difficulty_auto` 列、批量重算、人工校准记录。

## 对应的问题

Step 1+2（`test_difficulty_features.py`）只证明「能算」。这一组钉住
「算完能存、存了不覆盖人工值、改了难度能留下校准样本」。

关键约束：**`difficulty` 是给人看的最终值，不能被自动分覆盖**。自动分只
写 `difficulty_auto`，两者并存才能对比。
"""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.db import get_db  # noqa: E402
from app.main import app  # noqa: E402
from conftest import build_migrated_db  # noqa: E402
from app.models import (  # noqa: E402
    Book, DifficultyLabel, Question, Setting, Unit,
)
from app.services import difficulty as diff  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}",
                           connect_args={"check_same_thread": False})
    build_migrated_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    session = factory()
    book = Book(title="数学", subject="数学", grade=9, semester="上册",
                role="textbook", publisher="人教版", edition_year=2013)
    session.add(book)
    session.flush()
    session.add(Unit(book_id=book.id, seq=1, name="单元",
                     knowledge_points=["一元二次方程"]))
    ids = []
    for i, (stem, qtype) in enumerate([
        ("求 $x$ 的值", "单选题"),
        ("求证：$a=b$，并探究最值", "解答题"),
        ("计算 $2+3$", "填空题"),
        ("已知如图，$AB=CD$，求角", "单选题"),
        ("证明 $x^2 \\geq 0$", "解答题"),
    ]):
        q = Question(stem=stem, q_type=qtype, difficulty=3,
                     knowledge_points=["一元二次方程"],
                     scope_status="ok", status="present", subject="数学",
                     grade=9, semester="上册", content_hash=f"h{i}",
                     options=["A. 1", "B. 2", "C. 3"] if qtype == "单选题" else None)
        session.add(q)
        session.flush()
        ids.append(q.id)
    session.commit()
    session.close()

    yield TestClient(app), factory, ids

    app.dependency_overrides.clear()


def test_recompute_writes_auto_but_not_manual(env):
    """重算只写 `difficulty_auto`，**不动** `difficulty`。

    这是本条最重要的约束：人工/拆解端给的值一旦被覆盖就找不回来。
    """
    http, factory, ids = env
    session = factory()
    result = diff.recompute_all(session)
    session.commit()
    assert result["updated"] == 5

    rows = list(session.scalars(select(Question)).all())
    assert all(q.difficulty == 3 for q in rows), "人工值被覆盖了"
    assert all(q.difficulty_auto is not None for q in rows)
    session.close()


def test_recompute_writes_feature_snapshot(env):
    """特征快照要落进 `content.features`。

    人工改难度时要把当时的特征一并记进校准表；没有快照，特征算法演进后
    旧记录就无法复现，拟合会算错。
    """
    http, factory, ids = env
    session = factory()
    diff.recompute_all(session)
    session.commit()

    q = session.get(Question, ids[0])
    assert isinstance(q.content, dict)
    assert "features" in q.content
    assert set(q.content["features"]) == set(diff.FEATURE_KEYS)
    session.close()


def test_auto_values_within_range(env):
    """自动分必须落在 1–5，且是整档。"""
    http, factory, ids = env
    session = factory()
    diff.recompute_all(session)
    session.commit()
    for q in session.scalars(select(Question)).all():
        assert 1 <= q.difficulty_auto <= 5, q.difficulty_auto
        assert float(q.difficulty_auto).is_integer(), q.difficulty_auto
    session.close()


def test_changing_difficulty_records_label(env):
    """人工改难度时静默记一条校准样本。

    这是拟合权重的唯一数据来源。记不下就等于永远无法校准。
    """
    http, factory, ids = env
    session = factory()
    diff.recompute_all(session)
    session.commit()
    session.close()

    r = http.patch(f"/api/questions/{ids[0]}", json={"difficulty": 5})
    assert r.status_code == 200, r.text

    session = factory()
    labels = list(session.scalars(select(DifficultyLabel)).all())
    assert len(labels) == 1, labels
    assert labels[0].human == 5
    assert labels[0].question_id == ids[0]
    assert labels[0].auto is not None, "没记下当时的自动分"
    assert labels[0].features, "没记下特征快照"
    session.close()


def test_saving_same_difficulty_records_nothing(env):
    """没改难度就不该产生校准记录——否则一次保存就污染一个样本。"""
    http, factory, ids = env
    http.patch(f"/api/questions/{ids[0]}", json={"difficulty": 3})
    session = factory()
    assert list(session.scalars(select(DifficultyLabel)).all()) == []
    session.close()


def test_changing_other_fields_records_nothing(env):
    """改知识点不该产生难度校准记录。"""
    http, factory, ids = env
    r = http.patch(f"/api/questions/{ids[0]}",
                   json={"knowledge_points": ["一元二次方程"]})
    assert r.status_code == 200
    session = factory()
    assert list(session.scalars(select(DifficultyLabel)).all()) == []
    session.close()


def test_auto_difficulty_exposed_in_output(env):
    """前端要能看到自动分，否则无从对比人工值与自动值。"""
    http, factory, ids = env
    session = factory()
    diff.recompute_all(session)
    session.commit()
    session.close()

    r = http.get(f"/api/questions/{ids[0]}")
    assert r.status_code == 200
    assert r.json()["difficulty_auto"] is not None


def test_use_auto_switch_defaults_off(env):
    """组卷默认仍按人工难度过滤。

    自动分刚上线没有校准样本，直接切过去等于拿用户当试验。
    """
    http, factory, ids = env
    session = factory()
    assert diff.load_weights(session) is None
    assert session.get(Setting, "difficulty.use_auto") is None
    session.close()


def test_load_weights_rejects_incomplete_table(env):
    """权重表缺特征时要拒用，不能只拿一半权重算分。

    缺项会被当成 0 权重，等于悄悄丢掉一个特征，且不会报错。
    """
    http, factory, ids = env
    session = factory()
    session.add(Setting(key="difficulty.weights",
                        value={"weights": {"len": 0.5, "math": 0.5}}))
    session.commit()
    assert diff.load_weights(session) is None
    session.close()


def test_load_weights_accepts_complete_table(env):
    """完整权重表要能读出来。"""
    http, factory, ids = env
    weights = {k: 1.0 / 8 for k in diff.FEATURE_KEYS}
    session = factory()
    session.add(Setting(key="difficulty.weights", value={"weights": weights}))
    session.commit()
    loaded = diff.load_weights(session)
    assert loaded is not None
    assert set(loaded) == set(diff.FEATURE_KEYS)
    session.close()
