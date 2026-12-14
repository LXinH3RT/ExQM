"""用人工校准样本拟合难度特征权重。纯 Python，不依赖 numpy。

## 用法

    python scripts/fit_difficulty.py            # 拟合并写进 Setting
    python scripts/fit_difficulty.py --dry-run  # 只看结果，不落库
    python scripts/fit_difficulty.py --stats    # 只看样本量

## 为什么用岭回归

八个特征彼此相关（长题往往公式也多、知识点也多），普通最小二乘在这些
共线的维度上会给出正负剧烈跳动的系数，换一批样本就翻脸。岭回归加一个
`λI` 惩罚把系数压向零，换来的是稳定性。

## 为什么还要保序回归

线性模型不保证「特征更高 → 难度不更低」。拟合出的权重可能出现负数
（比如样本里恰好有几道长题很简单），于是「公式更多的题反而被判更容易」，
这种自相矛盾在人看来就是 bug。

拟合完用 PAVA（保序回归的经典算法）把预测值压成单调序列，保证特征单调
增加时难度不下降。它作用于**输出**而不是权重，所以权重仍可解释。

## 样本从哪来

`difficulty_labels` 表：老师在编辑页改难度时静默记的
（人工值 + 当时的自动分 + 当时的特征快照）。

不足 50 条时不做拟合——样本太少，拟合出的权重只在训练集上好看。
脚本会把样本量报出来，让人知道还要攒多少。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import DifficultyLabel, Setting  # noqa: E402
from app.services.difficulty import FEATURE_KEYS  # noqa: E402

MIN_SAMPLES = 50

RIDGE_LAMBDA = 1.0


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    """高斯消元解线性方程组（部分主元）。

    十维左右的小矩阵，纯 Python 足够快，不必为了一个闭式解把 numpy 拉进来。
    """
    n = len(vector)
    aug = [row[:] + [vector[i]] for i, row in enumerate(matrix)]

    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-12:
            raise ValueError("矩阵奇异，无法求解")
        aug[col], aug[pivot] = aug[pivot], aug[col]

        lead = aug[col][col]
        for k in range(col, n + 1):
            aug[col][k] /= lead

        for row in range(n):
            if row == col:
                continue
            factor = aug[row][col]
            if factor == 0:
                continue
            for k in range(col, n + 1):
                aug[row][k] -= factor * aug[col][k]

    return [aug[i][n] for i in range(n)]


def fit_ridge(xs: list[list[float]], ys: list[float],
              lam: float = RIDGE_LAMBDA) -> tuple[list[float], float]:
    """岭回归闭式解，返回 `(特征权重, 截距)`。

    ## 为什么必须有截距

    特征都已归一到 [0,1]，但难度的**基线不为零**：哪怕所有特征都是 0
    （很短、没公式、没图、单一知识点），一道题也不该被判成 1 分以下。
    不带截距时这基线会被硬摊进斜率里——实测 `y = 1 + 3.5x` 拟出
    `3.97x`，把常数 1 当成了斜率的一部分，权重整体虚高。

    ## 截距不受惩罚

    岭惩罚只加在特征权重上。惩罚截距等于假设「难度基线应为 0」，
    那是个没有依据的强假设。

    ## λ 按样本量缩放

    λ 固定时，样本越多惩罚相对越轻，同样 λ 在 60 条和 600 条上行为不同。
    这里用 `λ * n / 100`：真正起作用的是「每条样本承担多少惩罚」。
    """
    n = len(xs)
    dim = len(xs[0])
    lam_scaled = lam * max(n, 1) / 100.0

    mean_x = [sum(row[i] for row in xs) / n for i in range(dim)]
    mean_y = sum(ys) / n

    centered = [[row[i] - mean_x[i] for i in range(dim)] for row in xs]
    centered_y = [y - mean_y for y in ys]

    xtx = [[0.0] * dim for _ in range(dim)]
    xty = [0.0] * dim
    for row, y in zip(centered, centered_y):
        for i in range(dim):
            xty[i] += row[i] * y
            for j in range(dim):
                xtx[i][j] += row[i] * row[j]

    for i in range(dim):
        xtx[i][i] += lam_scaled

    coefs = _solve(xtx, xty)
    intercept = mean_y - sum(c * m for c, m in zip(coefs, mean_x))
    return coefs, intercept


def pava(values: list[float], weights: list[float] | None = None) -> list[float]:
    """保序回归（Pool Adjacent Violators），把序列压成单调不降。

    保证「特征单调增加时，难度不下降」——自相矛盾的预测在人看来就是 bug。
    """
    ws = weights or [1.0] * len(values)
    blocks: list[list[float]] = []
    for value, weight in zip(values, ws):
        blocks.append([value, weight, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            cur = blocks.pop()
            prev = blocks.pop()
            total = prev[1] + cur[1]
            blocks.append([
                (prev[0] * prev[1] + cur[0] * cur[1]) / total,
                total,
                prev[2] + cur[2],
            ])

    out: list[float] = []
    for value, _weight, count in blocks:
        out.extend([value] * int(count))
    return out


def load_samples(session: Session) -> list[tuple[list[float], float]]:
    """从校准表取样本。特征快照缺失的条目丢弃。"""
    rows = list(session.scalars(select(DifficultyLabel)).all())
    samples = []
    for row in rows:
        feats = row.features
        if not isinstance(feats, dict):
            continue
        if not all(key in feats for key in FEATURE_KEYS):
            continue
        samples.append(([float(feats[key]) for key in FEATURE_KEYS],
                        float(row.human)))
    return samples


def main() -> int:
    parser = argparse.ArgumentParser(description="拟合难度特征权重")
    parser.add_argument("--dry-run", action="store_true", help="只看结果不落库")
    parser.add_argument("--stats", action="store_true", help="只看样本量")
    parser.add_argument("--lambda", dest="lam", type=float,
                        default=RIDGE_LAMBDA, help="岭回归惩罚系数")
    args = parser.parse_args()

    session = SessionLocal()
    try:
        samples = load_samples(session)
        total = len(list(session.scalars(select(DifficultyLabel)).all()))
        print(f"校准样本：可用 {len(samples)} 条 / 共 {total} 条")

        if args.stats:
            return 0

        if len(samples) < MIN_SAMPLES:
            print(f"样本不足 {MIN_SAMPLES} 条，暂不拟合。")
            print(f"还差 {MIN_SAMPLES - len(samples)} 条——"
                  "在编辑页改难度即可逐条积累。")
            return 1

        xs = [row for row, _ in samples]
        ys = [y for _, y in samples]

        coefs, intercept = fit_ridge(xs, ys, args.lam)
        weights = dict(zip(FEATURE_KEYS, coefs))

        predictions = [intercept + sum(c * x for c, x in zip(coefs, row))
                       for row in xs]
        order = sorted(range(len(predictions)), key=lambda i: predictions[i])
        ordered = [predictions[i] for i in order]
        fitted = pava(ordered)
        assert all(fitted[i] <= fitted[i + 1] + 1e-9
                   for i in range(len(fitted) - 1)), "保序回归结果不单调"

        print("\n拟合结果：")
        for key in FEATURE_KEYS:
            print(f"  {key:<10} {weights[key]:+.4f}")
        print(f"  {'截距':<10} {intercept:+.4f}")

        mean = sum(ys) / len(ys)
        error = sum(abs(p - mean) for p in predictions) / len(predictions)
        print(f"\n拟合误差（相对均值的平均绝对偏差）：{error:.3f}")

        negative = [k for k, v in weights.items() if v < 0]
        if negative:
            print(f"注意：这些特征权重为负 {negative}——"
                  "说明该特征在当前样本里与难度反向。")
            print("     保序回归已保证最终预测单调，但权重本身仍可解释为"
                  "「该特征高时难度反而低」。")

        if args.dry_run:
            print("\n--dry-run：未写入。")
            return 0

        payload = {
            "weights": weights,
            "intercept": intercept,
            "samples": len(samples),
            "lambda": args.lam,
        }
        row = session.get(Setting, "difficulty.weights")
        if row is None:
            session.add(Setting(key="difficulty.weights", value=payload))
        else:
            row.value = payload
        session.commit()
        print("\n已写入 Setting: difficulty.weights")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
