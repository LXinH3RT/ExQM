"""组卷求解：加权随机填充 + 局部搜索降违反度。

## 为什么要单独一个模块

原实现是「按题型各抽一批然后拼起来」，本质是局部贪心：

- 只按「新知识点个数」排序，其余维度完全不管；
- 没有难度分布（只有上下界）；
- 没有知识点覆盖约束；
- 没有「避免同源」（同一份卷子里同一道题的多个来源反复出现）。

组卷本质上是**带约束的组合优化**。缺的不只是算法，还有**约束的表达**——
用户没法说出「这次考 6 个考点，每个都要有题」，而那是老师最真实的诉求。

## 两段式：先填满，再优化

1. **加权随机填充**：`w = 知识点稀缺度 × 难度贴合 × 来源新鲜度`。
   稀缺度优先抽冷门知识点，天然提升覆盖；难度贴合让整体分布靠近目标；
   来源新鲜度避免整卷来自同一份卷子。
2. **局部搜索**：题量 ≤ 30，爬山足够。先填满，再迭代随机换题，
   违反度下降就接受。**不做回溯**——配额真凑不齐时应该报错给用户，
   而不是让搜索爆炸。

## 可复现

`random.Random(seed)` 贯穿全程。同 seed 两次结果一致——这是替换题、
复算卷面等功能的前提，现有 seed 机制直接沿用。
"""
from __future__ import annotations

import random
from collections import Counter

DEFAULT_WEIGHTS = {"kp": 1.0, "diff": 1.0, "src": 0.5}

MAX_ITERATIONS = 300


class NotEnoughQuestions(Exception):
    """配额凑不齐。带结构化缺口，供前端直接渲染。"""

    def __init__(self, shortage: dict[str, dict[str, int]]):
        self.shortage = shortage
        detail = "、".join(
            f"{t}缺 {v['missing']} 题（要 {v['want']}，有 {v['got']}）"
            for t, v in shortage.items())
        super().__init__(f"可用题目不足以填满配额：{detail}")


def _level_of(q) -> float:
    level = getattr(q, "difficulty_auto", None)
    if level is None:
        level = getattr(q, "difficulty", 3)
    return float(level)


def _level_bucket(q) -> int:
    return max(1, min(5, int(round(_level_of(q)))))


def _distribution_shares(distribution: dict | None) -> dict[int, float]:
    if not distribution:
        return {}
    total = sum(float(v) for v in distribution.values())
    if total <= 0:
        return {}
    return {int(k): float(v) / total for k, v in distribution.items()
            if float(v) > 0}


def kp_rarity_weights(pool: list) -> dict[str, float]:
    """每个知识点的稀缺度：`1 / 库内该知识点的题数`。

    冷门知识点优先，天然把覆盖拉高——这是「按知识点覆盖组卷」的低成本近似，
    不需要额外的覆盖约束求解。
    """
    counter: Counter[str] = Counter()
    for q in pool:
        for kp in (getattr(q, "knowledge_points", None) or []):
            counter[str(kp)] += 1
    return {kp: 1.0 / max(n, 1) for kp, n in counter.items()}


def question_weight(q, rarity: dict[str, float], target_difficulty: float,
                    used_sources: Counter,
                    distribution: dict[int, float] | None = None) -> float:
    """单题的抽取权重 = 知识点稀缺度 × 难度贴合 × 来源新鲜度。

    三项相乘而不是相加：任一项接近 0 时该题就该被压下去。例如一道题虽然
    知识点稀缺，但它所在的那本书已经出了 5 道题——相乘能让位给别的来源。

    给了 `distribution`（已归一的 `{难度档: 占比}`）时，难度贴合改为对该
    分布的加权相似度——这是「按难度分布组卷」在加权随机阶段的近似。
    """
    kps = getattr(q, "knowledge_points", None) or []
    if kps:
        kp_score = sum(rarity.get(str(kp), 0.0) for kp in kps) / len(kps)
    else:
        kp_score = 0.0

    level = _level_of(q)
    shares = _distribution_shares(distribution)
    if shares:
        diff_score = sum(share / (1.0 + abs(level - lv))
                         for lv, share in shares.items())
    else:
        diff_score = 1.0 / (1.0 + abs(level - target_difficulty))

    title = getattr(q, "_source_title", "") or ""
    src_score = 1.0 / (1.0 + used_sources.get(title, 0))

    return max(kp_score * diff_score * src_score, 1e-6)


def fill_weighted(group: list, n: int, rng: random.Random,
                  rarity: dict[str, float], target_difficulty: float,
                  used_sources: Counter,
                  distribution: dict[int, float] | None = None) -> list:
    """按权重不放回地抽 n 题。"""
    if n <= 0 or not group:
        return []
    if n >= len(group):
        return list(group)

    remaining = list(group)
    chosen = []
    shares = _distribution_shares(distribution) or None
    for _ in range(n):
        weights = [question_weight(q, rarity, target_difficulty, used_sources,
                                   distribution=shares)
                   for q in remaining]
        picked = rng.choices(remaining, weights=weights, k=1)[0]
        chosen.append(picked)
        remaining.remove(picked)
        title = getattr(picked, "_source_title", "") or ""
        used_sources[title] += 1
    return chosen


def violation(chosen: list, weights: dict | None = None,
              required_kps: list[str] | None = None,
              target_difficulty: float = 3.0,
              distribution: dict[int, float] | None = None) -> float:
    """违反度：未覆盖知识点数 + 难度偏离 + 同源超出。

    三项都归一到「越小越好」，加权求和。没有难度分布时用与**目标档**的
    平均绝对偏差而不是与自身均值——后者会奖励「全都一样难」，而组卷
    通常想要有梯度。给了 `distribution` 时，难度项改为实测分布与目标
    分布的 L1 距离（按题数归一）。
    """
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update(weights)

    levels = [_level_of(q) for q in chosen]
    shares = _distribution_shares(distribution)

    diff_penalty = 0.0
    if levels:
        if shares:
            n = len(chosen)
            counts = Counter(_level_bucket(q) for q in chosen)
            diff_penalty = sum(
                abs(counts.get(lv, 0) - share * n)
                for lv, share in shares.items()) / n
            diff_penalty += sum(
                c for lv, c in counts.items() if lv not in shares) / n
        else:
            diff_penalty = sum(abs(x - target_difficulty)
                               for x in levels) / len(levels)

    titles = Counter(getattr(q, "_source_title", "") or "" for q in chosen)
    src_penalty = sum(max(0, n - 1) for n in titles.values() if n)

    uncovered = 0.0
    if required_kps:
        uncovered = float(len(coverage_gaps(chosen, required_kps)))

    return (w["kp"] * uncovered + w["diff"] * diff_penalty
            + w["src"] * src_penalty)


def local_search(chosen: list, spare: list, rng: random.Random,
                 *, iterations: int = MAX_ITERATIONS,
                 weights: dict | None = None,
                 required_kps: list[str] | None = None,
                 target_difficulty: float = 3.0,
                 distribution: dict[int, float] | None = None) -> list:
    """爬山：随机换一题，违反度下降就接受。

    `chosen` 是已选题目，`spare` 是可替换的备选（同题型池里没被选中的）。
    题量 ≤ 30 时 300 次迭代足够收敛，且单次代价极低。
    """
    if not chosen or not spare:
        return chosen

    shares = _distribution_shares(distribution) or None
    best = list(chosen)
    best_score = violation(best, weights, required_kps, target_difficulty,
                           distribution=shares)
    for _ in range(iterations):
        i = rng.randrange(len(best))
        j = rng.randrange(len(spare))
        trial = list(best)
        trial[i] = spare[j]
        score = violation(trial, weights, required_kps, target_difficulty,
                          distribution=shares)
        if score < best_score:
            best, best_score = trial, score
    return best


def global_local_search(chosen_by_type: dict[str, list], pool: dict,
                        rng: random.Random, *,
                        iterations: int = MAX_ITERATIONS,
                        weights: dict | None = None,
                        required_kps: list[str] | None = None,
                        target_difficulty: float = 3.0,
                        distribution: dict[int, float] | None = None
                        ) -> dict[str, list]:
    """跨题型的整卷局部搜索：交换限于同题型内，违反度按整卷计算。

    `local_search` 每次只看一种题型，无法表达「整卷难度分布」「跨题型
    知识点覆盖」「整卷避免同源」这些整卷级目标。这里在保持各题型配额
    不变的前提下随机替换，按整卷违反度决定是否接受。
    """
    shares = _distribution_shares(distribution) or None
    best = {qt: list(items) for qt, items in chosen_by_type.items()}
    spare_by_type = {
        qt: [q for q in pool.get(qt, []) if q not in best.get(qt, [])]
        for qt in best if best.get(qt)
    }
    movable = [qt for qt in best if best[qt] and spare_by_type.get(qt)]
    if not movable:
        return best

    def score(state: dict[str, list]) -> float:
        flat = [q for items in state.values() for q in items]
        return violation(flat, weights, required_kps, target_difficulty,
                         distribution=shares)

    best_score = score(best)
    for _ in range(iterations):
        qt = rng.choice(movable)
        i = rng.randrange(len(best[qt]))
        j = rng.randrange(len(spare_by_type[qt]))
        trial = {k: list(v) for k, v in best.items()}
        trial[qt][i] = spare_by_type[qt][j]
        trial_score = score(trial)
        if trial_score < best_score:
            best, best_score = trial, trial_score
    return best


def solve(pool: dict, targets: dict, *, rng: random.Random,
          target_difficulty: float = 3.0,
          weights: dict | None = None,
          required_kps: list[str] | None = None,
          allow_short: bool = False,
          distribution: dict[int, int] | None = None) -> dict:
    """按配额求解，返回 `{题型: [题目]}`。

    不足时：`allow_short=False`（默认）抛 `NotEnoughQuestions` 带结构化缺口；
    `allow_short=True` 时降级返回已抽到的部分。

    `distribution` 是目标难度分布（`{1..5: 题数}`，会按比例归一）：
    加权随机时按分布贴合度加权，最终按整卷做局部搜索，按与目标分布的
    L1 距离等违反度降分。
    """
    shortage: dict[str, dict[str, int]] = {}
    result: dict[str, list] = {}
    shares = _distribution_shares(distribution) or None

    all_pool = [q for items in pool.values() for q in items]
    rarity = kp_rarity_weights(all_pool)
    used_sources: Counter = Counter()

    for qtype, want in targets.items():
        if want <= 0:
            continue
        group = list(pool.get(qtype, []))
        chosen = fill_weighted(group, want, rng, rarity, target_difficulty,
                               used_sources, distribution=shares)
        if len(chosen) < want:
            shortage[qtype] = {"want": want, "got": len(chosen),
                               "missing": want - len(chosen)}
        result[qtype] = chosen

    if shortage and not allow_short:
        raise NotEnoughQuestions(shortage)

    for qtype, chosen in result.items():
        pool_left = [q for q in pool.get(qtype, []) if q not in chosen]
        result[qtype] = local_search(
            chosen, pool_left, rng, weights=weights,
            required_kps=None, target_difficulty=target_difficulty,
            distribution=None)

    result = global_local_search(
        result, pool, rng, weights=weights, required_kps=required_kps,
        target_difficulty=target_difficulty, distribution=shares)

    return result


def coverage_gaps(chosen: list, required: list[str]) -> list[str]:
    """必需知识点里还没被覆盖的那些。"""
    seen: set[str] = set()
    for q in chosen:
        seen.update(str(kp) for kp in
                    (getattr(q, "knowledge_points", None) or []))
    return [kp for kp in required if kp not in seen]
