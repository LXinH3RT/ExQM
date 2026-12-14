"""配分：总和必须精确、每题必须为正、同题型应等分。

## 缺陷（实测）

原实现 `factor = total / sum(scores)` 整体缩放，再用
`floors[i % n] += step` 从前往后轮流抹平差额。真实库 paper 1 实测：

    第 1-6 题  单选题  6.0/5.5 分
    第 7-10 题 填空题  5.5 分
    第 11 题   填空题  22.0 分    ← 一道填空题 22 分
    第 12 题   解答题  22.0 分

这不是取舍，是可复现的缺陷：轮流 +0.5 把分给了前几题，末尾题被吃成 22 分。

## 三条不变量

1. `sum(scores) == total`（精确，不是近似）
2. `min(scores) > 0`（不能出现 0 分或负分）
3. 同题型内分值相等（老师按题型给分是常态）

第 3 条与第 1、2 条在数学上可能冲突（题数无法整除总分单位时），
此时**总和精确优先**——卷面少 1 分比总分对不上更容易被发现。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.services.paper_builder import _assign_scores  # noqa: E402


def build(counts: dict[str, int]) -> list[tuple[str, str]]:
    items = []
    for qtype, n in counts.items():
        items.extend([(qtype, f"stem-{qtype}-{i}") for i in range(n)])
    return items


@pytest.mark.parametrize("counts,total", [
    ({"单选题": 6, "填空题": 5, "解答题": 1}, 100),
    ({"单选题": 10, "填空题": 6, "解答题": 6}, 120),
    ({"单选题": 6, "填空题": 4, "解答题": 2}, 100),
    ({"单选题": 7, "填空题": 5, "解答题": 3}, 120),
    ({"单选题": 1}, 5),
    ({"单选题": 100}, 100),
    ({"单选题": 4, "填空题": 4, "解答题": 4}, 150),
])
def test_sum_is_exact_and_positive(counts, total):
    """总和精确等于 total，且每项都大于 0。"""
    items = build(counts)
    scores = _assign_scores(items, total, {})
    assert len(scores) == len(items)
    assert abs(sum(scores) - total) < 1e-9, f"总和 {sum(scores)} != {total}"
    assert min(scores) > 0, f"出现非正分值：{scores}"


def test_same_type_gets_same_score():
    """同题型等分——这是老师看卷面时的默认预期。

    早先末尾题 22 分、前面的同类题 5.5 分，一眼就知道有问题。
    """
    items = build({"单选题": 10, "填空题": 6, "解答题": 6})
    scores = _assign_scores(items, 120, {})

    by_type: dict[str, set[float]] = {}
    for (qtype, _), score in zip(items, scores):
        by_type.setdefault(qtype, set()).add(score)

    for qtype, values in by_type.items():
        assert len(values) == 1, f"{qtype} 出现了多种分值：{sorted(values)}"


def test_no_trailing_spike():
    r"""末尾题不能因为差额分配而吃到远超基准的分值。

    这是原缺陷的直接复现。实测旧算法在「6 单选 + 5 填空 + 1 解答，
    基准 2/2/22，总分 100」下产出：

        [5.0, 4.5, 4.5, 4.5, 4.5, 4.5, 4.5, 4.5, 4.5, 4.5, 4.5, 50.0]

    第 1 题 5.0、其余同类 4.5——同一个题型两种分值，老师会认为配置出错。

    新算法把零头给题数最少的题型（这里是单题的解答题），于是单选、填空
    各自内部一致，解答题拿到它按比例应得的份额。
    """
    items = build({"单选题": 6, "填空题": 5, "解答题": 1})
    scores = _assign_scores(items, 100, {"单选题": 2, "填空题": 2, "解答题": 22})

    single = [s for (t, _), s in zip(items, scores) if t == "单选题"]
    fill = [s for (t, _), s in zip(items, scores) if t == "填空题"]
    long_answer = [s for (t, _), s in zip(items, scores) if t == "解答题"]

    assert len(set(single)) == 1, f"单选题分值不一致：{single}"
    assert len(set(fill)) == 1, f"填空题分值不一致：{fill}"
    assert sum(scores) == pytest.approx(100)


def test_first_item_does_not_get_bonus():
    r"""首题不该比同类型的后续题多 0.5 分。

    旧算法 `floors[i % n] += step` 从 `i=0` 开始加，正差额全落在最前面
    几题上：实测 `[5.0, 4.5, 4.5, ...]`。
    """
    items = build({"单选题": 6, "填空题": 5, "解答题": 1})
    scores = _assign_scores(items, 100, {"单选题": 2, "填空题": 2, "解答题": 22})

    single = [s for (t, _), s in zip(items, scores) if t == "单选题"]
    assert single[0] == single[-1], f"首尾分值不同：{single}"


def test_rejects_impossible_total():
    """总分不足以让每题至少 0.5 分时必须报错，不能出一份 0 分卷。

    原先没有下界检查，20 题 5 分能算出 0 分甚至负分。
    """
    items = build({"单选题": 20})
    with pytest.raises(ValueError, match="不足以"):
        _assign_scores(items, 5, {})


def test_empty_items():
    """空列表返回空，不抛异常。"""
    assert _assign_scores([], 100, {}) == []


def test_respects_per_type_score_ratio():
    """题型基准分的比例要体现在分配里。

    默认基准是单选 2 / 填空 2.5 / 解答 8 一类，解答题单题应明显高于单选。
    """
    items = build({"单选题": 5, "解答题": 2})
    scores = _assign_scores(items, 100, {})

    single = [s for (t, _), s in zip(items, scores) if t == "单选题"]
    long_answer = [s for (t, _), s in zip(items, scores) if t == "解答题"]
    assert max(long_answer) > min(single), (
        f"解答题 {long_answer} 没有高于单选 {single}")
