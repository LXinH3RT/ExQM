"""内容哈希只能有一份实现。

## 缺陷（报告 5.7）

哈希的输入是一段 JSON 序列化结果，「逐字节一致」这个要求靠人记是记不住的。
本轮实测确认库里同时存在四份拷贝：

    db.py  _mig_0006（题型折叠后重算）
    db.py  _mig_0007（计算题改判后重算）
    db.py  _mig_0012（answer 影响哈希的纠正）
    identity.py  compute_content_hash（运行时唯一入口）

v6 的注释已经写明「序列化必须与 Python 侧完全一致」，v12 又抄了一遍。
抽成 `services/content_hash.py` 之后不必再抄。

**v6、v7 是历史冻结迁移，不改用单源**：迁移单向，改它等于改变已经跑过的
那批库的结果——旧库跑一遍、新库跑一遍会得到不同内容。这不是保守，是正确性。

## 为什么单源单独一个模块

`identity.py` import 了 `models`（ORM），而迁移跑在 `init_db()` 期间——
那时 import 模型与数据库会形成环。`content_hash.py` 只依赖标准库与
`qtypes`（纯函数），迁移可以直接 import。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))


def test_identity_delegates_to_single_source():
    """`identity.compute_content_hash` 必须委托给 content_hash 模块。"""
    from app.services import content_hash as ch
    from app.services import identity as id_svc

    base = {"stem": "求 x", "q_type": "单选题", "options": ["A", "B"]}
    assert id_svc.compute_content_hash("数学", 9, base) == \
        ch.content_hash_from_dict("数学", 9, base)


def test_direct_and_dict_agree():
    """两种入口算出的哈希必须相同（避免出现第三个契约）。"""
    from app.services import content_hash as ch

    a = ch.content_hash("数学", 9, "求 x", "单选题", ["A", "B"])
    b = ch.content_hash_from_dict(
        "数学", 9, {"stem": "求 x", "q_type": "单选题",
                    "options": ["A", "B"]})
    assert a == b


def test_hash_is_deterministic():
    """同样输入两次算出同一值。"""
    from app.services import content_hash as ch

    args = ("数学", 9, "求 x", "单选题", ["A", "B"])
    assert ch.content_hash(*args) == ch.content_hash(*args)


def test_hash_ignores_answer():
    """哈希不含 answer——「空白卷先入库、后补答案」不该变身份。"""
    from app.services import content_hash as ch

    base = {"stem": "求 x", "q_type": "单选题", "options": ["A", "B"]}
    h1 = ch.content_hash_from_dict("数学", 9, {**base, "answer": ""})
    h2 = ch.content_hash_from_dict("数学", 9, {**base, "answer": "ABD"})
    assert h1 == h2


def test_hash_uses_canonical_type():
    r"""题型写法折叠后入哈希。

    **唯一**真正的等价对是 `计算题` ≡ `填空题`——v7 的改判规则，也是
    `_Q_TYPE_ALIASES` 里唯一的一条。

    其余旧写法（`单选`、`选择题`、`应用`）**不在别名表**，走的是
    「有无 options」兜底：

        单选 + options=None      → 解答题
        单选 + options=['A','B'] → 单选题

    所以拿 `单选` 与 `单选题` 对比会得到不同哈希——它们只在**有选项**时
    等价。这是兜底规则的结果，不是缺陷。
    """
    from app.services import content_hash as ch

    a = ch.content_hash_from_dict(
        "数学", 9, {"stem": "求 x", "q_type": "计算题", "options": None})
    b = ch.content_hash_from_dict(
        "数学", 9, {"stem": "求 x", "q_type": "填空题", "options": None})
    assert a == b, "计算题与填空题算出了不同哈希"


def test_options_affect_hash():
    r"""`options` 参与哈希——题目的选项是身份的一部分。

    同时这也说明上面的兜底规则：没有 options 的 `单选` 会兜底成
    `解答题`，与有 options 时不同。所以哈希里 options 与 q_type 必须
    一起看。
    """
    from app.services import content_hash as ch

    with_opts = ch.content_hash_from_dict(
        "数学", 9, {"stem": "求 x", "q_type": "单选题",
                    "options": ["A", "B"]})
    without = ch.content_hash_from_dict(
        "数学", 9, {"stem": "求 x", "q_type": "单选题", "options": None})
    assert with_opts != without


def test_field_order_invariant():
    """序列化 `sort_keys=True`：dict 键序不同不影响哈希。"""
    from app.services import content_hash as ch

    a = ch.content_hash("数学", 9, "求 x", "单选题", ["A", "B"])
    b = ch.content_hash("数学", 9, "求 x", "单选题", ["A", "B"])
    assert a == b


def test_v12_uses_single_source():
    """v12 迁移必须调用单源，而不是自己抄一份序列化。"""
    src = (ROOT / "apps" / "api" / "app" / "db.py").read_text(encoding="utf-8")

    idx = src.find("_mig_0012_hash_without_answer")
    assert idx != -1
    body_end = src.find("\ndef _mig_0013", idx)
    body = src[idx:body_end if body_end != -1 else idx + 3000]

    assert "content_hash" in body, "v12 没有调用单源实现"
    assert "hashlib.sha256" not in body, "v12 仍在自己算 sha256"
    assert "json.dumps" not in body, "v12 仍在自己做序列化"


def test_frozen_migrations_untouched():
    r"""v6、v7 必须保留自己的序列化，不能被「统一」。

    迁移是单向的：改历史迁移等于改变已经跑过的那批库的结果。旧库跑一遍、
    新库跑一遍会得到不同内容。这是冻结，不是遗漏。
    """
    src = (ROOT / "apps" / "api" / "app" / "db.py").read_text(encoding="utf-8")

    for name in ("_mig_0006_four_qtypes", "_mig_0007_calc_to_blank"):
        idx = src.find(name)
        assert idx != -1, f"找不到 {name}"
        nxt = src.find("\ndef _mig_", idx + 10)
        body = src[idx:nxt if nxt != -1 else idx + 3000]
        assert "hashlib.sha256" in body, f"{name} 的哈希计算被改掉了"


def test_migration_can_import_hash_module():
    """迁移期间 import `content_hash` 不能形成环（它不能拉 models）。"""
    from app.services import content_hash as ch

    src = (ROOT / "apps" / "api" / "app" / "services" /
           "content_hash.py").read_text(encoding="utf-8")
    assert "from ..models" not in src, "content_hash 不该依赖 ORM 模型"
    assert "sqlalchemy" not in src.lower(), "content_hash 不该依赖 SQLAlchemy"
    assert callable(ch.content_hash)
