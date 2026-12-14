"""对纲的两处修正：近似知识点名、改完知识点自动重判。

## 问题一：只有全字匹配

两侧知识点名由两个独立的拆解过程各自归纳，写法差异是必然的。实测同一概念
出现过「椭圆的方程」与「椭圆的标准方程」，精确查表判后者在纲内、前者超纲。

## 问题二：改完知识点不重判

原先只有「疑似超纲」页的**全量**重判按钮会更新结论。用户在待审核页把知识点
改对之后，那道题的 `scope_status` 仍停在 `suspect`，于是改对了也抽不到
（组卷池要求 `ok`/`extension`），而界面上看不出原因。
"""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.db import get_db  # noqa: E402
from app.main import app  # noqa: E402
from conftest import build_migrated_db  # noqa: E402
from app.models import Book, Question, ReviewQueue, Unit  # noqa: E402
from app.services import scope  # noqa: E402


def _entry(unit_id=1, grade=9, semester="上册", name="椭圆"):
    return {"unit_id": unit_id, "unit_seq": 2, "unit_name": name,
            "book_id": 1, "book_title": "数学", "grade": grade,
            "semester": semester}


INDEX = {kp: _entry(name=kp) for kp in [
    "椭圆的标准方程", "椭圆的性质", "相似三角形", "三角形的面积",
    "一元二次方程", "数轴",
]}


@pytest.mark.parametrize("raw,expected", [
    ("椭圆的标准方程", "椭圆的方程"),
    ("比大小（＞＜＝）", "比大小"),
    (" 三角形 的面积 ", "三角形的面积"),
    ("一元二次方程", "一元二次方程"),
    ("相似三角形", "相似三角形"),
])
def test_normalize_kp_strips_only_non_semantic_parts(raw, expected):
    """归一化只去掉不改变所指的成分。

    「标准」「一般」这类修饰词去掉之后「椭圆的方程」与「椭圆的标准方程」
    才对得上。括号内容、空白、标点同属无信息量差异。
    """
    assert scope.normalize_kp(raw) == expected


@pytest.mark.parametrize("semantic", ["相似", "全等", "直角", "锐角", "反比例"])
def test_normalize_kp_keeps_semantic_words(semantic):
    """会改变概念的词绝不能进修饰词表。

    把「相似」当修饰词去掉的话，「相似三角形」与「全等三角形」会撞成
    同一个概念——那是比误判超纲严重得多的错。
    """
    raw = f"{semantic}三角形"
    assert scope.normalize_kp(raw) == raw


def test_approximate_hit_with_inserted_modifier():
    r"""「椭圆的方程」要认到「椭圆的标准方程」。

    两者**不是**互为子串——中间插了「标准」。纯包含判定会漏掉，
    这正是需要先去修饰词的原因。
    """
    hit, name = scope.match_approximate("椭圆的方程", INDEX)
    assert name == "椭圆的标准方程"
    assert hit is not None


@pytest.mark.parametrize("kp", ["全等三角形", "勾股定理", "反比例函数"])
def test_unrelated_points_do_not_match(kp):
    """不同概念不能被包含判定误合并。"""
    hit, name = scope.match_approximate(kp, INDEX)
    assert hit is None, f"{kp!r} 误配到 {name!r}"


def test_classify_accepts_approximate_and_reports_it():
    """近似命中时结论是 ok，但要把对照写进 reason 供抽查。"""
    status, unit_id, reason = scope.classify(
        ["椭圆的方程"], INDEX, grade=9, semester="上册")
    assert status == "ok"
    assert unit_id == 1
    assert reason and "近似" in reason, reason


def test_classify_still_flags_unknown_alongside_approximate():
    """近似命中不能连带放过真正超纲的知识点。"""
    status, _, reason = scope.classify(
        ["椭圆的方程", "勾股定理"], INDEX, grade=9, semester="上册")
    assert status == "suspect"
    assert "勾股定理" in reason


@pytest.fixture()
def client(tmp_path):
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
    session.add(Unit(book_id=book.id, seq=2, name="椭圆",
                     knowledge_points=["椭圆的标准方程"]))
    session.flush()
    unit = session.query(Unit).first()
    q = Question(stem="求椭圆的方程", q_type="解答题", difficulty=3,
                 knowledge_points=["奇怪的写法"], scope_status="suspect",
                 scope_reason="知识点不在教材纲内：奇怪的写法",
                 status="present", subject="数学", grade=9, semester="上册",
                 content_hash="h1")
    session.add(q)
    session.flush()
    review = ReviewQueue(
        question_id=q.id, kind="revision",
        incoming={"knowledge_points": ["椭圆的标准方程"]},
        current={"knowledge_points": ["奇怪的写法"]})
    session.add(review)
    session.commit()
    ids = {"question": q.id, "unit": unit.id, "book": book.id,
           "review": review.id}
    session.close()

    yield TestClient(app), ids, factory

    app.dependency_overrides.clear()


def test_patch_knowledge_points_rescopes_immediately(client):
    """改知识点后同一请求内就要重判——用户不该再跑去别的页面点全量重判。"""
    http, ids, factory = client
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"knowledge_points": ["椭圆的标准方程"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scope_status"] == "ok", body
    assert body["rescope"]["from"] == "suspect"
    assert body["rescope"]["to"] == "ok"

    session = factory()
    saved = session.get(Question, ids["question"])
    assert saved.scope_status == "ok"
    assert saved.scope_reason != "知识点不在教材纲内：奇怪的写法"
    session.close()


def test_patch_still_suspect_when_new_points_unknown(client):
    """改成仍然超纲的知识点时，结论要跟着变成 suspect，不能只单向放宽。"""
    http, ids, factory = client
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"knowledge_points": ["勾股定理"]})
    assert r.status_code == 200, r.text
    assert r.json()["scope_status"] == "suspect"


def test_patch_respects_explicit_scope_choice(client):
    """用户显式改 scope_status 时不自动重判，尊重人工结论。"""
    http, ids, factory = client
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"knowledge_points": ["椭圆的标准方程"],
                         "scope_status": "extension"})
    assert r.status_code == 200, r.text
    assert r.json()["scope_status"] == "extension"


def test_patch_unrelated_field_does_not_rescope(client):
    """只改题干等无关字段时不触发重判，避免掩盖真实状态变化。"""
    http, ids, factory = client
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"analysis": "略"})
    assert r.status_code == 200, r.text
    assert r.json()["scope_status"] == "suspect"
    assert r.json().get("rescope") is None


def test_patch_extension_is_not_downgraded(client):
    """人工标成提优的题不能被自动重判改回 ok。"""
    http, ids, factory = client
    session = factory()
    q = session.get(Question, ids["question"])
    q.scope_status = "extension"
    session.commit()
    session.close()

    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"knowledge_points": ["椭圆的标准方程"]})
    assert r.status_code == 200, r.text
    assert r.json()["scope_status"] == "extension"


def test_accept_review_rescopes_immediately(client):
    r"""待审核页「采纳」修订后也要重判。

    **这才是审核页的主路径**：页面上改知识点后点「采纳」，走的是
    `answers/review/{id}/resolve`，不是 `questions` 的 PATCH。
    而 `identity.apply_content()` 只写内容字段、不碰对纲结论（刻意如此，
    `scope_status` 属人工判定字段）。

    后果与单题 PATCH 那条一样：改对了知识点，结论仍停在 `suspect`，
    题抽不到，界面上还看不出原因。
    """
    http, ids, factory = client
    r = http.post(f"/api/answers/review/{ids['review']}/resolve?action=accept",
                  json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["rescope"]["from"] == "suspect"
    assert body["rescope"]["to"] == "ok"

    session = factory()
    saved = session.get(Question, ids["question"])
    assert saved.scope_status == "ok", saved.scope_status
    assert saved.knowledge_points == ["椭圆的标准方程"]
    session.close()


def test_accept_review_extension_not_downgraded(client):
    """已标提优的题走审核采纳也不能被改回 ok。"""
    http, ids, factory = client
    session = factory()
    q = session.get(Question, ids["question"])
    q.scope_status = "extension"
    session.commit()
    session.close()

    r = http.post(f"/api/answers/review/{ids['review']}/resolve?action=accept",
                  json={})
    assert r.status_code == 200, r.text
    session = factory()
    saved = session.get(Question, ids["question"])
    assert saved.scope_status == "extension"
    session.close()
