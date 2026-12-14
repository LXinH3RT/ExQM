"""组卷求解器：加权随机 + 局部搜索 + 结构化缺口。

## 原来的实现是「凑数」

`_pick` 的全部逻辑：打乱后按「新知识点个数」排序取第一。其余维度完全不管：

- 没有知识点覆盖约束（`n >= len(group)` 时整个覆盖逻辑被绕过）；
- 没有避免同源（`_source_titles` 只用于卷面展示）；
- 不足量静默降级，`shortage` 是中文字符串列表，调用方无法程序化处理。

而「按知识点覆盖组卷」正是组卷网区别于随机抽题机的地方，也是老师最真实的
诉求：「这次考第 13 章 6 个考点，每个都要有题」。

## 两段式

1. **加权随机填充**：`w = 知识点稀缺度 × 难度贴合 × 来源新鲜度`。
   稀缺度优先抽冷门知识点，天然提升覆盖——这是覆盖约束的低成本近似。
2. **局部搜索**：题量 ≤ 30，爬山足够；不做回溯（配额真凑不齐该报错，
   而不是让搜索爆炸）。

可复现：`random.Random(seed)` 贯穿全程，同 seed 两次结果一致。
"""
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.services import paper_solver as solver  # noqa: E402


class FakeQ:
    def __init__(self, qid, kps, level=3, source="卷A", qtype="单选题"):
        self.id = qid
        self.knowledge_points = kps
        self.difficulty = level
        self.difficulty_auto = None
        self.q_type = qtype
        self._source_title = source


def test_kp_rarity_favors_rare():
    """冷门知识点的稀缺度更高。"""
    pool = [FakeQ(1, ["常见"]), FakeQ(2, ["常见"]), FakeQ(3, ["常见"]),
            FakeQ(4, ["冷门"])]
    rarity = solver.kp_rarity_weights(pool)
    assert rarity["冷门"] > rarity["常见"]


def test_weight_prefers_rare_kp():
    """稀缺知识点的题权重要高于常见知识点的题。"""
    pool = [FakeQ(1, ["常见"])] * 3 + [FakeQ(4, ["冷门"])]
    rarity = solver.kp_rarity_weights(pool)
    from collections import Counter

    rare = solver.question_weight(FakeQ(4, ["冷门"]), rarity, 3.0, Counter())
    common = solver.question_weight(FakeQ(1, ["常见"]), rarity, 3.0, Counter())
    assert rare > common


def test_weight_penalizes_used_source():
    """同一来源已出过题的，权重下降——避免整卷来自一份卷子。"""
    from collections import Counter

    rarity = {"A": 1.0}
    fresh = solver.question_weight(FakeQ(1, ["A"], source="卷A"),
                                   rarity, 3.0, Counter())
    used = solver.question_weight(FakeQ(1, ["A"], source="卷A"),
                                  rarity, 3.0, Counter({"卷A": 3}))
    assert used < fresh


def test_weight_prefers_target_difficulty():
    """难度靠近目标档的题权重更高。"""
    from collections import Counter

    rarity = {"A": 1.0}
    near = solver.question_weight(FakeQ(1, ["A"], level=3), rarity, 3.0,
                                  Counter())
    far = solver.question_weight(FakeQ(2, ["A"], level=5), rarity, 3.0,
                                 Counter())
    assert near > far


def test_fill_respects_count():
    """填满指定数量，不超不少。"""
    pool = [FakeQ(i, [f"kp{i}"]) for i in range(10)]
    rng = random.Random(1)
    rarity = solver.kp_rarity_weights(pool)
    from collections import Counter

    chosen = solver.fill_weighted(pool, 4, rng, rarity, 3.0, Counter())
    assert len(chosen) == 4
    assert len({q.id for q in chosen}) == 4, "同一道题被抽了两次"


def test_fill_returns_all_when_pool_smaller():
    """池子比需求小时返回全部，不报错（报错由 solve 决定）。"""
    pool = [FakeQ(i, [f"kp{i}"]) for i in range(3)]
    rng = random.Random(1)
    chosen = solver.fill_weighted(pool, 10, rng, {}, 3.0,
                                  __import__("collections").Counter())
    assert len(chosen) == 3


def test_shortage_raises_with_structure():
    """配额凑不齐时抛结构化缺口，而不是中文字符串列表。

    中文字符串调用方无法程序化处理——前端只能整段显示，做不了「少哪几类、
    各少几题」的结构化提示。
    """
    pool = {"单选题": [FakeQ(1, ["A"]), FakeQ(2, ["B"])]}
    rng = random.Random(1)

    with pytest.raises(solver.NotEnoughQuestions) as info:
        solver.solve(pool, {"单选题": 5}, rng=rng)
    assert info.value.shortage == {
        "单选题": {"want": 5, "got": 2, "missing": 3}}


def test_allow_short_returns_partial():
    """`allow_short=True` 时降级返回已抽到的部分。"""
    pool = {"单选题": [FakeQ(1, ["A"]), FakeQ(2, ["B"])]}
    rng = random.Random(1)
    got = solver.solve(pool, {"单选题": 5}, rng=rng, allow_short=True)
    assert len(got["单选题"]) == 2


def test_same_seed_same_result():
    """同 seed 两次结果一致——替换题、复算卷面都依赖这一点。"""
    pool = {"单选题": [FakeQ(i, [f"kp{i}"], level=(i % 5) + 1)
                        for i in range(20)]}
    a = solver.solve(pool, {"单选题": 6}, rng=random.Random(42))
    b = solver.solve(pool, {"单选题": 6}, rng=random.Random(42))
    assert [q.id for q in a["单选题"]] == [q.id for q in b["单选题"]]


def test_local_search_improves_violation():
    """局部搜索应当降低（或不升高）违反度。

    构造一组难度离散的已选 + 一组更贴近目标的备选，搜索应把后者换进来。
    """
    rng = random.Random(7)
    chosen = [FakeQ(i, [f"kp{i}"], level=5) for i in range(5)]
    spare = [FakeQ(100 + i, [f"kp{i}"], level=3) for i in range(5)]

    before = solver.violation(chosen, target_difficulty=3.0)
    after = solver.local_search(chosen, spare, rng, iterations=200,
                                target_difficulty=3.0)
    assert solver.violation(after, target_difficulty=3.0) <= before


def test_local_search_noop_without_spare():
    """没有备选时原样返回，不做多余计算。"""
    chosen = [FakeQ(1, ["A"])]
    rng = random.Random(1)
    assert solver.local_search(chosen, [], rng) == chosen


def test_coverage_gaps():
    """必需知识点里没被覆盖的要列出来。"""
    chosen = [FakeQ(1, ["A", "B"])]
    assert solver.coverage_gaps(chosen, ["A", "B", "C"]) == ["C"]
    assert solver.coverage_gaps(chosen, ["A"]) == []


def test_violation_counts_uncovered():
    """未覆盖知识点越多，违反度越高。"""
    chosen = [FakeQ(1, ["A"])]
    low = solver.violation(chosen, required_kps=["A"], target_difficulty=3.0)
    high = solver.violation(chosen, required_kps=["A", "B", "C"],
                            target_difficulty=3.0)
    assert high > low


def test_solve_covers_required_when_possible():
    """必需知识点在池中存在时，求解应尽量覆盖到。

    这不是硬保证（题量有限时可能覆盖不全，那时由 `coverage_gaps` 报出），
    但在「池里每个知识点都有题、题量足够」的理想情形下应当全覆盖。
    """
    pool = {"单选题": [FakeQ(i, [f"kp{i}"]) for i in range(6)]}
    rng = random.Random(3)
    got = solver.solve(pool, {"单选题": 6}, rng=rng,
                       required_kps=[f"kp{i}" for i in range(6)])
    assert solver.coverage_gaps(got["单选题"],
                                [f"kp{i}" for i in range(6)]) == []
