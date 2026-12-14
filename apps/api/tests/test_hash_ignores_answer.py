"""内容哈希不能受 answer 影响。

## 缺陷

`compute_content_hash` 的注释写着「不含 answer」，但代码把 `answer` 传进了
`normalize_q_type`，而后者会用答案把单选升为多选（`qtypes.py` 那条纠错规则）。
于是 answer **间接**影响哈希：

    「先导空白卷、后补答案 ABD」→ 哈希变 → 同一题入库两遍

这类重复入库最难排查——两道题内容看起来完全一样，只在哈希上不同。

## 修法的关键：拆函数

`normalize_q_type` 同时干两件事：

- 把写法折成四类（纯函数、幂等）；
- 用答案纠错题型（声明单选但答案是 ABD → 多选）。

后者对**入库**是对的（修正拆解端的错误标注），但身份哈希不能依赖它。

拆出 `canonical_q_type(raw, options)` 只做前者，哈希与迁移都用它；
入库路径继续用 `normalize_q_type`。职责分离，行为变更面为零。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.services import identity as id_svc  # noqa: E402
from app.services import qtypes as q  # noqa: E402

BASE = {"stem": "求 $x$ 的值", "q_type": "单选题",
        "options": ["A. 1", "B. 2", "C. 3", "D. 4"]}


@pytest.mark.parametrize("answer", ["", "A", "ABD", "B,D", None])
def test_hash_ignores_answer(answer):
    """同一题无论答案是空、单字母、多字母，哈希都必须相同。

    多字母是最关键的一例：它会把单选题升为多选题，若哈希据此变化，
    「空白卷先入库、后来补上答案」就会被判成一道新题。
    """
    base = id_svc.compute_content_hash("数学", 9, {**BASE, "answer": ""})
    other = id_svc.compute_content_hash("数学", 9, {**BASE, "answer": answer})
    assert base == other, f"answer={answer!r} 改变了哈希"


def test_hash_still_uses_stem_and_type():
    """哈希仍要区分题干与题型——不能为了去掉 answer 而把它变成常量。"""
    a = id_svc.compute_content_hash("数学", 9, {**BASE, "answer": ""})
    b = id_svc.compute_content_hash("数学", 9,
                                    {**BASE, "stem": "换了题干", "answer": ""})
    c = id_svc.compute_content_hash("数学", 9,
                                    {**BASE, "q_type": "解答题",
                                     "options": None, "answer": ""})
    assert len({a, b, c}) == 3


def test_canonical_q_type_ignores_answer():
    """`canonical_q_type` 不看答案，只折写法。"""
    assert q.canonical_q_type("单选题", BASE["options"]) == "单选题"
    assert q.canonical_q_type("选择题", BASE["options"]) == "单选题"


def test_canonical_q_type_uses_options_for_fallback():
    """没声明题型时按有无选项兜底——这来自题目结构，属于身份的一部分。"""
    assert q.canonical_q_type(None, ["A", "B"]) == "单选题"
    assert q.canonical_q_type(None, None) == "解答题"


def test_normalize_q_type_still_corrects_with_answer():
    """入库路径仍要用答案纠错（回归）。

    收紧哈希不能把这条纠错也弄丢——那会让拆解端标错的题型一直错下去。
    """
    assert q.normalize_q_type("单选题", BASE["options"], "ABD") == "多选题"
    assert q.normalize_q_type("单选题", BASE["options"], "A") == "单选题"


def test_migration_recomputes_existing_hashes():
    """迁移 v12 必须存在并重算全库哈希。

    不重算的话，库里存的是「按含 answer 算法算的值」，此后任何重导都会
    算出不同哈希，重复入库只是换了触发条件。
    """
    from app.db import MIGRATIONS

    versions = [v for v, _label, _fn in MIGRATIONS]
    assert 12 in versions, f"缺少 v12 迁移：{versions}"

    label = next(lb for v, lb, _fn in MIGRATIONS if v == 12)
    assert "hash" in label.lower() or "哈希" in label, label


def test_question_hash_matches_compute():
    """`question_hash(question)` 与 `compute_content_hash(dict)` 必须一致。

    两者是同一契约的两种入口，不一致会导致「库里的哈希」与「重导时算的
    哈希」不同，同一道题被判成新题。
    """
    class Fake:
        subject = "数学"
        grade = 9
        stem = "求 $x$ 的值"
        q_type = "单选题"
        options = ["A. 1", "B. 2"]
        answer = "ABD"
        answer_status = "present"
        content_hash = ""

    expected = id_svc.compute_content_hash("数学", 9, {
        "stem": Fake.stem, "q_type": Fake.q_type,
        "options": Fake.options, "answer": Fake.answer})
    assert id_svc.question_hash(Fake) == expected
