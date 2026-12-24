"""前端四项与死代码整治的后端侧断言。

## 四个问题的共同点

`6.1` 待审核页 200 条静默截断、`6.2` 答案图 data URL 直传落库、
`6.3` 组卷页滑块请求风暴、`6.4` 全库批量操作确认不对称。

其中 `6.1` 会**直接导致组卷抽不到题**：徽标显示 200，实际有 250 道卡在
`draft` 里，用户以为确认完了，那 50 道永远进不了组卷池，且界面上看不出
任何异常。

`6.3` 与 `6.4` 是纯前端，这里只能做源码哨兵；`6.1` 与 `6.2` 有后端部分，
可以做行为断言。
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
from app.models import Book, Question, ReviewQueue, Unit  # noqa: E402

WEB = ROOT / "apps" / "web" / "src"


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
    unit = Unit(book_id=book.id, seq=1, name="单元",
                knowledge_points=["椭圆"])
    session.add(unit)
    session.flush()

    for i in range(3):
        session.add(Question(
            stem=f"待确认题{i}", q_type="解答题", difficulty=3,
            knowledge_points=["椭圆"], scope_status="draft",
            scope_computed="ok", status="draft", subject="数学", grade=9,
            semester="上册", content_hash=f"d{i}"))
    session.add(Question(
        stem="疑似题", q_type="解答题", difficulty=3,
        knowledge_points=["奇怪"], scope_status="suspect",
        scope_computed="suspect", status="present", subject="数学", grade=9,
        semester="上册", content_hash="s1"))
    session.add(Question(
        stem="公式待补题", q_type="解答题", difficulty=3,
        knowledge_points=["椭圆"], scope_status="ok", scope_computed="ok",
        status="present", subject="数学", grade=9, semester="上册",
        content_hash="f1", stem_html="<p>〔公式待补〕</p>"))
    session.add(Question(
        stem="无纲题", q_type="解答题", difficulty=3,
        knowledge_points=["数与式"], scope_status="pending",
        scope_computed="pending", status="draft", subject="数学", grade=9,
        semester="上册", content_hash="p1"))
    session.commit()

    q = session.query(Question).filter(
        Question.content_hash == "f1").first()
    session.add(ReviewQueue(question_id=q.id, kind="bad_question",
                            incoming={"stem": "缺东西"}))
    session.commit()
    session.close()

    yield TestClient(app), factory

    app.dependency_overrides.clear()


def test_counts_endpoint_reports_true_totals(env):
    """计数端点给出**真实总数**，不是某一页的长度。

    这是 6.1 的后端侧：徽标必须读 total，而不是 `items.length`——
    后者会被 `page_size=200` 的页上限悄悄截断。
    """
    http, _factory = env
    r = http.get("/api/questions/counts")
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["draft"] == 4, body
    assert body["suspect"] == 1, body
    assert body["formula_missing"] == 1, body
    assert body["pending_scope"] == 1, body
    assert body["quarantined"] == 1, body


def test_counts_exceeds_page_size(env):
    """题数超过单页上限时，计数仍要报出真实值。

    这是缺陷的核心：`page_size=200` 拉到 200 条就停，徽标显示 200，
    而实际有 250 道。用户以为确认完了。
    """
    http, factory = env
    session = factory()
    for i in range(210):
        session.add(Question(
            stem=f"批量{i}", q_type="解答题", difficulty=3,
            knowledge_points=["椭圆"], scope_status="draft",
            scope_computed="ok", status="draft", subject="数学", grade=9,
            semester="上册", content_hash=f"bulk{i}"))
    session.commit()
    session.close()

    listed = http.get("/api/questions?status=draft&page_size=200").json()
    counts = http.get("/api/questions/counts").json()

    assert len(listed["items"]) == 200, "单页上限仍应是 200"
    assert listed["total"] == 214, listed["total"]
    assert counts["draft"] == 214, counts["draft"]


def test_oversized_answer_image_rejected(env):
    """过大的内联答案图要被拒，不能落库把单行撑爆。

    一张手机原图（5–20 MB）会让单行膨胀到几十 MB，备份、导出、列表查询
    全受影响，而界面上一切正常。
    """
    http, factory = env
    session = factory()
    q = session.query(Question).filter(
        Question.content_hash == "d1").first()
    qid = q.id
    session.close()

    huge = "data:image/jpeg;base64," + "A" * 1_500_000
    r = http.patch(f"/api/questions/{qid}", json={"answer_images": [huge]})
    assert r.status_code == 413, r.text
    assert "过大" in r.json()["detail"]


def test_normal_answer_image_accepted(env):
    """正常大小的图要能存（回归）。

    必须挑一道**有来源行**的题：答案存在来源行上，没有来源行时保存会被
    409 拒绝（见 `bundle_import` 的答案存储约定）。这道题同时验证体积闸
    没把正常图误拦。
    """
    http, factory = env
    session = factory()
    q = session.query(Question).filter(
        Question.content_hash == "d1").first()
    qid = q.id
    session.close()

    ok = "data:image/jpeg;base64," + "A" * 20_000
    r = http.patch(f"/api/questions/{qid}", json={"answer_images": [ok]})
    assert r.status_code != 413, f"正常大小的图被体积闸拦了：{r.text}"


def test_too_many_answer_images_rejected(env):
    """张数也要有上限。"""
    http, factory = env
    session = factory()
    q = session.query(Question).first()
    qid = q.id
    session.close()

    many = ["images/a.png"] * 20
    r = http.patch(f"/api/questions/{qid}", json={"answer_images": many})
    assert r.status_code == 413, r.text


def test_review_uses_counts_not_array_length():
    """待审核页徽标必须读 `counts`，不能读数组长度（6.1 前端侧）。"""
    text = (WEB / "views" / "Review.vue").read_text(encoding="utf-8")
    counters = (WEB / "composables" / "useReviewCounters.js").read_text(
        encoding="utf-8")
    assert "/api/questions/counts" in counters, "没有拉取真实计数"
    for label in ("counts.draft", "counts.suspect", "counts.formula_missing",
                  "counts.quarantined", "counts.review",
                  "counts.pending_scope"):
        assert label in text, f"徽标没用 {label}"


def test_review_has_pending_scope_tab():
    r"""「无纲可判」的题必须在待审核页单列（报告 3.3）。

    `pending` 既是「没有纲可判」，也是新建行的默认值。实测库里 4 道
    `数与式` 的题正是这样——既不在任何纲里，也不出现在待审核主视图，
    **被永久排除却无人察觉**。

    拆分 scope 之后有了独立计数 `counts.pending_scope`，但如果界面上
    没有对应的标签页，用户依然看不到它们——那等于只修了一半。
    """
    text = (WEB / "views" / "Review.vue").read_text(encoding="utf-8")
    pending = (WEB / "components" / "review" / "PendingTab.vue").read_text(
        encoding="utf-8")
    assert "无纲可判" in text, "缺少「无纲可判」标签"
    assert "tab === 'pending'" in text, "缺少 pending 标签页"
    assert "scope_status=pending" in pending, "没有按 pending 拉取题目"
    assert "pendingScope" in pending, "没有 pending 的数据容器"


def test_compose_debounces_stats():
    """组卷页的可用量查询必须防抖，不能每次 input 都全表查询（6.3）。

    拖动一次滑块发十几个全表查询，且乱序响应会让「可用量」与实际能抽到的
    对不上——恰好破坏了后端注释里承诺的「两者同源」。
    """
    text = (WEB / "views" / "Compose.vue").read_text(encoding="utf-8")
    assert "loadStatsDebounced" in text
    assert "setTimeout" in text
    assert "statsSeq" in text, "没有丢弃过期响应的机制"
    assert '@change="onRangeSettled"' in text, "滑块松手时没触发查询"


def test_bulk_scope_has_same_confirmation_as_bulk():
    """全库级批量操作的确认必须对称（6.4）。

    `bulk()` 有「会改全库 N 题」的二次确认，`bulkScope()` 原先没有——
    一次误点就能把全库题目改成提优（从而全部进池），且不可撤销。
    """
    text = (WEB / "views" / "Questions.vue").read_text(encoding="utf-8")
    assert "confirmScope" in text, "没有统一的确认函数"
    assert text.count("confirmScope(") >= 3, "两个 bulk 都要走同一守卫"


def test_dead_typescript_moved_out_of_src():
    """`ommlToLatex.ts` 不该留在 `src/` 下（6.6）。

    它没有任何调用者、不进构建产物、无类型检查、且已与 Python 版偏离。
    留在 `src/` 会让人误以为它是运行时的一部分。
    """
    stray = list((ROOT / "apps" / "web" / "src").rglob("*.ts"))
    assert not stray, f"src 下还有 TS 文件：{stray}"

    moved = ROOT / "scripts" / "omml2latex_ts" / "ommlToLatex.ts"
    assert moved.exists(), "没有移到 scripts/ 下"
    assert (ROOT / "scripts" / "omml2latex_ts" / "README.md").exists(), \
        "缺少说明，后人会以为它是能用的"
