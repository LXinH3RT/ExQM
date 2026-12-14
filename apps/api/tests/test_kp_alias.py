"""知识点别名：一次人工确认永久生效。

## 别名解决什么

「椭圆的方程」与「椭圆的标准方程」在纲里只登记了后者。没有别名表时只能靠
`match_approximate` 去修饰词后比包含关系——而修饰词表永远漏掉新写法，
且不能收 `相似`/`全等` 这类**会误并**的词（它们是不同概念）。

有了 `kp_alias`：

- 用户确认一次「椭圆的方程」= 「椭圆的标准方程」，永久生效；
- 对纲时先查别名，命中就不必走字符串比较；
- `source` 区分人工登记（永不被自动流程改）与自动登记（可重算）。

## 为什么别名不能进标尺表

`build_kp_index` 产出的是「纲里写了什么」。把别名混进去会让同一知识点在
索引里出现多个键，`kps.issubset(kp_scope)` 这类判定就会出错。

别名是**查询时的展开**，不是纲的内容。两者必须分开。
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "apps" / "api" / "tests"))

from conftest import build_migrated_db  # noqa: E402

from app.models import Book, KPAlias, KPDef, Unit  # noqa: E402
from app.services import scope as scope_svc  # noqa: E402


@pytest.fixture()
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}",
                           connect_args={"check_same_thread": False})
    build_migrated_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    session = factory()
    tb = Book(title="九上", subject="数学", grade=9, semester="上册",
              role="textbook", publisher="人教版", edition_year=2024)
    session.add(tb)
    session.flush()
    unit = Unit(book_id=tb.id, seq=25, name="一元二次方程",
                knowledge_points=["椭圆的标准方程", "一元二次方程的解法"])
    session.add(unit)
    session.flush()

    kp = KPDef(name="椭圆的标准方程")
    session.add(kp)
    session.flush()
    session.add(KPAlias(kp_id=kp.id, alias="椭圆方程", source="manual"))
    session.commit()
    ids = {"textbook": tb.id, "unit": unit.id, "kp": kp.id}
    session.close()

    yield factory, ids


def test_alias_index_maps_alias_to_canonical(env):
    """别名表能读出 `{别名: 正名}`。"""
    factory, _ids = env
    session = factory()
    index = scope_svc.build_alias_index(session)
    session.close()

    assert index.get("椭圆方程") == "椭圆的标准方程"
    assert "椭圆的标准方程" not in index, "正名不该自指"


def test_classify_accepts_alias(env):
    r"""登记别名后，用别名写的知识点应判 `ok` 而不是 `suspect`。

    这是别名的全部价值。必须挑一个**包含关系匹配不到**的写法：
    「椭圆的方程」是「椭圆的标准方程」的子串，`match_approximate` 本来
    就能命中它（实测确认），拿它当用例测不出别名的用途。

    「椭圆方程」去修饰词后是「椭圆方程」，与「椭圆的标准方程」互不包含，
    只能靠别名表。
    """
    factory, ids = env
    session = factory()
    textbook = session.get(Book, ids["textbook"])
    index = scope_svc.build_kp_index(textbook)
    aliases = scope_svc.build_alias_index(session)

    without = scope_svc.classify(["椭圆方程"], index)
    with_alias = scope_svc.classify(["椭圆方程"], index, aliases=aliases)
    session.close()

    assert without[0] == "suspect", f"没有别名时不该命中：{without}"
    assert with_alias[0] == "ok", f"登记别名后应命中：{with_alias}"


def test_classify_detail_unmatched_consistent_with_alias(env):
    r"""`classify_detail` 的 unmatched 必须与主判定一致。

    两处各自遍历知识点，漏同步就会出现「主判定用别名命中、unmatched 里
    却仍列着它」的自相矛盾。
    """
    factory, ids = env
    session = factory()
    textbook = session.get(Book, ids["textbook"])
    index = scope_svc.build_kp_index(textbook)
    aliases = scope_svc.build_alias_index(session)

    detail = scope_svc.classify_detail(
        ["椭圆方程"], index, aliases=aliases)
    session.close()

    assert detail["status"] == "ok"
    assert "椭圆方程" not in detail["unmatched"], (
        f"已用别名命中，却仍列为未匹配：{detail}")


def test_alias_does_not_pollute_scope_index(env):
    """别名不能进标尺表——否则同一知识点在索引里出现多个键。"""
    factory, ids = env
    session = factory()
    textbook = session.get(Book, ids["textbook"])
    index = scope_svc.build_kp_index(textbook)
    session.close()

    assert "椭圆的标准方程" in index
    assert "椭圆方程" not in index, "别名混进了纲标尺表"


def test_alias_is_global_unique(env):
    """同一写法只能指向一个考点。

    否则自动对纲会在两个考点之间随机挑，结果不稳定。
    """
    factory, ids = env
    session = factory()
    other = KPDef(name="椭圆的定义")
    session.add(other)
    session.flush()
    session.add(KPAlias(kp_id=other.id, alias="椭圆方程"))
    with pytest.raises(Exception):
        session.commit()
    session.rollback()
    session.close()


def test_manual_and_approx_sources_distinguished(env):
    """`source` 要能区分人工与自动登记。

    没有这个区分，自动登记会覆盖人工确认——那正是当前只能「猜」不能
    「记住」的原因。
    """
    factory, ids = env
    session = factory()
    session.add(KPAlias(kp_id=ids["kp"], alias="椭圆标准式", source="approx"))
    session.commit()

    manual = session.query(KPAlias).filter(
        KPAlias.source == "manual").count()
    approx = session.query(KPAlias).filter(
        KPAlias.source == "approx").count()
    session.close()

    assert manual == 1, f"人工登记应保持 1 条，实际 {manual}"
    assert approx == 1, f"自动登记应 1 条，实际 {approx}"


def test_resolve_alias_is_idempotent(env):
    """对已解析过的正名再解析一次，结果不变。"""
    factory, _ids = env
    session = factory()
    aliases = scope_svc.build_alias_index(session)
    session.close()

    once = scope_svc.resolve_alias("椭圆方程", aliases)
    twice = scope_svc.resolve_alias(once, aliases)
    assert once == twice == "椭圆的标准方程"


def test_resolve_alias_unknown_passthrough():
    """没登记的写法原样返回，不能变成空串。"""
    assert scope_svc.resolve_alias("陌生知识点", {}) == "陌生知识点"
    assert scope_svc.resolve_alias("", {}) == ""
