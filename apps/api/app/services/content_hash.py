"""内容身份哈希的**唯一**实现。

## 为什么必须只有一个实现

哈希的输入是一段 JSON 序列化结果，而「逐字节一致」这个要求靠人记是记不住的。
本轮实测确认库里同时存在四份拷贝：

    db.py  _mig_0006（v6 迁移，题型折叠后重算）
    db.py  _mig_0007（v7 迁移，计算题改判后重算）
    db.py  _mig_0012（v12 迁移，answer 影响哈希的纠正）
    identity.py  compute_content_hash（运行时唯一入口）

四个地方的序列化都要求「紧凑分隔符、`ensure_ascii=False`、`sort_keys=True`」。
任何一处改了 key 顺序或加上分隔符，算出的哈希就与其余三处不同——而症状是
**重复入库**：同一道题被判成新题，内容看起来完全一样，只在哈希上不同。

v6 那次已经写明过这条教训，v12 又抄了一遍。抽成单一实现之后不必再抄。

## 历史迁移不改成调用这里

v6、v7 属于历史冻结迁移。迁移是**单向**的，改它等于改变已经跑过的那批
库的结果——旧库跑一遍、新库跑一遍会得到不同内容。这不是保守，是正确性。

v12 之后的迁移可以调用这里，因为它们尚未在所有用户处执行完。

## 为什么单独一个模块而不是放 `identity.py`

`identity.py` import 了 `models`（ORM），而迁移跑在 `init_db()` 期间——
那时 import 模型与数据库模块会形成环。这里只依赖标准库与 `qtypes`
（后者也是纯函数模块），迁移可以直接 import。

`identity.compute_content_hash` 改为委托这里，两处行为从此一致。
"""
from __future__ import annotations

import hashlib
import json

HASH_LENGTH = 32


def content_hash(subject: str, grade: int, stem: str, q_type: str | None,
                 options: list | None) -> str:
    """按 `(subject, grade, stem, q_type, options)` 算内容哈希。

    输入恰好是这五项，**不含** answer / stem_html / difficulty / analysis /
    images：前者是「空白卷先入库、后补答案」不该变身份，后几项是人工频繁
    编辑的字段。

    `q_type` 必须已经用 `canonical_q_type` 归一（不看答案的那种）。若用
    `normalize_q_type`，答案会把单选升为多选，于是 answer 间接影响哈希——
    与「不含 answer」自相矛盾。

    序列化参数是不可变的契约：`ensure_ascii=False`（中文不转义）、
    `sort_keys=True`（dict 键序稳定）、默认分隔符（紧凑）。改任何一项
    都会让全库哈希失效。
    """
    raw = json.dumps(
        [subject, grade, stem or "", q_type, options],
        ensure_ascii=False, sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:HASH_LENGTH]


def content_hash_from_dict(subject: str, grade: int, q: dict) -> str:
    """从题目字典算哈希，`q_type` 自动归一（不看答案）。

    与 `content_hash` 的差别只有这一个归一化步骤。放在这里而不是调用方，
    是为了让「哈希必须用 canonical 而非 normalize」这条只剩一处实现。
    """
    from .qtypes import canonical_q_type

    return content_hash(
        subject, grade, q.get("stem", ""),
        canonical_q_type(q.get("q_type"), q.get("options")),
        q.get("options"),
    )
