"""知识点别名管理接口与审核页近似命中提示（方案 K 的入口）。

别名表建好之后，如果人不能登记 `manual` 别名：
- 自动登记（`approx`）会被误认为人工确认；
- 审核页看到「近似命中」时没有把写法固定下来的一键入口；
- 对纲时别名仍只能靠字符串算法每次猜。

这里用 TestClient 验证接口行为，以及 `scope_alias_suggestions` 是否把
`scope_reason` 里的对照结构化地交给前端。
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-kp-alias-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP
os.environ.setdefault("TIKU_LIBRARY_DIR", str(Path(_TMP) / "library"))

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "apps" / "api" / "tests"))

from conftest import build_migrated_db  # noqa: E402

from app.db import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Book, KPDef, Question, Unit  # noqa: E402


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
    book = Book(title="九上", subject="数学", grade=9, semester="上册",
                role="textbook", publisher="人教版", edition_year=2024)
    session.add(book)
    session.flush()
    unit = Unit(book_id=book.id, seq=1, name="一元二次方程",
                knowledge_points=["椭圆的标准方程"])
    session.add(unit)
    session.flush()
    kp = KPDef(name="椭圆的标准方程", subject="数学", grade=9)
    kp2 = KPDef(name="一次函数", subject="数学", grade=9)
    session.add_all([kp, kp2])
    session.flush()
    q = Question(
        stem="近似命中示例", q_type="解答题", difficulty=3,
        knowledge_points=["椭圆方程"], scope_status="ok",
        scope_computed="ok", scope_reason="近似命中：椭圆方程≈椭圆的标准方程",
        status="draft", subject="数学", grade=9, semester="上册",
        content_hash="q1")
    session.add(q)
    session.commit()
    ids = {"kp": kp.id, "kp2": kp2.id}
    session.close()

    yield TestClient(app), factory, ids
    app.dependency_overrides.clear()


def test_add_list_and_delete_alias(env):
    http, _factory, ids = env
    kp_id = ids["kp"]
    r = http.post(f"/api/kp/{kp_id}/alias", json={"alias": "椭圆方程"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["alias"] == "椭圆方程" and body["source"] == "manual"

    listed = http.get(f"/api/kp/{kp_id}/alias").json()
    assert any(a["alias"] == "椭圆方程" for a in listed["aliases"])

    same = http.post(f"/api/kp/{kp_id}/alias", json={"alias": "椭圆方程"})
    assert same.status_code == 200 and same.json()["id"] == body["id"]

    gone = http.delete(f"/api/kp/{kp_id}/alias/椭圆方程")
    assert gone.status_code == 200, gone.text
    assert http.get(f"/api/kp/{kp_id}/alias").json()["aliases"] == []


def test_alias_conflict_and_self_name_rejected(env):
    http, _factory, ids = env
    kp_id, kp2 = ids["kp"], ids["kp2"]
    assert http.post(f"/api/kp/{kp_id}/alias",
                     json={"alias": "椭圆方程"}).status_code == 200
    r = http.post(f"/api/kp/{kp2}/alias", json={"alias": "椭圆方程"})
    assert r.status_code == 409, r.text
    assert "椭圆的标准方程" in r.json()["detail"]
    same_name = http.post(f"/api/kp/{kp_id}/alias",
                          json={"alias": "椭圆的标准方程"})
    assert same_name.status_code == 400
    assert http.post("/api/kp/999999/alias",
                     json={"alias": "x"}).status_code == 404


def test_question_serialization_exposes_alias_suggestions(env):
    http, _factory, ids = env
    r = http.get("/api/questions?status=draft")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert items, "测试题未出现在列表里"
    s = items[0]["scope_alias_suggestions"]
    assert s == [{"alias": "椭圆方程", "canonical": "椭圆的标准方程",
                  "kp_id": ids["kp"]}], s
