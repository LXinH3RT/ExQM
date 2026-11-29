"""bundle 导出/导入的往返测试：导出的 bundle 必须能被原样导回，且不产生重复题。

这条护栏的意义：导出端（bridge.py）与导入端（bundle_import.py）是两套独立代码，
它们之间只有 schema 这一个契约。任一端的字段名改了而另一端没跟上，症状会是
「把另一台电脑的题导进来后，题库里多出一堆重复题」——这比导入报错难查得多，
因为每一步都返回成功。

这是跨机共享题库的**唯一**通道（服务不对外监听，见 security.py），
所以「导出的 bundle 拿到一台空库上能不能装上」是本项目的核心能力，
不是边角用例。

因此这里的断言围绕「往返后库内状态不变」：
- 题目总数不变
- 内容哈希不变（身份没漂）
- 答案不丢
- 题图不丢，且必须是真的落到目标机图库里
"""
import json
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-bridge-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.config import LIBRARY_DIR  # noqa: E402
from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.models import Book, Question, QuestionSource, Unit  # noqa: E402
from app.services import bridge  # noqa: E402
from app.services.bundle_import import (  # noqa: E402
    import_bundle,
    import_bundle_file,
    validate_bundle,
)


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


TEXTBOOK = {
    "schema_version": 1,
    "book": {
        "role": "textbook", "subject": "数学", "grade": 8, "semester": "上册",
        "publisher": "人教版", "edition_year": 2025,
        "title": "人教版数学八年级上册（2025）", "source_file": "八上.pdf",
    },
    "units": [
        {"seq": 13, "name": "三角形",
         "knowledge_points": ["三角形的概念", "三角形的三边关系"]},
    ],
}

PAPER = {
    "schema_version": 1,
    "book": {
        "role": "paper", "subject": "数学", "grade": 8, "semester": "上册",
        "publisher": "人教版", "edition_year": 2025,
        "title": "八年级期中卷", "source_file": "期中.pdf",
    },
    "questions": [
        {
            "stem": "下列长度的三条线段能组成三角形的是？",
            "q_type": "单选题", "difficulty": 2,
            "knowledge_points": ["三角形的三边关系"],
            "options": ["1,2,3", "2,3,4", "1,1,3", "3,3,7"],
            "question_no": "1", "answer": "B",
        },
        {
            "stem": "若三角形两边长为 3 和 5，求第三边 $x$ 的取值范围。",
            "q_type": "填空题", "difficulty": 3,
            "knowledge_points": ["三角形的三边关系"],
            "question_no": "2", "answer": "2<x<8",
        },
    ],
}


def _seed():
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        result = import_bundle(db, PAPER)
        db.commit()
        return result


def _snapshot():
    """库内全部题目的关键状态，用于比对往返前后。"""
    with SessionLocal() as db:
        rows = db.scalars(select(Question).order_by(Question.id)).all()
        return [
            {
                "id": q.id,
                "hash": q.content_hash,
                "stem": q.stem,
                "answer": q.answer,
                "answer_status": q.answer_status,
                "q_type": q.q_type,
                "images": q.images,
                "knowledge_points": q.knowledge_points,
            }
            for q in rows
        ]


def test_export_batch_is_valid_bundle():
    r = _seed()
    data = _export(_first_batch_id())
    assert validate_bundle(data) == "question"
    assert len(data["questions"]) == 2
    # 题号与答案都要带出来
    nos = [q.get("question_no") for q in data["questions"]]
    assert nos == ["1", "2"]
    assert data["questions"][0]["answer"] == "B"
    # 挂靠教材纲，保证回导时按同一本纲对纲
    assert data["source_textbook_title"] == "人教版数学八年级上册（2025）"


def test_roundtrip_is_idempotent():
    """导出再导入，库内状态必须完全不变——这是桥接的核心保证。"""
    _seed()
    before = _snapshot()
    batch_id = _first_batch_id()

    data = _export(batch_id)
    with SessionLocal() as db:
        result = import_bundle(db, data)
        db.commit()

    after = _snapshot()
    assert len(after) == len(before), "往返后不应产生新题"
    assert [x["hash"] for x in after] == [x["hash"] for x in before], "身份不应漂移"
    assert [x["answer"] for x in after] == [x["answer"] for x in before], "答案不应丢失"
    # 全部命中幂等分支
    assert result["questions_new"] == 0
    assert result["questions_skipped"] == 2


def test_roundtrip_preserves_images():
    """题图必须在往返中保留。

    题图不参与 content_hash，若导出端漏了 images，回导会被判幂等而静默丢图，
    库里还会多出一个孤儿文件——正是本项目此前踩过的坑。
    """
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, {**PAPER, "questions": [{
            "stem": "如图，求 $\\angle A$ 的度数。", "q_type": "解答题", "difficulty": 3,
            "knowledge_points": ["三角形的概念"], "question_no": "1",
            "images": [{"data_url": "data:image/png;base64,"
                        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="}],
        }]})
        db.commit()

    before = _snapshot()
    assert before[0]["images"], "前置条件：题图应已入库"

    data = _export(_first_batch_id())
    assert data["questions"][0].get("images"), "导出必须带出题图"

    with SessionLocal() as db:
        import_bundle(db, data)
        db.commit()
    after = _snapshot()
    assert after[0]["images"] == before[0]["images"], "往返后题图不应丢失或改变"


# ------------------------------------------------- 「另一台电脑」：bundle 必须自包含

def _paper_with_image() -> dict:
    return {**PAPER, "questions": [{
        "stem": "如图，求 $\\angle A$ 的度数。", "q_type": "解答题", "difficulty": 3,
        "knowledge_points": ["三角形的概念"], "question_no": "1",
        "images": [{"data_url": "data:image/png;base64,"
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
                    "caption": "题图"}],
    }]}


def test_export_embeds_images_as_data_url():
    """导出的题图必须是自包含的 data_url，不能是图库相对路径。

    这条是「跨电脑搬运」能用起来的前提。早先导出的是
    `{"path": "images/书名/哈希.png"}`，导出端按「相对 data/library」理解，
    导入端却按「相对 bundle 所在目录」解析——两边对不上，于是
    **导出再导入直接报错**，跨机更不可能成功。改成内嵌后单文件即可搬运。
    """
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, _paper_with_image())
        db.commit()

    data = _export(_first_batch_id())
    imgs = data["questions"][0]["images"]

    assert len(imgs) == 1
    assert "data_url" in imgs[0], f"应内嵌 data_url，实际是 {imgs[0]!r}"
    assert "path" not in imgs[0], "不应再导出图库相对路径"
    assert imgs[0]["data_url"].startswith("data:image/png;base64,")
    assert imgs[0]["caption"] == "题图", "caption 不能丢"
    # 必须能过 schema：pattern 只接受位图 data URI
    assert validate_bundle(data) == "question"


def test_bundle_is_self_contained_for_another_machine():
    """模拟真实用法：A 机导出 → 拷文件 → B 机（空库）导入。

    这是本系统跨机共享题库的**唯一**通道（没有网络直连，见 security.py）。
    断言的是「一个 JSON 文件就够了」：不依赖 data/library 里已有那些图，
    也不依赖两台机器目录结构一致。
    """
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, _paper_with_image())
        db.commit()

    data = _export(_first_batch_id())
    payload = json.dumps(data, ensure_ascii=False)

    # ---- B 机：彻底清空，只剩纲（题目要对纲，纲得先在）
    Base.metadata.drop_all(engine)
    init_db()
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        db.commit()

    # 通过文件导入：source_dir 是 bundle 所在目录。
    # 图片已内嵌，所以即使这个目录里一张图都没有也必须成功。
    inbox = Path(tempfile.mkdtemp(prefix="exqm-xfer-"))
    f = inbox / "导出.json"
    f.write_text(payload, encoding="utf-8")
    assert list(inbox.iterdir()) == [f], "目录里除 bundle 外不应有别的文件"

    with SessionLocal() as db:
        result = import_bundle_file(db, f)
        db.commit()

    assert result["questions_new"] == 1, result

    with SessionLocal() as db:
        q = db.scalar(select(Question))
        assert q.images, "跨机导入后题图不应丢失"
        assert q.images[0]["caption"] == "题图"
        # 图片必须真的在 B 机图库里，而不是一个指向原机的路径
        assert (LIBRARY_DIR / q.images[0]["path"]).is_file()


def test_import_is_idempotent_after_cross_machine_transfer():
    """同一份 bundle 重复导入不产生重复题——搬运用户会反复拷同一批文件。"""
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, _paper_with_image())
        db.commit()

    data = _export(_first_batch_id())
    inbox = Path(tempfile.mkdtemp(prefix="exqm-xfer2-"))
    f = inbox / "导出.json"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    with SessionLocal() as db:
        import_bundle_file(db, f)
        db.commit()
        second = import_bundle_file(db, f)
        db.commit()

    assert second["questions_new"] == 0, second
    assert second["questions_skipped"] == 1, second


def test_missing_image_warns_instead_of_failing_export():
    """图库里缺图时，导出应成功并报告，而不是整本书导不出去。

    静默跳过是不可接受的（事后发现题目没图极难追查），
    所以必须走 warnings 通道说清楚。
    """
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, _paper_with_image())
        db.commit()

    # 人为删掉图文件，模拟「图库被清理过 / 从别处拷来的库缺图」
    with SessionLocal() as db:
        q = db.scalar(select(Question))
        target = LIBRARY_DIR / q.images[0]["path"]
        assert target.is_file(), "前置条件"
        target.unlink()

    warnings: list[str] = []
    with SessionLocal() as db:
        data = bridge.export_batch(db, _first_batch_id(), warnings)

    assert "images" not in data["questions"][0], "缺图时不应输出空的 images"
    assert validate_bundle(data) == "question", "缺图不能让 bundle 失效"
    assert warnings, "必须报告缺图，不能静默跳过"
    assert "不存在" in warnings[0]


def test_export_warnings_do_not_pollute_bundle():
    """告警不能塞进 bundle 本体。

    schema 是 `additionalProperties: false`，多一个键就会让导入端校验失败——
    「导出成功但导不回去」是最难查的一类缺陷。
    """
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, _paper_with_image())
        db.commit()

    w: list[str] = []
    with SessionLocal() as db:
        data = bridge.export_batch(db, _first_batch_id(), w)

    assert set(data) <= {"schema_version", "book", "questions", "source_textbook_title"}, \
        f"bundle 出现了多余的顶层键：{set(data)}"


def test_export_book_merges_batches():
    """整本导出跨批次合并，同一道题只出现一次。"""
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, PAPER)
        # 第二份卷子只含第 1 题（同一道题的另一来源）
        import_bundle(db, {**PAPER,
                           "book": {**PAPER["book"], "title": "八年级期末卷",
                                    "source_file": "期末.pdf"},
                           "questions": [PAPER["questions"][0]]})
        db.commit()

    with SessionLocal() as db:
        book = db.scalar(select(Book).where(Book.title == "八年级期中卷"))
        data = bridge.export_book(db, book.id)
    assert validate_bundle(data) == "question"
    # 期中卷与期末卷是两本书，这里只导期中那本
    assert len(data["questions"]) == 2


def test_export_empty_batch_raises():
    """没有题目的批次导出时应明确报错，而不是产出空 bundle。

    纲（catalog）导入不产生批次，因此这里手工造一个空批次，
    模拟「批次建了但所有题都被体检隔离」的情形。
    """
    from app.models import ImportBatch

    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        book = db.scalar(select(Book).where(Book.role == "paper"))
        if book is None:
            book = Book(role="paper", subject="数学", grade=8, semester="上册",
                        publisher="人教版", edition_year=2025,
                        title="空卷", source_file="empty.pdf")
            db.add(book)
            db.flush()
        batch = ImportBatch(book_id=book.id, doc_kind="paper",
                            source_file="empty.pdf", question_count=0)
        db.add(batch)
        db.commit()
        tb = batch.id

    with pytest.raises(ValueError, match="没有可导出的题目"):
        with SessionLocal() as db:
            bridge.export_batch(db, tb)


def test_exported_role_normalized():
    """导出时的 role 必须是三档之一，不能把旧值漏给客户端。"""
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        import_bundle(db, {**PAPER, "book": {**PAPER["book"], "role": "self_made"}})
        db.commit()
    data = _export(_first_batch_id())
    assert data["book"]["role"] == "paper"


def _first_batch_id() -> int:
    """取「试卷」那个批次（库里同时有纲与卷两个批次）。"""
    from app.models import ImportBatch

    with SessionLocal() as db:
        return db.scalar(
            select(ImportBatch.id)
            .join(Book, ImportBatch.book_id == Book.id)
            .where(Book.role == "paper")
            .order_by(ImportBatch.id.desc()))


def _export(batch_id: int) -> dict:
    with SessionLocal() as db:
        return bridge.export_batch(db, batch_id)
