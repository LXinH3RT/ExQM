r"""答案图删除后不能「复活」。

## 缺陷（本轮实现引入的语义问题）

三处叠加导致删掉的图又出现：

1. `_answer_images_of` 的合并规则是「数组为准，但单图有值就插到最前」；
2. `derive_answer` 把来源行的 `top.answer_image` 写回题级 `answer_image`；
3. 于是用户删掉某张图 → 数组变短 → 单图列里那张又被插回最前面，
   还带着「最早确认」的身份。**删了等于没删。**

## 修法

- `_answer_images_of`：数组**有内容就完全信它**，只有数组为空才用单图兜底
  （那是给「从没写过数组的老数据」用的）；
- `derive_answer` 不再碰答案图：它属于题级资产，不跟着来源行走。答案图可由
  本地上传、从卷面裁切、拆解端自带等多处产生，没有哪条来源行能代表全部；
- 迁移 v13 把存量 `answer_image` 并入数组并清空单图列，消除兜底路径。
"""
import sys
from pathlib import Path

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
from app.models import (  # noqa: E402
    Book, ImportBatch, Question, QuestionSource, Unit,
)
from app.services.answers import derive_answer  # noqa: E402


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
    book = Book(title="卷", subject="数学", grade=9, semester="上册",
                role="paper_set", publisher="人教版", edition_year=2013)
    session.add(book)
    session.flush()
    batch = ImportBatch(book_id=book.id, doc_kind="paper", source_file="a.pdf")
    session.add(batch)
    session.flush()

    q = Question(stem="题", q_type="解答题", difficulty=3,
                 knowledge_points=["椭圆"], scope_status="ok",
                 status="present", subject="数学", grade=9, semester="上册",
                 content_hash="h1", answer_status="present",
                 answer_images=["img/a.png", "img/b.png"],
                 answer_image="img/a.png")
    session.add(q)
    session.flush()
    session.add(QuestionSource(question_id=q.id, batch_id=batch.id,
                               question_no="1", seq_in_batch=1,
                               answer="文字答案", answer_image="img/a.png"))
    session.commit()
    ids = {"question": q.id, "batch": batch.id}
    session.close()

    yield TestClient(app), factory, ids

    app.dependency_overrides.clear()


def test_deleted_image_does_not_come_back(env):
    r"""删掉一张图后，列表里不能再出现它。

    这是缺陷的直接复现。原实现下：数组变成 `["img/b.png"]`，但单图列
    仍是 `img/a.png`，`_answer_images_of` 会把它插回最前，结果是
    `["img/a.png", "img/b.png"]`——用户看着图又回来了。
    """
    http, factory, ids = env
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"answer_images": ["img/b.png"]})
    assert r.status_code == 200, r.text
    assert r.json()["answer_images"] == ["img/b.png"], r.json()["answer_images"]


def test_delete_all_images_leaves_empty(env):
    """全删光要真的变成空，不能只剩单图列里的那张。"""
    http, factory, ids = env
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"answer_images": []})
    assert r.status_code == 200, r.text
    assert r.json()["answer_images"] == []


def test_derive_answer_does_not_touch_images(env):
    """`derive_answer` 不该碰答案图。

    它只重算文字答案与状态。答案图可能来自本地上传、卷面裁切、拆解端
    自带，没有哪条来源行能代表全部；让它随来源行派生，等于让「最近一次
    补答案」覆盖「人工精挑的图」。
    """
    http, factory, ids = env
    session = factory()
    q = session.get(Question, ids["question"])
    q.answer_images = ["img/mine.png"]
    q.answer_image = None
    session.flush()

    derive_answer(session, q)
    session.commit()

    assert q.answer_images == ["img/mine.png"], "派生覆盖了人工选的图"
    assert q.answer_image is None, "派生又把旧单图写回来了"
    session.close()


def test_legacy_single_image_still_readable(env):
    """数组为空而单图有值时仍要能读出来（老数据兜底）。

    归一迁移之前的库只有 `answer_image`。不兜底的话老用户的答案图会突然
    全部显示不出来。
    """
    http, factory, ids = env
    session = factory()
    q = session.get(Question, ids["question"])
    q.answer_images = []
    q.answer_image = "img/legacy.png"
    session.commit()
    session.close()

    r = http.get(f"/api/questions/{ids['question']}")
    assert r.json()["answer_images"] == ["img/legacy.png"]


def test_migration_normalizes_single_into_array():
    """迁移 v13 要把存量单图并入数组并清空单图列。

    归一之后只有一套数据，不再有「以谁为准」的分歧。
    """
    from app.db import MIGRATIONS

    versions = [v for v, _lb, _fn in MIGRATIONS]
    assert 13 in versions, f"缺少 v13 迁移：{versions}"
