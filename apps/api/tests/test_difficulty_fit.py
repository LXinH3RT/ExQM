"""难度权重拟合：岭回归与保序回归的数学正确性。

## 为什么这些数学要单独测

拟合脚本一旦算错，产出的权重会静默污染后续所有难度计算，而且**不会报错**
——组卷照常出卷，只是难度分是错的。这类错误最难发现，必须由数值测试守住。

这一组验的是「已知答案」的合成数据：`y = 1 + 3.5·x1`，x2 是纯噪声。
拟合结果应当恢复出斜率 3.5、截距 1、噪声系数≈0。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

from fit_difficulty import fit_ridge, pava  # noqa: E402


def test_ridge_recovers_known_slope_and_intercept():
    """恢复 `y = 1 + 3.5·x1`（x2 是噪声）。

    没截距时这条会失败：常数 1 被摊进斜率，拟出 3.97 而不是 3.5。
    """
    xs, ys = [], []
    for i in range(60):
        x1 = i / 60.0
        x2 = ((i * 37) % 60) / 60.0
        xs.append([x1, x2])
        ys.append(1 + 3.5 * x1)

    coefs, intercept = fit_ridge(xs, ys)
    assert coefs[0] == pytest.approx(3.5, abs=0.4)
    assert abs(coefs[1]) < 0.3, f"噪声特征被拟出 {coefs[1]}"
    assert intercept == pytest.approx(1.0, abs=0.25)


def test_ridge_handles_collinearity():
    """两个完全相同特征时，系数和仍应接近真实总斜率，且不发散。

    普通最小二乘在这里会给出正负剧烈跳动的解（如 50 和 -46.5）。
    """
    xs = [[i / 60.0, i / 60.0] for i in range(60)]
    ys = [1 + 3.5 * i / 60.0 for i in range(60)]

    coefs, _intercept = fit_ridge(xs, ys)
    assert sum(coefs) == pytest.approx(3.5, abs=0.4)
    assert all(abs(c) < 5 for c in coefs), f"系数发散：{coefs}"


def test_ridge_singular_matrix_raises():
    """全零设计矩阵要明确报错，不能静默返回垃圾值。"""
    xs = [[0.0, 0.0] for _ in range(5)]
    ys = [1.0, 2.0, 3.0, 4.0, 5.0]
    with pytest.raises(ValueError, match="奇异"):
        fit_ridge(xs, ys, lam=0.0)


@pytest.mark.parametrize("raw,expected", [
    ([3, 1, 2, 5, 4], [2.0, 2.0, 2.0, 4.5, 4.5]),
    ([1, 2, 3], [1.0, 2.0, 3.0]),
    ([5, 4, 3, 2, 1], [3.0, 3.0, 3.0, 3.0, 3.0]),
    ([2, 2, 2], [2.0, 2.0, 2.0]),
])
def test_pava(raw, expected):
    """保序回归把序列压成单调不降，保持块均值。"""
    assert pava([float(x) for x in raw]) == pytest.approx(expected)


def test_pava_output_is_monotonic():
    """任意输入下输出都必须单调——这是它的用途。"""
    import random

    random.seed(42)
    values = [float(random.randint(1, 5)) for _ in range(40)]
    out = pava(values)
    assert all(out[i] <= out[i + 1] + 1e-9 for i in range(len(out) - 1))
    assert sum(out) == pytest.approx(sum(values)), "总和不该变"


def test_pava_preserves_length():
    """块合并后长度不能变，否则与样本对不上。"""
    assert len(pava([3.0, 1.0, 2.0])) == 3
    assert pava([]) == []
