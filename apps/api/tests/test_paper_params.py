"""组卷参数：难度分布、知识点覆盖强制、总分配分下界。

## 报告点名的两个缺失请求参数

- `difficulty_distribution`：只给 `difficulty_min/max` 无法表达「2 道容易 +
  1 道中等 + 2 道难」。这里用 `{1:2, 3:1, 5:2}` 注入目标分布。
- `require_kp_coverage`：`kp_targets` 没覆盖时默认只记入 shortage；为 true
  时应当明确拒绝出卷，而不是返回一张缺考点的卷子。

另外 `total_score` 此前无下界（`schemas.py:122`）：20 题要 5 分时，配分
会算出 0 分甚至负分。现在请求校验直接拒绝非正总分。
"""
import random
import sys
from collections import Counter
from pathlib import Path

import pytest
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.schemas import PaperGenerate  # noqa: E402
from app.services import paper_solver as solver  # noqa: E402


class FakeQ:
    def __init__(self, qid, kps, level=3, source="卷A"):
        self.id = qid
        self.knowledge_points = kps
        self.difficulty = level
        self.difficulty_auto = None
        self.q_type = "单选题"
        self._source_title = source


def test_total_score_must_be_positive():
    """`total_score` 无下界会导致 0 分/负分配分。"""
    assert PaperGenerate(textbook_id=1, counts={"单选题": 2}).total_score == 100
    for bad in (0, -1, -100):
        with pytest.raises(ValidationError):
            PaperGenerate(textbook_id=1, total_score=bad)


def test_difficulty_distribution_validates_keys():
    """难度分布键只能是 1–5，题数非负。"""
    ok = PaperGenerate(textbook_id=1, counts={"单选题": 2},
                       difficulty_distribution={"1": 1, "5": 1})
    assert ok.difficulty_distribution == {1: 1, 5: 1}
    for bad in ({"0": 1}, {"6": 1}, {"x": 1}):
        with pytest.raises(ValidationError):
            PaperGenerate(textbook_id=1, counts={"单选题": 1},
                          difficulty_distribution=bad)


def test_solver_matches_difficulty_distribution():
    """给了目标分布后，整卷难度应贴近目标分布。"""
    pool = {"单选题": [FakeQ(i, [f"kp{i % 4}"], level=(i % 5) + 1)
                        for i in range(25)]}
    got = solver.solve(pool, {"单选题": 5}, rng=random.Random(1),
                       distribution={1: 2, 3: 1, 5: 2})
    counts = Counter(q.difficulty for q in got["单选题"])
    assert counts[1] == 2 and counts[3] == 1 and counts[5] == 2, counts


def test_global_search_respects_distribution_across_types():
    """整卷分布跨题型生效，不能每个题型各自去凑全卷分布。"""
    pool = {
        "单选题": [FakeQ(i, ["A"], level=(i % 5) + 1) for i in range(10)],
        "填空题": [FakeQ(100 + i, ["A"], level=(i % 5) + 1)
                    for i in range(10)],
    }
    got = solver.solve(pool, {"单选题": 2, "填空题": 2},
                       rng=random.Random(2),
                       distribution={1: 2, 5: 2})
    levels = Counter(q.difficulty for items in got.values() for q in items)
    assert levels[1] == 2 and levels[5] == 2, levels
    assert len(got["单选题"]) == 2 and len(got["填空题"]) == 2


def test_solve_still_works_without_distribution():
    """不传分布时保持旧行为（向后兼容）。"""
    pool = {"单选题": [FakeQ(i, [f"kp{i}"]) for i in range(10)]}
    got = solver.solve(pool, {"单选题": 4}, rng=random.Random(3))
    assert len(got["单选题"]) == 4
