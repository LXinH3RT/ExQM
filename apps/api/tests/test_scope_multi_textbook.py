"""同一个学段有多本教材时的对纲校验。

## 这组测试对应的问题

早期实现假设「一个学段只有一本课本」：`find_textbook()` 挑出一本，
`build_kp_index()` 只读那一本。真实使用里这个假设立刻破了——
同一个学期可能同时有人教版和北师大版，或者同版本的新旧两册并存。
后果是**只有第一本被当作标尺**，第二本的知识点全被判「疑似超纲」，
用户要在待审核页逐条手动放行。

判据从此改为「在这个学段的教学内容范围内吗」，而不是「在这本书里吗」。
后者本来就是错的：组卷组的是覆盖某学段的卷子，不是「只用人教版题目」的卷子。

## 合并的边界

只合并同一 (科目, 年级, 学期)。跨年级、跨学期**不合并**——一年级下册的
「认识钟表」与二年级上册的「认识时间」是两个不同的教学内容，混在一起
会让对纲校验失去意义。这一条单独测。
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-scope-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402

from app.db import Base, SessionLocal, engine, init_db  # noqa: E402
from app.models import Book, Unit  # noqa: E402
from app.services import scope as scope_svc  # noqa: E402


@pytest.fixture
def session():
    """每个测试一个空库。对纲标尺完全由测试自己造，不依赖种子数据。"""
    Base.metadata.drop_all(engine)
    init_db()
    with SessionLocal() as db:
        yield db
        db.rollback()


def _make_book(db, title, publisher, units, subject="数学", grade=7,
               semester="上册", edition_year=2024):
    """造一本课本及其单元。units 形如 [(seq, name, [kp, ...]), ...]。"""
    book = Book(role="textbook", subject=subject, grade=grade,
                semester=semester, publisher=publisher,
                edition_year=edition_year, title=title, source_file="")
    db.add(book)
    db.flush()
    for seq, name, kps in units:
        db.add(Unit(book_id=book.id, seq=seq, name=name, knowledge_points=kps))
    db.flush()
    return book


def test_second_textbook_is_not_suspect(session):
    """第二本教材的知识点不该被判超纲。

    这是用户报的那个问题的最小复现：先导入人教版，再导入北师大版，
    后者的知识点原本全被判 suspect。
    """
    _make_book(session, "人教版数学七上", "人教版",
               [(1, "有理数", ["正数和负数", "数轴"])])
    _make_book(session, "北师大版数学七上", "北师大版",
               [(1, "丰富的图形世界", ["认识立体图形", "点线面体"])])

    books = scope_svc.textbooks_for(session, "数学", 7, "上册")
    assert len(books) == 2, "同一学段的两本课本都要被找到"

    index = scope_svc.build_kp_index_many(books)
    for kp in ("正数和负数", "数轴", "认识立体图形", "点线面体"):
        assert kp in index, f"{kp} 没进合并后的纲"

    for kp in ("认识立体图形", "点线面体"):
        status, unit_id, reason = scope_svc.classify([kp], index)
        assert status == "ok", f"来自第二本教材的 {kp} 被判成了 {status}：{reason}"
        assert unit_id is not None, f"{kp} 没归到单元"


def test_old_behaviour_would_fail(session):
    """确认旧写法确实会失败——否则上面的测试证明不了任何事。

    直接只用 `build_kp_index(第一本)` 构建标尺，第二本的知识点必然是
    suspect。这条测试钉住「为什么要改」，改回去就会红。
    """
    first = _make_book(session, "人教版数学七上", "人教版",
                       [(1, "有理数", ["正数和负数"])])
    _make_book(session, "北师大版数学七上", "北师大版",
               [(1, "丰富的图形世界", ["认识立体图形"])])

    single = scope_svc.build_kp_index(first)
    status, _, _ = scope_svc.classify(["认识立体图形"], single)
    assert status == "suspect", (
        "单本纲竟然能匹配第二本的知识点，说明测试数据没造对")


def test_same_semester_only(session):
    """只合并同一学期，不跨学期。

    跨学期合并会让「超纲」判定失效：下册题会被上册纲放行。
    """
    _make_book(session, "数学七上", "人教版",
               [(1, "有理数", ["正数和负数"])], semester="上册")
    _make_book(session, "数学七下", "人教版",
               [(2, "相交线与平行线", ["对顶角"])], semester="下册")

    up = scope_svc.textbooks_for(session, "数学", 7, "上册")
    assert len(up) == 1, "上册不该把下册的课本算进来"

    index_up = scope_svc.build_kp_index_many(up)
    assert "对顶角" not in index_up, "下册的知识点混进了上册的纲"
    status, _, _ = scope_svc.classify(["对顶角"], index_up)
    assert status == "suspect", "下册知识点在上册纲里应当判超纲"


def test_different_grade_not_merged(session):
    """跨年级不合并。"""
    _make_book(session, "数学七上", "人教版",
               [(1, "有理数", ["正数和负数"])], grade=7)
    _make_book(session, "数学八上", "人教版",
               [(13, "三角形", ["三角形的内角和"])], grade=8)

    books = scope_svc.textbooks_for(session, "数学", 7, "上册")
    assert len(books) == 1
    index = scope_svc.build_kp_index_many(books)
    assert "三角形的内角和" not in index


def test_preferred_book_wins_on_name_conflict(session):
    """同名知识点冲突时，明确挂靠的那本说了算。

    用户写 `source_textbook_title` 就是「请以这本为准」。若顺序反了，
    题目会被归到另一本书的单元里，审核页显示的单元名对不上。
    """
    a = _make_book(session, "人教版数学七上", "人教版",
                   [(1, "有理数", ["数轴"])])
    _make_book(session, "北师大版数学七上", "北师大版",
               [(5, "有理数及其运算", ["数轴"])])

    books = scope_svc.textbooks_for(session, "数学", 7, "上册",
                                    title="北师大版数学七上")
    assert books[0].title == "北师大版数学七上", "指定了标题却没排到第一"

    index = scope_svc.build_kp_index_many(books)
    assert index["数轴"]["unit_seq"] == 5, (
        f"数轴归到了 seq={index['数轴']['unit_seq']}，应当是首选那本的 5")
    assert index["数轴"]["book_title"] == "北师大版数学七上"


def test_publisher_preferred_when_no_title(session):
    """没指定标题时，同出版社的排在前面。"""
    _make_book(session, "人教版数学七上", "人教版",
               [(1, "有理数", ["数轴"])])
    _make_book(session, "北师大版数学七上", "北师大版",
               [(5, "有理数及其运算", ["数轴"])])

    books = scope_svc.textbooks_for(session, "数学", 7, "上册",
                                    publisher="北师大版")
    assert books[0].publisher == "北师大版"


def test_index_carries_book_info(session):
    """每个知识点条目要带书名。

    审核页说「疑似超纲」时，用户得知道该去核对哪册——否则对着
    两本书无从下手。
    """
    _make_book(session, "人教版数学七上", "人教版",
               [(1, "有理数", ["数轴"])])
    index = scope_svc.build_kp_index_many(
        scope_svc.textbooks_for(session, "数学", 7, "上册"))
    entry = index["数轴"]
    assert entry["book_id"] is not None
    assert entry["book_title"] == "人教版数学七上"


def test_single_textbook_behaviour_unchanged(session):
    """只有一本时，行为与改动前完全一致。

    合并逻辑不能把单本场景改坏——那是绝大多数用户的场景。
    """
    _make_book(session, "人教版数学七上", "人教版",
               [(1, "有理数", ["正数和负数", "数轴"]),
                (2, "整式", ["单项式"])])

    books = scope_svc.textbooks_for(session, "数学", 7, "上册")
    assert len(books) == 1
    index = scope_svc.build_kp_index_many(books)

    status, unit_id, reason = scope_svc.classify(["正数和负数", "数轴"], index)
    assert status == "ok"
    assert unit_id is not None
    assert reason is None

    status, _, reason = scope_svc.classify(["圆"], index)
    assert status == "suspect"
    assert "圆" in reason


def test_no_textbook_still_pending(session):
    """一册课本都没有时仍返回 pending，不能变成 ok。"""
    index = scope_svc.build_kp_index_many([])
    status, unit_id, _ = scope_svc.classify(["任意知识点"], index)
    assert status == "pending"
    assert unit_id is None


def test_describe_scope_lists_books(session):
    """界面用的说明要列清标尺由哪几本构成。"""
    _make_book(session, "人教版数学七上", "人教版",
               [(1, "有理数", ["数轴"])])
    _make_book(session, "北师大版数学七上", "北师大版",
               [(1, "丰富的图形世界", ["点线面体"])])

    info = scope_svc.describe_scope(session, "数学", 7, "上册")
    assert info["subjects"] == 2
    assert len(info["books"]) == 2
    assert info["knowledge_points"] == 2


def test_import_second_textbook_questions_are_ok(session):
    """端到端：走真实导入路径，第二本教材配套题的 scope_status 不该是 suspect。

    这条是用户所报问题的完整复现——上面那些测的是 `scope` 服务本身，
    这里测的是**导入链路有没有把它用上**。两者必须都过：逻辑对了但调用点
    还在传单本纲，用户那边的现象一模一样。
    """
    from app.services.bundle_import import import_bundle

    import_bundle(session, {
        "schema_version": 1,
        "book": {"role": "textbook", "subject": "数学", "grade": 7,
                 "semester": "上册", "publisher": "人教版", "edition_year": 2024,
                 "title": "人教版数学七上", "source_file": "a.pdf"},
        "units": [{"seq": 1, "name": "有理数",
                   "knowledge_points": ["正数和负数", "数轴"]}],
    })
    import_bundle(session, {
        "schema_version": 1,
        "book": {"role": "textbook", "subject": "数学", "grade": 7,
                 "semester": "上册", "publisher": "北师大版", "edition_year": 2024,
                 "title": "北师大版数学七上", "source_file": "b.pdf"},
        "units": [{"seq": 1, "name": "丰富的图形世界",
                   "knowledge_points": ["认识立体图形", "点线面体"]}],
    })

    result = import_bundle(session, {
        "schema_version": 1,
        "book": {"role": "paper", "subject": "数学", "grade": 7,
                 "semester": "上册", "publisher": "北师大版", "edition_year": 2024,
                 "title": "北师大版七上同步练习", "source_file": "c.pdf"},
        "questions": [
            {"stem": "下列几何体中，属于柱体的是哪一个？", "q_type": "单选题",
             "difficulty": 1, "question_no": "1",
             "knowledge_points": ["认识立体图形"],
             "options": ["圆柱", "球"]},
            {"stem": "点动成线，线动成面，面动成体。", "q_type": "填空题",
             "difficulty": 1, "question_no": "2",
             "knowledge_points": ["点线面体"]},
        ],
    })
    assert result.get("questions_new") == 2, f"两道题都应入库：{result}"

    from sqlalchemy import select

    from app.models import Question

    assert not session.scalars(
        select(Question).where(Question.scope_status == "suspect")).all(), (
        "第二本教材的配套题被判成了超纲。这说明导入链路没用上合并后的纲")
    assert len(session.scalars(select(Question)).all()) == 2


def test_import_first_textbook_still_ok(session):
    """回归：只有一本教材时，导入判定与改动前一致。"""
    from app.services.bundle_import import import_bundle

    import_bundle(session, {
        "schema_version": 1,
        "book": {"role": "textbook", "subject": "数学", "grade": 7,
                 "semester": "上册", "publisher": "人教版", "edition_year": 2024,
                 "title": "人教版数学七上", "source_file": "a.pdf"},
        "units": [{"seq": 1, "name": "有理数",
                   "knowledge_points": ["正数和负数", "数轴"]}],
    })
    import_bundle(session, {
        "schema_version": 1,
        "book": {"role": "paper", "subject": "数学", "grade": 7,
                 "semester": "上册", "publisher": "人教版", "edition_year": 2024,
                 "title": "人教版七上练习", "source_file": "c.pdf"},
        "questions": [
            {"stem": "把下列各数填入相应的集合中。", "q_type": "解答题",
             "difficulty": 2, "question_no": "1",
             "knowledge_points": ["正数和负数"]},
            {"stem": "下列各数中，哪个是超越本章范围的内容？", "q_type": "解答题",
             "difficulty": 2, "question_no": "2",
             "knowledge_points": ["一元二次方程"]},
        ],
    })

    from sqlalchemy import select

    from app.models import Question

    by_scope = {}
    for q in session.scalars(select(Question)).all():
        by_scope.setdefault(q.scope_status, []).extend(q.knowledge_points or [])
    assert by_scope.get("ok") == ["正数和负数"], (
        f"纲内题没被判 ok：{by_scope}")
    assert by_scope.get("suspect") == ["一元二次方程"], (
        f"真正的超纲题必须仍然被判超纲：{by_scope}")


def test_earlier_stage_knowledge_is_ok(session):
    """题目引用**前面学期**的知识点时判 ok，视为复习/综合题。

    这是真实题库里的主体情况，不是例外：九年级上册的综合题用到八年级的
    「等腰三角形的性质」，期末复习卷回头考七年级的「定义、命题、定理」。
    按「只认本学期」的口径判，这些题全部进待审核，真正的超纲题反而
    被淹没在里面。

    本地库里 6 道 suspect 题全都是这一类，实测改后全部转为 ok。
    """
    _make_book(session, "数学七上", "人教版",
               [(1, "有理数", ["正数和负数"])], grade=7, semester="上册")
    _make_book(session, "数学八上", "人教版",
               [(13, "三角形", ["等腰三角形的性质"])], grade=8, semester="上册")
    _make_book(session, "数学九上", "人教版",
               [(25, "旋转", ["旋转的性质"])], grade=9, semester="上册")

    index = scope_svc.build_scope_index(session, "数学", 9, "上册")
    status, unit_id, reason = scope_svc.classify(
        ["旋转的性质", "等腰三角形的性质", "正数和负数"], index,
        grade=9, semester="上册")
    assert status == "ok", f"跨学期综合题被判成了 {status}：{reason}"

    unit = session.get(Unit, unit_id)
    assert unit.seq == 25, (
        f"归属单元落到了 seq={unit.seq}，必须留在本学段的第 25 章")


def test_future_stage_knowledge_is_still_suspect(session):
    """引用**后面**学期才学的知识点仍然判超纲。

    「前序学段」只往后看，不往前看。七年级上册的题出现「一元二次方程」
    （九年级才学）就是真正的超纲，必须拦下来。
    """
    _make_book(session, "数学七上", "人教版",
               [(1, "有理数", ["正数和负数"])], grade=7, semester="上册")
    _make_book(session, "数学九上", "人教版",
               [(25, "一元二次方程", ["一元二次方程的解法"])],
               grade=9, semester="上册")

    index = scope_svc.build_scope_index(session, "数学", 7, "上册")
    status, _, reason = scope_svc.classify(
        ["一元二次方程的解法"], index, grade=7, semester="上册")
    assert status == "suspect", "后面年级的知识点不该被放行"
    assert "一元二次方程的解法" in reason


def test_same_grade_later_semester_is_not_earlier(session):
    """同年级下册不算上册的「前序」。"""
    _make_book(session, "数学七上", "人教版",
               [(1, "有理数", ["正数和负数"])], grade=7, semester="上册")
    _make_book(session, "数学七下", "人教版",
               [(7, "相交线与平行线", ["对顶角"])], grade=7, semester="下册")

    index = scope_svc.build_scope_index(session, "数学", 7, "上册")
    status, _, _ = scope_svc.classify(["对顶角"], index, grade=7, semester="上册")
    assert status == "suspect", "同年级下册不该被当作上册的前序学段"


def test_semester_aliases_recognised(session):
    """学期写法不统一时也要能认出先后。

    拆解产物的学期字段出现过「上册」/「上学期」/「第一学期」，
    按字面比会把同一学期认成不同学期，前序判定整段失效。
    """
    assert scope_svc.semester_index("上册") == 0
    assert scope_svc.semester_index("上学期") == 0
    assert scope_svc.semester_index("第一学期") == 0
    assert scope_svc.semester_index("下册") == 1
    assert scope_svc.semester_index("下学期") == 1
    assert scope_svc.semester_index("第二学期") == 1

    assert scope_svc.is_earlier_stage(9, "上册", 8, "下学期") is True
    assert scope_svc.is_earlier_stage(9, "上册", 8, "下册") is True
    assert scope_svc.is_earlier_stage(8, "上册", 7, "上册") is True
    assert scope_svc.is_earlier_stage(7, "上册", 8, "上册") is False
    assert scope_svc.is_earlier_stage(7, "上册", 7, "上册") is False


def test_unknown_semester_falls_back_to_conservative(session):
    """学期认不出时不猜顺序，退回「只认同学段」。

    猜错方向的代价是放行真正的超纲题，比多留几道待审核严重得多。
    """
    assert scope_svc.semester_index("说不清的学期") is None
    assert scope_svc.stage_key(9, "说不清的学期") is None
    assert scope_svc.is_earlier_stage(9, "上册", 8, "说不清的学期") is False

    _make_book(session, "数学七上", "人教版",
               [(1, "有理数", ["正数和负数"])], grade=7, semester="上册")

    index = scope_svc.build_scope_index(session, "数学", 9, "怪学期")
    assert index == {}, "学期认不出时不该拼出任何纲"
    status, _, _ = scope_svc.classify(
        ["正数和负数"], index, grade=9, semester="怪学期")
    assert status == "pending", "没有本学段纲时应是 pending，不是 ok 也不是 suspect"


def test_unknown_semester_does_not_borrow_earlier(session):
    """学期写法认得出来时正常借用前序；认不出时必须不借用。

    与上一条的区别在于本学段有纲、只是学期名不规范——此时绝不能
    因为「认不出」就把前序学段的知识点放行。
    """
    _make_book(session, "数学八上", "人教版",
               [(13, "三角形", ["等腰三角形的性质"])], grade=8, semester="上册")
    _make_book(session, "数学九上", "人教版",
               [(25, "旋转", ["旋转的性质"])], grade=9, semester="上册")

    before = scope_svc.earlier_textbooks(session, "数学", 9, "怪学期")
    assert before == [], "学期认不出时不该把八年级上册当前序"


def test_classify_without_grade_keeps_old_behaviour(session):
    """不传 grade/semester 时退回改动前的口径。

    老调用方（如单元管理页）不该因为这次改动而改变判定。
    """
    book = _make_book(session, "数学九上", "人教版",
                      [(25, "旋转", ["旋转的性质"])], grade=9, semester="上册")
    index = scope_svc.build_kp_index(book)
    status, unit_id, _ = scope_svc.classify(["旋转的性质"], index)
    assert status == "ok"
    assert unit_id is not None


def test_scope_index_reports_both_layers(session):
    """界面说明要分清「本学段」与「前序学段」两层。"""
    _make_book(session, "数学八上", "人教版",
               [(13, "三角形", ["等腰三角形的性质"])], grade=8, semester="上册")
    _make_book(session, "数学九上", "人教版",
               [(25, "旋转", ["旋转的性质"])], grade=9, semester="上册")

    info = scope_svc.describe_scope(session, "数学", 9, "上册")
    assert info["subjects"] == 1, "本学段只有一本"
    assert info["knowledge_points"] == 1, "本学段只有 1 个知识点"
    assert len(info["earlier_books"]) == 1, "前序学段应列出八年级上册"
    assert info["earlier_knowledge_points"] == 1
    assert info["scope_knowledge_points"] == 2, "两层合计 2 个"


def test_rescope_fixes_existing_questions(session):
    """改判据后，**库里已有的题**要能被重判。

    这是整个修复闭环的关键一环：只改导入逻辑，用户库里已经躺在待审核
    的那一堆题不会自动变好，仍然要逐条点。`/api/questions/rescope`
    就是给这个用的。

    实测本地库 6 道 suspect 题全部转为 ok，且 `unit_id` 一个没变。
    """
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models import Question

    _make_book(session, "数学七上", "人教版",
               [(1, "有理数", ["正数和负数"])], grade=7, semester="上册")
    book9 = _make_book(session, "数学九上", "人教版",
                       [(25, "旋转", ["旋转的性质"])], grade=9, semester="上册")
    session.commit()

    unit_id = book9.units[0].id
    q = Question(subject="数学", grade=9, semester="上册",
                 stem="旋转的性质综合应用。", q_type="解答题", difficulty=3,
                 knowledge_points=["旋转的性质", "正数和负数"],
                 scope_status="suspect", status="draft",
                 scope_reason="旧判据下误判", unit_id=unit_id,
                 content_hash="rescope-test-1")
    session.add(q)
    session.commit()

    r = TestClient(app).post("/api/questions/rescope", json={})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["changed"] == 1, f"应重判 1 道：{data}"

    session.expire_all()
    after = session.get(Question, q.id)
    assert after.scope_status == "ok", "引用前序学段知识点的题应转为 ok"
    assert after.unit_id == unit_id, "重判不得改动人工整理过的单元归属"


def test_rescope_is_idempotent(session):
    """重判两次结果一致，第二次不该再报改动。"""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models import Question

    _make_book(session, "数学九上", "人教版",
               [(25, "旋转", ["旋转的性质"])], grade=9, semester="上册")
    session.commit()

    session.add(Question(subject="数学", grade=9, semester="上册",
                         stem="旋转的性质。", q_type="解答题", difficulty=2,
                         knowledge_points=["旋转的性质"],
                         scope_status="suspect", status="draft",
                         content_hash="rescope-test-2"))
    session.commit()

    client = TestClient(app)
    first = client.post("/api/questions/rescope", json={}).json()
    second = client.post("/api/questions/rescope", json={}).json()
    assert first["changed"] == 1
    assert second["changed"] == 0, "第二次不应再有改动"


def test_rescope_keeps_extension(session):
    """`extension` 是拆解方显式声明的，重判不得把它改掉。"""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models import Question

    _make_book(session, "数学九上", "人教版",
               [(25, "旋转", ["旋转的性质"])], grade=9, semester="上册")
    session.commit()

    session.add(Question(subject="数学", grade=9, semester="上册",
                         stem="提优题。", q_type="解答题", difficulty=5,
                         knowledge_points=["旋转的性质"],
                         scope_status="extension", status="draft",
                         content_hash="rescope-test-3"))
    session.commit()

    TestClient(app).post("/api/questions/rescope",
                         json={"all_statuses": True})
    session.expire_all()
    rows = session.query(Question).filter(
        Question.content_hash == "rescope-test-3").all()
    assert rows[0].scope_status == "extension", (
        "提优拓展被自动判据覆盖了——那是拆解方的声明，不是算出来的")
