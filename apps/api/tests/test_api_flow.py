"""端到端冒烟：用 TestClient 走一遍真实 HTTP 路径。

覆盖阶段 0a 的验收项：导入 → 查询 → 组卷池过滤 → 答案回填。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-http-")
os.environ.setdefault("TIKU_DB_PATH", str(Path(_TMP) / "test.db"))
os.environ.setdefault("TIKU_DATA_DIR", _TMP)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


@pytest.fixture
def client():
    return TestClient(app)


CATALOG = {
    "schema_version": 1,
    "book": {"role": "textbook", "subject": "数学", "grade": 8,
             "semester": "上册", "publisher": "人教版", "edition_year": 2024,
             "title": "人教版八年级数学上册", "source_file": ""},
    "units": [
        {"seq": 1, "name": "整式的乘法与因式分解",
         "knowledge_points": ["幂的运算", "整式乘除", "因式分解"]},
    ],
}

PAPER = {
    "schema_version": 1,
    "book": {"role": "paper_set", "subject": "数学", "grade": 8,
             "semester": "上册", "publisher": "人教版", "edition_year": 2024,
             "title": "2026-2027学年八年级期中考试", "source_file": "期中卷.pdf"},
    "questions": [
        {"stem": "下列算式可以用积的乘方法则运算的是（ ）", "q_type": "单选题",
         "difficulty": 2, "knowledge_points": ["幂的运算"], "options": ["A", "B"],
         "question_no": "2", "source_page": "1"},
        {"stem": "先化简，再求值：(a+b)²-a(a+2b)，其中 a=1，b=-1", "q_type": "计算题",
         "difficulty": 3, "knowledge_points": ["整式乘除"], "question_no": "18",
         "source_page": "2", "answer": "", "content_format": "text"},
    ],
}


def test_full_flow(client):
    # 1. 导入教材纲
    r = client.post("/api/ingest/import", json=CATALOG)
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "catalog"

    # 2. 导入试卷
    r = client.post("/api/ingest/import", json=PAPER)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["questions_new"] == 2
    assert body["batch_id"]

    # 3. 查询题目
    r = client.get("/api/questions")
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 2
    item = next(i for i in data["items"] if i["question_no"] == "2")
    assert item["answer_status"] == "missing"
    assert item["source_titles"] == ["2026-2027学年八年级期中考试"]

    # 4. 批次列表与批次题目（补答案的抓取入口）
    r = client.get("/api/books/batches")
    assert r.status_code == 200
    batches = r.json()
    assert any(b["doc_kind"] == "paper" for b in batches)
    paper_batch = next(b for b in batches if b["doc_kind"] == "paper")
    r = client.get(f"/api/books/batches/{paper_batch['id']}/questions")
    assert r.status_code == 200
    assert len(r.json()["items"]) == 2

    # 5. 答案回填
    r = client.post("/api/answers/parse-apply", json={
        "text": "2.B 18. 原式=2ab，代入得 -2",
        "batch_id": paper_batch["id"],
    })
    assert r.status_code == 200, r.text
    assert len(r.json()["applied"]) == 2

    r = client.get("/api/questions")
    items = {i["question_no"]: i for i in r.json()["items"]}
    assert items["2"]["answer"] == "B"
    assert items["2"]["answer_status"] == "present"

    # 6. 幂等重导
    r = client.post("/api/ingest/import", json=PAPER)
    assert r.status_code == 200
    assert r.json()["questions_skipped"] == 2
    r = client.get("/api/questions")
    assert r.json()["total"] == 2

    # 7. 重导不抹答案
    empty = {**PAPER, "questions": [{**q, "answer": ""} for q in PAPER["questions"]]}
    client.post("/api/ingest/import", json=empty)
    r = client.get("/api/questions")
    items = {i["question_no"]: i for i in r.json()["items"]}
    assert items["2"]["answer"] == "B"


def test_paper_pool_includes_missing_answer(client):
    """无答案题也计入可用量，答案区印「略」。

    早先的行为是排除无答案题——那样做在拿到答案册之前，整个题库都抽不出题。
    现在改为放行，`type-stats` 与组卷池同源，因此这里的数字会直接反映放行结果。
    """
    client.post("/api/ingest/import", json=CATALOG)
    client.post("/api/ingest/import", json=PAPER)

    r = client.get("/api/books/textbooks")
    tb = r.json()[0]

    r = client.get("/api/questions")
    ids = [i["id"] for i in r.json()["items"]]
    total = len(ids)
    for qid in ids:
        client.patch(f"/api/questions/{qid}", json={"status": "confirmed", "scope_status": "ok"})

    # 此时全部无答案，仍应全部计入可用量（两道题分属不同题型，需按题型加总）
    r = client.get(f"/api/questions/type-stats?textbook_id={tb['id']}")
    assert r.status_code == 200
    stats = r.json()["stats"]
    assert sum(stats.values()) == total, f"无答案题也应计入可用量: {stats}"

    # 补一个答案不改变可用量，只改变答案状态
    r = client.get("/api/books/batches")
    paper_batch = next(b for b in r.json() if b["doc_kind"] == "paper")
    client.post("/api/answers/parse-apply", json={"text": "2.B", "batch_id": paper_batch["id"]})

    r = client.get(f"/api/questions/type-stats?textbook_id={tb['id']}")
    assert sum(r.json()["stats"].values()) == total

    # 组卷确实能抽到无答案题，且答案区为占位
    r = client.post("/api/papers", json={
        "textbook_id": tb["id"], "unit_from": 1, "unit_to": 1,
        "counts": stats, "total_score": 100, "seed": 1,
    })
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == total
    missing = [it for it in items if it["snapshot"]["answer_status"] == "missing"]
    assert missing, "应至少有题处于无答案状态"


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["qtype_problems"] == []


def test_qtypes_are_four_only(client):
    """题型只有四类。旧写法（口算/计算/作文题 …）在入库时被折叠，不再出现在清单里。"""
    r = client.get("/api/qtypes")
    types = r.json()
    assert types == ["单选题", "多选题", "填空题", "解答题"]
