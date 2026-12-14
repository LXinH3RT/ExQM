"""难度量化：特征提取与百分位映射。

## 这组测试对应的问题

`difficulty` 原本是拆解端凭感觉打的 1–5 星，全仓没有特征、权重或校准代码。
实测本地库 103 题里 `3` 占 46.6%（48 道）——「不知道该给几星，写个中间值」。

新增的 `services/difficulty.py` 把它变成推导量：从已有字段算 8 个可复现
特征，再按 (科目, 题型) 分桶做百分位映射。本组测试钉住两件事：

1. 特征算得对（纯函数，同输入同输出）；
2. 映射不会把分布压回「全挤中间」——那正是要修的毛病。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.services import difficulty as diff  # noqa: E402


class FakeQuestion:
    """够 `extract_features` 用的最小对象。"""

    def __init__(self, stem="", stem_html=None, images=None,
                 knowledge_points=None, grade=9, semester="上册",
                 q_type="单选题", subject="数学", difficulty=3, id=1):
        self.stem = stem
        self.stem_html = stem_html
        self.images = images or []
        self.knowledge_points = knowledge_points or []
        self.grade = grade
        self.semester = semester
        self.q_type = q_type
        self.subject = subject
        self.difficulty = difficulty
        self.id = id


def feats(**kwargs) -> dict:
    return diff.extract_features(FakeQuestion(**kwargs))


def test_all_features_present_and_normalized():
    """八个特征齐全，且都落在 [0, 1]。

    越界值会让加权求和失去可比性，一次就能看出。
    """
    got = feats(stem="求解 $x^2=1$", images=[{"path": "a.png"}],
                knowledge_points=["一元二次方程"])
    assert set(got) == set(diff.FEATURE_KEYS)
    for key, value in got.items():
        assert 0.0 <= value <= 1.0, f"{key} 越界：{value}"


def test_longer_stem_scores_higher():
    """长题偏难：字符数是最直接的信号。"""
    short = feats(stem="求值")
    long = feats(stem="已知函数 $f(x)$ 在区间上的性质，" * 5)
    assert long["len"] > short["len"]


def test_formula_density():
    """公式对数越多，math 越高；单个 `$` 不算公式。"""
    none = feats(stem="没有公式的一句话")
    one = feats(stem="求 $x+1$ 的值")
    many = feats(stem="$a$ $b$ $c$ $d$ $e$ $f$ $g$")
    assert none["math"] == 0.0
    assert 0 < one["math"] < many["math"]


def test_unpaired_dollar_is_not_a_formula():
    """`价格 $5` 这种不成对的 `$` 不能被算成公式。"""
    got = feats(stem="价格 $5 元，求差价")
    assert got["math"] == 0.0


@pytest.mark.parametrize("stem,count", [
    ("（1）求证… （2）求…", 2),
    ("①②两个小问", 2),
    ("(1) 第一问\n(2) 第二问\n(3) 第三问", 3),
    ("没有小问", 0),
])
def test_sub_question_counting(stem, count):
    """小问有两种写法：`(1)` 与 `①`。"""
    assert diff.count_sub_questions(stem) == count


def test_sub_question_takes_max_not_sum():
    """同一道题两种写法并存时取较大值，不相加。

    不同拆解源写法不一，可能既有 `(1)` 又有 `①` 表达同一层小问。
    相加会把 2 个小问算成 4 个，难度虚高。
    """
    assert diff.count_sub_questions("（1）求证 ① 条件") == 1


def test_image_indicator():
    """含图 → 1.0，无图 → 0.0。"""
    assert feats(stem="如图", images=[{"path": "x.png"}])["img"] == 1.0
    assert feats(stem="如图")["img"] == 0.0


def test_cognitive_verbs():
    """证明/探究/分类讨论属高层级；纯计算题不该命中。"""
    plain = feats(stem="计算 $2+3$")
    proof = feats(stem="求证：$AB=CD$，并探究是否存在最值")
    assert plain["cog"] == 0.0
    assert proof["cog"] > plain["cog"]


def test_more_knowledge_points_scores_higher():
    one = feats(knowledge_points=["A"])
    four = feats(knowledge_points=["A", "B", "C", "D"])
    assert four["nkp"] > one["nkp"]


def test_cross_stage_knowledge_raises_stage_feature():
    """引用更早学段的知识点 = 综合题。

    `kp_stage` 回调返回知识点首次出现的学段键；题目自身是九年级上册
    （stage_key = 9*2+0 = 18），引用七年级上册（14）时差 4。
    """
    q = FakeQuestion(stem="综合题", grade=9, semester="上册",
                     knowledge_points=["整式乘除"])
    early = diff.extract_features(q, kp_stage=lambda kp: 14)
    same = diff.extract_features(q, kp_stage=lambda kp: 18)
    missing = diff.extract_features(q)
    assert early["stage"] > same["stage"]
    assert missing["stage"] == 0.5, "拿不到信息时取中性值，不臆造"


def test_kp_median_feature():
    """同知识点历史难度越高，该特征越高；没有历史时取中性 0.5。"""
    q = FakeQuestion(knowledge_points=["A"])
    high = diff.extract_features(q, kp_median=lambda kp: 5.0)
    low = diff.extract_features(q, kp_median=lambda kp: 1.0)
    none = diff.extract_features(q, kp_median=lambda kp: None)
    assert high["kp_median"] > low["kp_median"]
    assert none["kp_median"] == 0.5


def test_raw_score_is_weighted_sum():
    """等权时 raw 是特征均值。"""
    f = {key: 1.0 for key in diff.FEATURE_KEYS}
    assert diff.raw_score(f) == pytest.approx(1.0)
    f0 = {key: 0.0 for key in diff.FEATURE_KEYS}
    assert diff.raw_score(f0) == pytest.approx(0.0)


def test_percentile_rank_midpoint():
    """全同值时返回 0.5，不能判成「全最难」或「全最容易」。"""
    assert diff.percentile_rank([0.5, 0.5, 0.5], 0.5) == pytest.approx(0.5)


def test_percentile_rank_extremes():
    values = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert diff.percentile_rank(values, 1.0) < 0.2
    assert diff.percentile_rank(values, 5.0) > 0.8


def test_percentile_rank_empty_bucket():
    """空桶返回中点，不抛异常。"""
    assert diff.percentile_rank([], 0.3) == 0.5


@pytest.mark.parametrize("pct,expected", [
    (0.0, 1), (0.124, 1), (0.125, 2), (0.374, 2), (0.375, 3),
    (0.624, 3), (0.625, 4), (0.874, 4), (0.875, 5), (1.0, 5),
])
def test_to_scale_covers_all_five_levels(pct, expected):
    """五个档次都必须可达。

    早先写的是 `1 + floor(4 * pct)`。中点百分位最高只能到 `(n-0.5)/n`
    （30 题时 0.983），`1 + floor(3.93) = 4`——**第 5 档永远取不到**。
    实测 103 道题映射完只剩 2/3/4 三档。
    """
    assert diff.to_scale(pct) == expected


def test_to_scale_clamps_out_of_range():
    """越界的百分位要钳住，不能返回 0 或 6。"""
    assert diff.to_scale(-0.5) == 1
    assert diff.to_scale(1.5) == 5


def test_large_bucket_is_not_shrunk():
    """桶够大时完全信实测——收缩会把真实的两端剪掉。

    实测 K=20 时分布退化成「2:31 / 3:41 / 4:31」，1 与 5 消失；
    不收缩时是「1:13 / 2:25 / 3:26 / 4:24 / 5:15」，与人工分布形状接近。
    """
    assert diff.blend_with_prior(0.05, 45) == pytest.approx(0.05)
    assert diff.blend_with_prior(0.95, 45) == pytest.approx(0.95)


def test_tiny_bucket_is_shrunk_toward_middle():
    """桶极小时往中间收缩：3 道题摊成 1/3/5 是抽样噪声，不是难度。"""
    shrunk = diff.blend_with_prior(0.95, 3)
    assert 0.5 < shrunk < 0.95, shrunk


def test_empty_bucket_returns_middle():
    """完全没有同类题时，承认「不知道」。"""
    assert diff.blend_with_prior(0.9, 0) == pytest.approx(0.5)


def test_distribution_is_not_collapsed():
    """整条管线不能把分布压回「全挤中间」——那正是要修的毛病。

    构造一批难度递增的题，跑完整映射后至少要有 4 个不同档次。
    这条是回归守卫：任何改动若让分布重新塌陷都会被抓出来。
    """
    levels = set()
    stems = []
    for i in range(40):
        stems.append("$x$" * (i % 8) + "证明探究" * (i % 4))
    raws = []
    for stem in stems:
        f = feats(stem=stem, images=[] if len(stem) < 20 else [{"path": "a"}],
                  knowledge_points=["A"] * (1 + len(stem) % 4))
        raws.append(diff.raw_score(f))

    for raw in raws:
        pct = diff.percentile_rank(raws, raw)
        blended = diff.blend_with_prior(pct, len(raws))
        levels.add(diff.to_scale(blended))

    assert len(levels) >= 4, f"只映射出 {sorted(levels)} 档，分布塌陷了"
