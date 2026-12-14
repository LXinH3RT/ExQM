"""答案图：可多张、可从卷面页图里选。

## 背景

原 `answer_image` 是**单张字符串**，前端 `<input type="file">` 选一张就
立刻转成 base64 存进库。实际使用里一道题的答案常要两三张图（解法、几何图、
答题卡截图），塞不进一列。

改为 `answer_images` 数组（新增列，旧单图列保留兼容），并新增接口让前端
直接列出这道题所属卷子的整页图——用户手上通常是整页扫描图，不是裁好的
答案图。

## 这一组钉住什么

1. 多图能存能读，顺序保持；
2. 旧单列的数据仍显示（读取时合并）；
3. 写入时有图自动把 `answer_status` 标成 `present`，全删则回到 `missing`；
4. 能按题查到所属卷子的页图列表。
"""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.db import get_db  # noqa: E402
from app.main import app  # noqa: E402
from conftest import build_migrated_db  # noqa: E402
from app.models import (  # noqa: E402
    Book, ImportBatch, PageAsset, Question, QuestionSource, Unit,
)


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
    session.add(Unit(book_id=book.id, seq=1, name="单元",
                     knowledge_points=["椭圆的标准方程"]))
    paper = Book(title="某卷", subject="数学", grade=9, semester="上册",
                 role="paper", publisher="人教版", edition_year=2013)
    session.add(paper)
    session.flush()
    batch = ImportBatch(book_id=paper.id, doc_kind="paper",
                        source_file="卷.pdf")
    session.add(batch)
    session.flush()
    for page_no in (1, 2, 3):
        session.add(PageAsset(book_id=paper.id, page_no=page_no,
                              kind="scan",
                              path=f"pages/某卷/p{page_no:03d}.png"))
    q = Question(stem="题", q_type="解答题", difficulty=3,
                 knowledge_points=["椭圆的标准方程"], scope_status="ok",
                 status="present", subject="数学", grade=9, semester="上册",
                 content_hash="h1", answer_status="missing")
    session.add(q)
    session.flush()
    session.add(QuestionSource(question_id=q.id, batch_id=batch.id,
                               question_no="1", source_page="1",
                               seq_in_batch=1))
    session.commit()
    ids = {"question": q.id, "book": book.id, "paper": paper.id,
           "batch": batch.id}
    session.close()

    yield TestClient(app), ids, factory

    app.dependency_overrides.clear()


def test_multiple_answer_images_roundtrip(client):
    """多张答案图能存能读，且保持顺序。"""
    http, ids, factory = client
    images = ["library/a.png", "library/b.png", "library/c.png"]
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"answer_images": images})
    assert r.status_code == 200, r.text
    assert r.json()["answer_images"] == images

    session = factory()
    saved = session.get(Question, ids["question"])
    assert saved.answer_images == images
    session.close()


def test_saving_images_marks_answer_present(client):
    """有图即视为「有答案」，不用用户再单独点一次状态。"""
    http, ids, factory = client
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"answer_images": ["library/a.png"]})
    assert r.status_code == 200
    assert r.json()["answer_status"] == "present"


def test_clearing_images_marks_answer_missing(client):
    """全部删光要回到「缺答案」，否则那道题会带着空答案进组卷池。"""
    http, ids, factory = client
    http.patch(f"/api/questions/{ids['question']}",
               json={"answer_images": ["library/a.png"]})
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"answer_images": []})
    assert r.status_code == 200
    assert r.json()["answer_status"] == "missing"
    assert r.json()["answer_images"] == []


def test_blank_entries_are_dropped(client):
    """空字符串项要去掉——前端提交未选中的槽位时会产生。"""
    http, ids, factory = client
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"answer_images": ["", "library/a.png", "  "]})
    assert r.status_code == 200
    assert r.json()["answer_images"] == ["library/a.png"]


def test_legacy_single_image_still_shows(client):
    """旧库只有 `answer_image`（单张列）时，读取要把它并进来。

    不合并的话，升级后老用户的答案图会突然全部显示不出来。
    """
    http, ids, factory = client
    session = factory()
    q = session.get(Question, ids["question"])
    q.answer_image = "library/legacy.png"
    session.commit()
    session.close()

    r = http.get(f"/api/questions/{ids['question']}")
    assert r.status_code == 200, r.text
    assert "library/legacy.png" in r.json()["answer_images"]


def test_answer_source_pages_lists_page_images(client):
    """能查到这道题所属卷子的整页图，供前端挑选。"""
    http, ids, factory = client
    r = http.get(f"/api/questions/{ids['question']}/answer-source-pages")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["question_id"] == ids["question"]
    assert body["sources"], "没有列出任何来源"
    pages = body["sources"][0]["pages"]
    assert len(pages) == 3, f"应有 3 页，实际 {len(pages)}"
    assert [p["page_no"] for p in pages] == [1, 2, 3]
    assert all(p["url"].startswith("/api/images/") for p in pages)


def test_answer_source_pages_404(client):
    """不存在的题要明确报 404，不能返回空列表让人以为「这题没有图」。"""
    http, ids, factory = client
    r = http.get("/api/questions/99999/answer-source-pages")
    assert r.status_code == 404


def test_answer_crops_roundtrip(client):
    """裁切坐标要能存能读，供「调整裁切框」重新打开原位置。

    坐标是**原图像素**。不存坐标的话，成品图一旦落库就无法知道它来自
    原图哪一块，「把这个框往左挪」做不到，只能从头再裁且对不准上一次。
    """
    http, ids, factory = client
    crops = [{"image": "library/c1.png",
              "url": "/api/images/pages/某卷/p001.png",
              "x": 120, "y": 340, "w": 600, "h": 220}]
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"answer_images": ["library/c1.png"],
                         "answer_crops": crops})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["answer_crops"][0]["x"] == 120
    assert body["answer_crops"][0]["w"] == 600
    assert body["answer_crops"][0]["url"].endswith("p001.png")


def test_answer_crops_drops_invalid_entries(client):
    """坐标不全或非数字的项要丢弃，不能让脏数据进库。

    脏坐标的后果比「没有坐标」更糟：前端会照它画框，画到图片外面。

    非数组的请求体由 schema 层挡（422）；数组内的个别脏项由路由层丢弃
    ——整批拒绝用户刚裁好的一堆图，代价太大。
    """
    http, ids, factory = client
    r = http.patch(f"/api/questions/{ids['question']}", json={
        "answer_images": ["library/a.png"],
        "answer_crops": [
            {"url": "/x.png", "x": 1, "y": 2, "w": 3, "h": 4},
            {"url": "/bad.png", "x": "not-a-number", "y": 2, "w": 3, "h": 4},
            {"url": "/missing.png", "x": 1, "y": 2},
            {"url": "/nonnumeric.png", "x": None, "y": 2, "w": 3, "h": 4},
        ],
    })
    assert r.status_code == 200, r.text
    crops = r.json()["answer_crops"]
    assert len(crops) == 1, crops
    assert crops[0]["url"] == "/x.png"


def test_answer_crops_floats_are_truncated_to_int(client):
    """前端传浮点坐标要落成整数——像素没有小数。"""
    http, ids, factory = client
    r = http.patch(f"/api/questions/{ids['question']}", json={
        "answer_images": ["library/a.png"],
        "answer_crops": [{"url": "/x.png", "x": 1.7, "y": 2.2,
                          "w": 3.9, "h": 4.1}],
    })
    assert r.status_code == 200
    crop = r.json()["answer_crops"][0]
    assert crop["x"] == 1 and crop["w"] == 3


def test_stem_images_can_be_edited(client):
    """题干内嵌图要能改——原先它不在 PATCH 白名单里，等于完全不可编辑。

    这是拆解产物的一部分：拆错、拆多了都要能人工修掉。
    """
    http, ids, factory = client
    r = http.patch(f"/api/questions/{ids['question']}",
                   json={"images": [{"path": "images/某书/a.png",
                                     "caption": "图1"}]})
    assert r.status_code == 200, r.text

    session = factory()
    saved = session.get(Question, ids["question"])
    assert saved.images and saved.images[0]["path"] == "images/某书/a.png"
    session.close()


def test_stem_images_can_be_cleared(client):
    """删除全部题干图要能落库为空数组，不能「删了还在」。"""
    http, ids, factory = client
    http.patch(f"/api/questions/{ids['question']}",
               json={"images": [{"path": "images/a.png"}]})
    r = http.patch(f"/api/questions/{ids['question']}", json={"images": []})
    assert r.status_code == 200
    assert r.json()["images"] == []
