"""PATCH 端点的字段保护。

三条真实的失效路径，都是「界面上看起来正常、实际上题目已经废了」：

1. **写进四类之外的题型**。组卷按四类分行取题，第五个值的题永远抽不到，
   而题库里它显示得完全正常。
2. **改内容不重算 `content_hash`**。哈希的输入恰好是 stem/q_type/options。
   重导同一份卷子时算出不同的哈希 → 判为新题 → 同一道题进库两遍。
3. **人工改动被重导覆盖**。反方向：哈希没变（或相似度够）→ 判为修订 →
   导入端原地覆盖，人工刚改对的错字又被抹回去。

每个测试都对应一个「本可以静默通过」的缺陷，所以断言的重点不是返回值，
而是**库里的最终状态**。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-patch-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Book, Question, Unit  # noqa: E402
from app.services import identity as id_svc  # noqa: E402
from app.services import paper_builder  # noqa: E402
from app.services import qtypes as qtypes_svc  # noqa: E402
from app.services.bundle_import import import_bundle  # noqa: E402

TEXTBOOK = {
    "schema_version": 1,
    "book": {
        "role": "textbook", "subject": "数学", "grade": 8, "semester": "上册",
        "publisher": "人教版", "edition_year": 2025,
        "title": "八上纲（PATCH 测试）", "source_file": "tb.pdf",
    },
    "units": [{"seq": 13, "name": "三角形", "knowledge_points": ["全等三角形"]}],
}


def _paper(questions, title="校验卷", source_file="test.pdf"):
    return {
        "schema_version": 1,
        "book": {
            "role": "paper", "subject": "数学", "grade": 8, "semester": "上册",
            "publisher": "人教版", "edition_year": 2025,
            "title": title, "source_file": source_file,
        },
        "questions": questions,
    }


def _q(no, stem, **kw):
    base = {
        "stem": stem, "q_type": "单选题", "difficulty": 2,
        "knowledge_points": ["全等三角形"], "question_no": no,
        "options": ["A. 1", "B. 2", "C. 3", "D. 4"],
    }
    base.update(kw)
    # schema 里 options 是 array，不给就整个键省略（None 会校验失败）
    if base.get("options") is None:
        base.pop("options")
    return base


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    with SessionLocal() as db:
        import_bundle(db, TEXTBOOK)
        db.commit()
    yield


@pytest.fixture
def client():
    return TestClient(app)


def _import(questions, **kw):
    with SessionLocal() as db:
        result = import_bundle(db, _paper(questions, **kw))
        db.commit()
        return result


def _only_question() -> Question:
    with SessionLocal() as db:
        return db.scalar(select(Question))


# ---------------------------------------------------------- 哈希与内容一致

def test_identity_fields_are_exactly_the_hash_inputs():
    """`IDENTITY_FIELDS` 必须与 `compute_content_hash` 的输入完全一致。

    这是整套保护的地基：PATCH 靠「改了哪些字段」决定要不要重算哈希。
    若哈希的输入多了一项而这里没跟上，改那个字段就会留下过期哈希；
    反过来多列一项则会导致无谓的重算。两边同源才有确定性。
    """
    base = {"stem": "甲乙丙", "q_type": "单选题", "options": ["A", "B"]}
    h = id_svc.compute_content_hash("数学", 8, base)
    assert set(id_svc.IDENTITY_FIELDS) == {"stem", "q_type", "options"}

    # 逐个改：三个都必须影响哈希
    for field, value in (("stem", "甲乙丙丁"), ("q_type", "填空题"),
                         ("options", ["A", "B", "C"])):
        changed = {**base, field: value}
        assert id_svc.compute_content_hash("数学", 8, changed) != h, \
            f"{field} 是身份字段，改它必须改变哈希"

    # 非身份字段：改了哈希不变（所以 PATCH 不必为它们重算）
    for field, value in (("difficulty", 5), ("analysis", "解析"),
                         ("knowledge_points", ["别处"])):
        changed = {**base, field: value}
        assert id_svc.compute_content_hash("数学", 8, changed) == h, \
            f"{field} 不是身份字段，改它不应改变哈希"


def test_patch_stem_recomputes_hash(client):
    """改题干必须同步重算哈希，否则库里的哈希与内容不符。"""
    _import([_q("1", "下列算式中正确的是（　）")])
    item = _only_question()
    assert not id_svc.identity_drift(item)

    r = client.patch(f"/api/questions/{item.id}", json={"stem": "下列算式中错误的是（　）"})
    assert r.status_code == 200, r.text

    fresh = _only_question()
    assert "错误" in fresh.stem
    assert not id_svc.identity_drift(fresh), "PATCH 之后 content_hash 仍是旧内容的"


def test_patch_qtype_recomputes_hash(client):
    """改题型同理——题型是哈希输入，且直接决定组卷分节。"""
    _import([_q("1", "求 $x$ 的值。")])
    item = _only_question()

    r = client.patch(f"/api/questions/{item.id}", json={"q_type": "填空题"})
    assert r.status_code == 200, r.text
    fresh = _only_question()
    assert fresh.q_type == "填空题"
    assert not id_svc.identity_drift(fresh)


def test_patch_options_recomputes_hash(client):
    _import([_q("1", "下列图形中是轴对称图形的是（　）")])
    item = _only_question()

    r = client.patch(f"/api/questions/{item.id}",
                     json={"options": ["A. 圆", "B. 三角形", "C. 正方形", "D. 线段"]})
    assert r.status_code == 200, r.text
    fresh = _only_question()
    assert fresh.options[0] == "A. 圆"
    assert not id_svc.identity_drift(fresh)


def test_non_identity_patch_does_not_touch_hash(client):
    """改难度不该重算哈希（重算本身无害，但会把人工编辑标记打歪）。"""
    _import([_q("1", "一道普通的题")])
    item = _only_question()
    before = item.content_hash

    r = client.patch(f"/api/questions/{item.id}", json={"difficulty": 5})
    assert r.status_code == 200, r.text
    fresh = _only_question()
    assert fresh.content_hash == before
    assert not id_svc.is_manually_edited(fresh), "只改难度不算改题面"


# ---------------------------------------------------------- 题型枚举

def test_patch_rejects_qtype_outside_four(client):
    """写进四类之外的题型必须报错，且不能落库。

    这是最隐蔽的一种：`q_type` 没有外键也没有 CHECK，写什么都存得下；
    组卷按四类分行取题，于是这道题永久抽不到，而题库页显示完全正常。
    """
    _import([_q("1", "一道普通的题")])
    item = _only_question()
    before = item.content_hash

    for bad in ("综合题", "单选题x", "口算", ""):
        r = client.patch(f"/api/questions/{item.id}", json={"q_type": bad})
        assert r.status_code == 400, f"{bad!r} 应被拒：{r.text}"

    fresh = _only_question()
    assert fresh.q_type == "单选题", "被拒的请求不能留下任何改动"
    assert fresh.content_hash == before


def test_patch_accepts_the_one_legacy_alias(client):
    """`计算题` 是唯一保留的旧名，PATCH 与导入端口径必须一致，折为填空题。

    口径不一致的代价：界面拒绝、导入接受（或反之），同一道题在两处
    得到不同结果，重导时表现为莫名其妙的修订。
    """
    _import([_q("1", "计算 $1+1$ 的值。")])
    item = _only_question()

    r = client.patch(f"/api/questions/{item.id}", json={"q_type": "计算题"})
    assert r.status_code == 200, r.text
    assert _only_question().q_type == "填空题"
    assert not id_svc.identity_drift(_only_question())


def test_patch_normalizes_qtype_whitespace(client):
    """带空白的题型名归一后入库，而不是原样存下来。

    `"单选题 "` 能过「四类之一」的检查（去掉空白后确实是四类之一），
    但若把原值写进库，组卷按 `q_type` 精确比对时仍然匹配不上——
    校验与写入必须是同一个值。
    """
    _import([_q("1", "一道普通的题")])
    item = _only_question()

    r = client.patch(f"/api/questions/{item.id}", json={"q_type": " 单选题　"})
    assert r.status_code == 200, r.text
    stored = _only_question().q_type
    assert stored == "单选题", f"入库值必须无空白，实际 {stored!r}"
    assert not id_svc.identity_drift(_only_question())


def test_normalized_qtype_still_drawable(client):
    """归一后的题型能被组卷抽到（上面那条的后果验证）。"""
    _import([_q("1", "一道普通的题", answer="B")])
    item = _only_question()
    client.patch(f"/api/questions/{item.id}", json={"q_type": " 单选题　"})
    client.patch(f"/api/questions/{item.id}", json={"status": "confirmed"})

    with SessionLocal() as db:
        tb = db.scalar(select(Book).where(Book.role == "textbook"))
        unit_ids = [u.id for u in db.scalars(select(Unit)).all()]
        stats = paper_builder.pool_stats(db, tb, unit_ids)
    assert sum(stats.values()) == 1, f"归一后应仍可抽到：{stats}"


def test_patch_accepts_all_four_qtypes(client):
    _import([_q("1", "求 $x$ 的值。")])
    item = _only_question()
    for t in qtypes_svc.CANONICAL_TYPES:
        payload = {"q_type": t}
        if t in (qtypes_svc.SINGLE, qtypes_svc.MULTI):
            payload["options"] = ["A. 1", "B. 2"]
        r = client.patch(f"/api/questions/{item.id}", json=payload)
        assert r.status_code == 200, f"{t}: {r.text}"
        assert _only_question().q_type == t


def test_patch_rejects_choice_with_too_few_options(client):
    """单选只留一个选项 → 卷面上「选一个」无从谈起。"""
    _import([_q("1", "下列算式中正确的是（　）")])
    item = _only_question()

    r = client.patch(f"/api/questions/{item.id}", json={"options": ["A. 只剩一个"]})
    assert r.status_code == 400, r.text
    assert "选项" in r.json()["detail"]
    assert len(_only_question().options) == 4, "被拒后选项应保持原样"


def test_patch_rejects_empty_stem(client):
    _import([_q("1", "一道普通的题")])
    item = _only_question()
    r = client.patch(f"/api/questions/{item.id}", json={"stem": "   "})
    assert r.status_code == 400
    assert _only_question().stem == "一道普通的题"


# ---------------------------------------------------------- 枚举字段

def test_patch_rejects_bad_status_enum(client):
    """`status` 写错大小写必须报错。

    组卷池的筛选条件是 `status == "confirmed"`。写进 `Confirmed` 不报错、
    不进池、界面上也没有任何异常标记——这类题要靠数题数才能发现。
    """
    _import([_q("1", "一道普通的题")])
    item = _only_question()
    for bad in ("Confirmed", "CONFIRMED", "approved", "确认"):
        r = client.patch(f"/api/questions/{item.id}", json={"status": bad})
        assert r.status_code == 400, f"{bad!r} 应被拒：{r.text}"
    assert _only_question().status == "draft"

    r = client.patch(f"/api/questions/{item.id}", json={"status": "confirmed"})
    assert r.status_code == 200, r.text
    assert _only_question().status == "confirmed"


def test_patch_rejects_bad_scope_status(client):
    _import([_q("1", "一道普通的题")])
    item = _only_question()
    for bad in ("OK", "in", "included", "范围内"):
        r = client.patch(f"/api/questions/{item.id}", json={"scope_status": bad})
        assert r.status_code == 400, f"{bad!r} 应被拒：{r.text}"
    assert _only_question().scope_status == "ok"


def test_patch_rejects_bad_answer_status(client):
    """`answer_status` 走的是来源行，容易被漏检——它不在 setattr 循环里。"""
    _import([_q("1", "一道普通的题", answer="B")])
    item = _only_question()
    for bad in ("Present", "done", "有答案"):
        r = client.patch(f"/api/questions/{item.id}", json={"answer_status": bad})
        assert r.status_code == 400, f"{bad!r} 应被拒：{r.text}"


def test_bad_qtype_question_cannot_be_drawn_into_paper(client):
    """把「写错题型会永久抽不到」这个后果演示成断言。

    先确认这道题本来能被组卷抽到，再说明四类之外的题型确实会落空。
    这个测试不经过 PATCH（PATCH 已经拦住了），而是直接构造那个坏状态，
    用来说明「为什么必须在入口拦住」。
    """
    _import([_q("1", "一道普通的题", answer="B")])
    with SessionLocal() as db:
        q = db.scalar(select(Question))
        q.status = "confirmed"
        db.commit()
        tb = db.scalar(select(Book).where(Book.role == "textbook"))
        unit_ids = [u.id for u in db.scalars(select(Unit)).all()]

        stats = paper_builder.pool_stats(db, tb, unit_ids)
        assert sum(stats.values()) == 1, "正常题型应能进池"

        # 直接写一个四类之外的值，模拟「PATCH 当年能随便写」的后果
        q.q_type = "综合题"
        db.commit()
        stats = paper_builder.pool_stats(db, tb, unit_ids)
        assert sum(stats.values()) == 0, "四类之外的题型永远抽不到——这正是要拦住的"
        assert "综合题" not in stats, "配额表只有四行，坏题型连一行都没有"


# ---------------------------------------------------------- 唯一约束

def test_patch_into_duplicate_content_is_conflict(client):
    """改成与另一道题完全相同 → 409，且请求整体不生效。"""
    _import([
        _q("1", "下列算式中正确的是（　）"),
        _q("2", "如图，求三角形面积的最大值并说明理由", q_type="解答题",
           options=None),
    ])
    with SessionLocal() as db:
        qs = db.scalars(select(Question).order_by(Question.id)).all()
        first, second = qs[0], qs[1]
        target_stem = second.stem
        first_id, first_hash = first.id, first.content_hash

    r = client.patch(f"/api/questions/{first_id}",
                     json={"stem": target_stem, "q_type": "解答题", "options": None})
    assert r.status_code == 409, r.text
    assert "完全相同" in r.json()["detail"]

    with SessionLocal() as db:
        q = db.get(Question, first_id)
        assert q.stem == "下列算式中正确的是（　）", "被拒的改动不能留下半成品"
        assert q.content_hash == first_hash


def test_patch_to_own_same_content_is_allowed(client):
    """改成自己当前的内容不算冲突（唯一约束要排除自己）。"""
    _import([_q("1", "一道普通的题")])
    item = _only_question()
    r = client.patch(f"/api/questions/{item.id}", json={"stem": item.stem})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------- 人工编辑保护

def test_patch_marks_manual_edit(client):
    _import([_q("1", "一道普通的题")])
    item = _only_question()
    assert not id_svc.is_manually_edited(item)

    client.patch(f"/api/questions/{item.id}", json={"stem": "改过的题面"})
    fresh = _only_question()
    assert id_svc.is_manually_edited(fresh)
    assert (fresh.content or {})[id_svc.MANUAL_EDIT_KEY]["fields"] == ["stem"]


def test_sending_unchanged_stem_does_not_mark_manual_edit(client):
    """编辑表单整表回传，值没变时不能算「人工改过题面」。

    界面上的「编辑」总是把 stem/options/q_type 一起提交，哪怕人只调了难度。
    若按「字段在请求里」就标记，改一次难度会让这道题此后每次重导都被
    转待复核——保护变成噪音，人就会去绕过它。判据必须是「值真的变了」。
    """
    _import([_q("1", "一道普通的题")])
    item = _only_question()

    r = client.patch(f"/api/questions/{item.id}", json={
        "stem": item.stem, "q_type": item.q_type, "options": item.options,
        "difficulty": 4,
    })
    assert r.status_code == 200, r.text
    fresh = _only_question()
    assert fresh.difficulty == 4
    assert not id_svc.is_manually_edited(fresh), "值没变就不该标记"


def test_unchanged_stem_keeps_existing_stem_html(client):
    """整表回传但题干没变时，富文本题面不能被清掉。"""
    _import([_q("1", "一道普通的题", stem_html="<p>富文本题面</p>")])
    item = _only_question()
    assert item.stem_html

    client.patch(f"/api/questions/{item.id}",
                 json={"stem": item.stem, "difficulty": 3})
    assert _only_question().stem_html, "题干没变，stem_html 不该被清空"


def test_reimport_does_not_overwrite_manual_edit(client):
    """人工改对的错字，不能被重导那份旧卷子抹回去。

    这是「改内容」这个动作最常见的真实动因：OCR 把一个字认错了，
    人工在界面上改对。若重导能覆盖它，人工改动等于每次都白做——
    而每次重导看起来都完全成功。
    """
    _import([_q("1", "下列算式中正确的是（　）")])
    item = _only_question()
    client.patch(f"/api/questions/{item.id}", json={"stem": "下列算式中正确的是（　　）"})
    corrected = _only_question().stem

    # 重导原始版本（纯文字，原本会被判为 REVISION 而自动覆盖）
    result = _import([_q("1", "下列算式中正确的是（　）")])
    assert result["questions_to_review"] == 1, result
    assert result["questions_updated"] == 0

    assert _only_question().stem == corrected, "人工改动被重导覆盖了"


def test_manual_edit_queues_instead_of_silently_skipping(client):
    """转待复核，不是静默丢弃——新内容要能在队列里看到并采纳。

    两条题干必须足够相似（>MISPLACED_THRESHOLD），否则测的是「错位拆题」
    而不是这里要验的「人工改动保护」。
    """
    from app.models import ReviewQueue

    original = "下列算式中，计算结果正确的是（　）"
    incoming = "下列算式中，计算结果错误的是（　）"

    _import([_q("1", original)])
    item = _only_question()
    client.patch(f"/api/questions/{item.id}", json={"stem": "下列算式中，计算结果正确的是（　　）"})

    _import([_q("1", incoming)])
    with SessionLocal() as db:
        row = db.scalar(select(ReviewQueue))
        assert row is not None, "人工改过的题重导时必须进待复核"
        assert row.kind == "high_risk_revision", row.kind
        assert "错误" in (row.incoming or {}).get("stem", "")


def test_accepting_review_recomputes_hash(client):
    """采纳待复核修订后，哈希必须跟着新内容走。

    原先这里读 `incoming["content_hash"]`，而队列里的 incoming 是拆解产物、
    根本不含该字段——于是采纳一次修订，库里就留下一个永久的过期哈希。
    """
    from app.models import ReviewQueue

    _import([_q("1", "已知 $x^2=4$，求 $x$ 的值并说明理由")])
    item = _only_question()
    # 含公式 → 高风险 → 进队列
    _import([_q("1", "已知 $x^3=8$，求 $x$ 的值并说明理由")])

    with SessionLocal() as db:
        row = db.scalar(select(ReviewQueue))
        assert row is not None and row.kind == "high_risk_revision"
        review_id = row.id

    r = client.post(f"/api/answers/review/{review_id}/resolve?action=accept")
    assert r.status_code == 200, r.text

    fresh = _only_question()
    assert "x^3" in fresh.stem, "采纳后应写成新内容"
    assert not id_svc.identity_drift(fresh), "采纳修订后 content_hash 仍是旧内容的"


def test_accepting_review_into_duplicate_is_conflict(client):
    """采纳后的内容若与库中另一道题相同 → 409，而不是 500。"""
    from app.models import ReviewQueue

    _import([_q("1", "已知 $x^2=4$，求 $x$ 的值并说明理由"),
             _q("2", "已知 $x^3=8$，求 $x$ 的值并说明理由", question_no="2")])
    # 第 1 题的高风险修订，其新内容与第 2 题完全相同
    _import([_q("1", "已知 $x^3=8$，求 $x$ 的值并说明理由")])

    with SessionLocal() as db:
        row = db.scalar(select(ReviewQueue))
        assert row is not None
        review_id = row.id

    r = client.post(f"/api/answers/review/{review_id}/resolve?action=accept")
    assert r.status_code == 409, r.text


# ---------------------------------------------------------- stem_html

def test_patch_stem_clears_stale_stem_html(client):
    """改题干时要清掉旧 stem_html，否则界面仍显示旧题面。

    前端 `stemToHtml()` 在 `stem_html` 非空时优先用它。留着旧的等于
    「保存成功但界面没变」，用户会反复重试——而数据其实已经改了。
    """
    _import([_q("1", "一道普通的题", stem_html="<p>旧题面</p>")])
    item = _only_question()
    assert item.stem_html

    r = client.patch(f"/api/questions/{item.id}", json={"stem": "新题面"})
    assert r.status_code == 200, r.text
    fresh = _only_question()
    assert fresh.stem == "新题面"
    assert not fresh.stem_html, "旧 stem_html 必须清空"


def test_patch_stem_html_is_sanitized(client):
    """PATCH 不能成为绕过服务端清洗的第二入口。"""
    _import([_q("1", "一道普通的题")])
    item = _only_question()

    r = client.patch(f"/api/questions/{item.id}",
                     json={"stem_html": '<p>正常</p><script>alert(1)</script>'})
    assert r.status_code == 200, r.text
    fresh = _only_question()
    assert "script" not in (fresh.stem_html or "").lower()


# ---------------------------------------------------------- 全库自检

def test_no_hash_drift_across_a_full_patch_roundtrip(client):
    """改一圈再改回来，哈希必须回到原值（哈希是内容的纯函数）。"""
    _import([_q("1", "初始题面")])
    item = _only_question()
    original = item.content_hash

    client.patch(f"/api/questions/{item.id}", json={"stem": "中间态"})
    mid = _only_question().content_hash
    assert mid != original

    client.patch(f"/api/questions/{item.id}", json={"stem": "初始题面"})
    fresh = _only_question()
    assert fresh.content_hash == original
    assert not id_svc.identity_drift(fresh)
