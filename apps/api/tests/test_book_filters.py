"""资料库筛选：考学年份、组合条件、搜索范围、facets 取值来源。

钉住三件容易做错的事：
1. `exam_year` 与 `edition_year` 是两个不同概念，不能互相顶替；
2. `__none__` 要能筛出「未标注年份」的书，否则那些书永远筛不出来；
3. facets 的取值必须来自真实数据，不能出现「下拉有选项但一本都没有」。
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-facets-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Book  # noqa: E402
from app.services.bundle_import import (  # noqa: E402
    extract_exam_year, import_bundle)


def _paper(title, sf, grade=8, edition=2026):
    return {
        "schema_version": 1,
        "book": {"role": "paper", "subject": "数学", "grade": grade,
                 "semester": "上册", "publisher": "人教版",
                 "edition_year": edition, "title": title, "source_file": sf},
        "questions": [{"stem": f"{title}的题目内容。", "q_type": "解答题",
                       "difficulty": 2, "knowledge_points": ["数与式"],
                       "question_no": "1"}],
    }


@pytest.fixture()
def client():
    Base.metadata.drop_all(engine)
    init_db()
    with SessionLocal() as db:
        import_bundle(db, _paper("厦门一中2026-2027八上期中数学", "a.pdf"))
        import_bundle(db, _paper("厦门大同中学2025-2026八上期末数学", "b.pdf"))
        import_bundle(db, _paper("福州市2024年质检数学", "c.pdf", grade=9))
        b = Book(role="paper", subject="数学", grade=7, semester="上册",
                 publisher="人教版", edition_year=2024,
                 title="无年份标注的散题", source_file="d.pdf")
        db.add(b)
        db.commit()
    yield TestClient(app)


def test_extract_exam_year_formats():
    """三种常见写法都要认：范围、单年、无。"""
    assert extract_exam_year("厦门一中2026-2027八上期中数学") == "2026-2027"
    assert extract_exam_year("福州市2024年质检数学") == "2024"
    assert extract_exam_year("无年份标注的散题") is None
    assert extract_exam_year(None) is None


def test_exam_year_filter(client):
    r = client.get("/api/books", params={"exam_year": "2026-2027"})
    assert r.status_code == 200
    titles = [b["title"] for b in r.json()]
    assert len(titles) == 1 and "厦门一中" in titles[0]


def test_exam_year_and_edition_year_are_independent(client):
    """考学年份与教材版别不能混：按 2024 版别筛，不应命中 2024 考年的卷。"""
    by_exam = client.get("/api/books", params={"exam_year": "2024"}).json()
    assert any("福州" in b["title"] for b in by_exam)

    by_edition = client.get("/api/books",
                            params={"edition_year": 2024}).json()
    assert all(b["edition_year"] == 2024 for b in by_edition)
    assert not any(b["exam_year"] == "2026-2027" for b in by_edition)


def test_unlabeled_filter_finds_books_without_year(client):
    r = client.get("/api/books", params={"exam_year": "__none__"})
    assert r.status_code == 200
    titles = [b["title"] for b in r.json()]
    assert titles == ["无年份标注的散题"], "未标注年份的书必须能被筛出来"


def test_search_covers_title_and_source_file(client):
    assert len(client.get("/api/books", params={"q": "厦门"}).json()) == 2
    assert len(client.get("/api/books", params={"q": "大同"}).json()) == 1
    assert len(client.get("/api/books", params={"q": "b.pdf"}).json()) == 1
    assert client.get("/api/books", params={"q": "不存在的词"}).json() == []


def test_combined_filters(client):
    r = client.get("/api/books", params={"role": "paper", "grade": 9})
    assert r.status_code == 200
    assert [b["title"] for b in r.json()] == ["福州市2024年质检数学"]


def test_facets_come_from_actual_data(client):
    """facets 里每个选项都必须真的能筛出书。"""
    f = client.get("/api/books/facets").json()
    for key in ("grade", "semester", "subject", "publisher",
                "exam_year", "edition_year"):
        assert key in f, f"facets 缺 {key}"
    for y in f["exam_year"]:
        got = client.get("/api/books", params={"exam_year": y["value"]}).json()
        assert len(got) == y["count"], (
            f"exam_year={y['value']} 声称 {y['count']} 本，实际 {len(got)}")
    assert f["exam_year_unlabeled"] == 1


def test_facets_do_not_offer_empty_options(client):
    """下拉里不能出现「选了却一本都没有」的项。"""
    f = client.get("/api/books/facets").json()
    for key in ("grade", "exam_year", "edition_year"):
        for opt in f[key]:
            assert opt["count"] > 0, f"{key} 里有 count=0 的选项 {opt}"
