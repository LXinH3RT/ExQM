"""题图重导的回归测试：只换题图的重导必须真的换掉库里的图。

为什么单独一个文件：`test_identity_matrix.py` 关注题号/答案/人工字段，
题图在这条路径上从未被覆盖过。本文件只测「images 参与幂等判定」这一条。

背景：content_hash 只含 stem / q_type / options，不含 images。所以重裁题图、
补拍缺图、换图之后再重导，身份判定完全一样；若幂等判定不看 images，
新图会落盘但**不被任何题目引用**（孤儿文件），旧图继续沿用，而且没有任何报错。
实测就发生过一次：重裁了某题的题图并重导，库里仍是旧图。

注意：`questions_skipped` 同时统计「完全幂等」与「仅同步槽位」两种情形，
不能用它区分，所以这里一律直接核对库里 images 的落盘文件名。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-img-test-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.models import Question  # noqa: E402
from app.services.bundle_import import import_bundle  # noqa: E402

# 三段内容不同的最小 PNG 头：只为拿到不同内容哈希，不要求能解码
PNG_A = b"\x89PNG\r\n\x1a\n" + b"A" * 32
PNG_B = b"\x89PNG\r\n\x1a\n" + b"B" * 48
PNG_C = b"\x89PNG\r\n\x1a\n" + b"C" * 64


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


def make_bundle(images, *, stem="如图，求阴影部分的面积 [图]"):
    book = {
        "role": "paper_set", "subject": "数学", "grade": 8,
        "semester": "上册", "publisher": "人教版", "edition_year": 2024,
        "title": "2026-2027学年八年级期中考试", "source_file": "八年级期中.pdf",
    }
    question = {
        "stem": stem, "q_type": "解答题", "difficulty": 3,
        "knowledge_points": ["直角三角形的性质"], "question_no": "1",
        "content_format": "ocr", "answer": "",
        "images": images,
    }
    return {"schema_version": 1, "book": book, "questions": [question]}


def write_img(name: str, raw: bytes) -> str:
    """在 bundle 同目录写出图，返回相对路径（导入时按 source_dir 解析）。"""
    p = Path(_TMP) / name
    p.write_bytes(raw)
    return name


def do_import(bundle):
    with SessionLocal() as db:
        result = import_bundle(db, bundle, source_dir=Path(_TMP))
        db.commit()
        return result


def stored_names() -> list[str]:
    """库里这道题引用到的图，取落盘文件名（即内容哈希）。"""
    with SessionLocal() as db:
        q = db.scalar(select(Question))
        return [i["path"].replace("\\", "/").rsplit("/", 1)[-1] for i in (q.images or [])]


def test_same_question_same_image_keeps_image():
    """同一张图重导 → 图不变。"""
    rel = write_img("a.png", PNG_A)
    do_import(make_bundle([{"path": rel}]))
    first = stored_names()
    do_import(make_bundle([{"path": rel}]))
    assert stored_names() == first


def test_reimport_with_new_image_replaces_it():
    """只换题图的重导必须换掉库里的图（本命缺陷的回归）。"""
    rel_a = write_img("a.png", PNG_A)
    rel_b = write_img("b.png", PNG_B)
    do_import(make_bundle([{"path": rel_a}]))
    before = stored_names()

    do_import(make_bundle([{"path": rel_b}]))
    after = stored_names()

    # 落盘文件名就是内容哈希，所以「文件名变了」等价于「图真的换了」
    assert before != after, "题图重导后仍是旧图：images 未参与幂等判定"


def test_image_count_change_applies():
    """张数变化（补图/删图）不能被判成「什么都没变」。"""
    rel_a = write_img("a.png", PNG_A)
    rel_b = write_img("b.png", PNG_B)
    do_import(make_bundle([{"path": rel_a}]))
    do_import(make_bundle([{"path": rel_a}, {"path": rel_b}]))
    assert len(stored_names()) == 2

    # 再删回一张
    do_import(make_bundle([{"path": rel_b}]))
    assert len(stored_names()) == 1


def test_image_order_change_applies():
    """占位与图片的对应关系由次序决定，换序必须被识别。"""
    rel_a = write_img("a.png", PNG_A)
    rel_b = write_img("b.png", PNG_B)
    do_import(make_bundle([{"path": rel_a}, {"path": rel_b}]))
    before = stored_names()
    do_import(make_bundle([{"path": rel_b}, {"path": rel_a}]))
    assert stored_names() == list(reversed(before))


def test_reimport_many_times_is_stable():
    """反复重导同一份 bundle 不应让 images 抖动（幂等仍然成立）。"""
    rel_a = write_img("a.png", PNG_A)
    rel_c = write_img("c.png", PNG_C)
    bundle = make_bundle([{"path": rel_a}, {"path": rel_c}])
    do_import(bundle)
    first = stored_names()
    for _ in range(3):
        do_import(make_bundle([{"path": rel_a}, {"path": rel_c}]))
        assert stored_names() == first
