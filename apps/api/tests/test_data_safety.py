"""数据安全：删书不误删共享题、无来源行不许写答案、清空 key 需显式。

## 三条都属「静默丢数据」

这类缺陷的共性是：接口返回成功，界面上一切正常，但数据已经没了或错了。
它们不会让程序崩溃，只会让用户某天发现「我的题怎么少了」。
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
    Book, ImportBatch, Question, QuestionSource, Setting, Unit,
)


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
    book_a = Book(title="卷A", subject="数学", grade=9, semester="上册",
                  role="paper_set", publisher="人教版", edition_year=2013)
    book_b = Book(title="卷B", subject="数学", grade=9, semester="上册",
                  role="paper_set", publisher="人教版", edition_year=2013)
    session.add_all([book_a, book_b])
    session.flush()

    batch_a = ImportBatch(book_id=book_a.id, doc_kind="paper",
                          source_file="a.pdf")
    batch_b = ImportBatch(book_id=book_b.id, doc_kind="paper",
                          source_file="b.pdf")
    session.add_all([batch_a, batch_b])
    session.flush()

    shared = Question(stem="共享题", q_type="解答题", difficulty=3,
                      knowledge_points=["椭圆"], scope_status="ok",
                      status="present", subject="数学", grade=9,
                      semester="上册", content_hash="shared",
                      images=[{"path": "images/shared.png"}])
    only_a = Question(stem="只在A", q_type="解答题", difficulty=3,
                      knowledge_points=["椭圆"], scope_status="ok",
                      status="present", subject="数学", grade=9,
                      semester="上册", content_hash="onlya")
    session.add_all([shared, only_a])
    session.flush()

    session.add_all([
        QuestionSource(question_id=shared.id, batch_id=batch_a.id,
                       question_no="1", seq_in_batch=1),
        QuestionSource(question_id=shared.id, batch_id=batch_b.id,
                       question_no="1", seq_in_batch=1),
        QuestionSource(question_id=only_a.id, batch_id=batch_a.id,
                       question_no="2", seq_in_batch=2),
    ])
    session.commit()
    ids = {"a": book_a.id, "b": book_b.id,
           "shared": shared.id, "only_a": only_a.id}
    session.close()

    yield TestClient(app), factory, ids

    app.dependency_overrides.clear()


def test_deleting_book_keeps_shared_question(env):
    """删 A 书不能连带删掉还被 B 书引用的题。

    早先判据是「这道题在本批次出现过」，而同一道题经合并会挂到多本书上
    （同一题在不同卷子里出现是常态）。删一本书就把另一本的题一起删了，
    静默永久丢数据。

    同一个函数里图片清理反而做了引用检查——两处判据不一致说明是漏改。
    """
    http, factory, ids = env
    r = http.delete(f"/api/books/{ids['a']}?purge=true")
    assert r.status_code == 200, r.text
    body = r.json()

    session = factory()
    assert session.get(Question, ids["shared"]) is not None, "共享题被删了"
    assert session.get(Question, ids["only_a"]) is None, "只属于 A 的题该删"
    assert body["removed_questions"] == 1, body
    assert body["detached_questions"] == 1, body
    session.close()


def test_deleting_book_keeps_source_of_other_book(env):
    """共享题在另一本书的来源行必须还在，否则那本书里这道题会消失。"""
    http, factory, ids = env
    http.delete(f"/api/books/{ids['a']}?purge=true")

    session = factory()
    rows = list(session.scalars(select(QuestionSource).where(
        QuestionSource.question_id == ids["shared"])).all())
    assert len(rows) == 1, f"应只剩 B 书的来源行，实际 {len(rows)} 条"
    session.close()


def test_question_without_source_rejects_answer(env):
    """没有来源行的题不许写答案。

    答案存在来源行上（题号属于某次出现，不是题目本身）。早先允许直接写
    题级 `answer`，而 `derive_answer` 在无可用来源行时会把它清空——用户
    手工补的答案会随机蒸发。现在明确拒绝并说明该怎么做。
    """
    http, factory, ids = env
    session = factory()
    orphan = Question(stem="无来源", q_type="解答题", difficulty=3,
                      knowledge_points=["椭圆"], scope_status="ok",
                      status="present", subject="数学", grade=9,
                      semester="上册", content_hash="orphan")
    session.add(orphan)
    session.commit()
    orphan_id = orphan.id
    session.close()

    r = http.patch(f"/api/questions/{orphan_id}", json={"answer": "手写答案"})
    assert r.status_code == 409, r.text
    assert "来源" in r.json()["detail"]

    session = factory()
    assert (session.get(Question, orphan_id).answer or "") == ""
    session.close()


def test_question_with_source_accepts_answer(env):
    """有来源行的题照常可以保存答案（回归）。"""
    http, factory, ids = env
    r = http.patch(f"/api/questions/{ids['only_a']}",
                   json={"answer": "正常答案"})
    assert r.status_code == 200, r.text


def test_empty_key_does_not_wipe_saved_key(env):
    """提交空串不能清掉已存的 key。

    用户在界面上清空输入框再保存，早先会被当成「改成空字符串」直接落库，
    **已存的 key 静默消失**，界面还提示「已保存」。
    """
    http, factory, ids = env
    session = factory()
    session.add(Setting(key="llm", value={"llm_api_key": "sk-real-key-123"}))
    session.commit()
    session.close()

    r = http.put("/api/settings", json={"llm_api_key": ""})
    assert r.status_code == 200, r.text

    session = factory()
    saved = session.get(Setting, "llm")
    assert saved.value.get("llm_api_key") == "sk-real-key-123", saved.value
    session.close()


def test_masked_key_does_not_wipe(env):
    """提交掩码值同样表示「没改」（回归）。"""
    http, factory, ids = env
    session = factory()
    session.add(Setting(key="llm", value={"llm_api_key": "sk-real-key-123"}))
    session.commit()
    session.close()

    r = http.put("/api/settings", json={"llm_api_key": "sk-r****"})
    assert r.status_code == 200

    session = factory()
    assert session.get(Setting, "llm").value.get("llm_api_key") == "sk-real-key-123"
    session.close()


def test_delete_endpoint_really_clears_key(env):
    """显式删除端点必须真的清空——「清空」要有一个能用的入口。"""
    http, factory, ids = env
    session = factory()
    session.add(Setting(key="llm", value={"llm_api_key": "sk-real-key-123"}))
    session.commit()
    session.close()

    r = http.delete("/api/settings/llm-key")
    assert r.status_code == 200, r.text

    session = factory()
    assert not session.get(Setting, "llm").value.get("llm_api_key")
    session.close()


def test_real_key_is_accepted(env):
    """真 key 要能正常保存（回归）。"""
    http, factory, ids = env
    r = http.put("/api/settings", json={"llm_api_key": "sk-new-key"})
    assert r.status_code == 200, r.text

    session = factory()
    assert session.get(Setting, "llm").value.get("llm_api_key") == "sk-new-key"
    session.close()
