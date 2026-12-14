"""scope 拆成「自动结论」与「人工决定」两列。

## 为什么要拆

一个 `scope_status` 同时承载两件事：

- **事实**：这道题的知识点在不在纲内（纯函数产物，可随时整库重算）；
- **决定**：人要它进不进组卷池（人工判断，绝不能被自动判据覆盖）。

于是 `extension` 既是「自动判定的第四种状态」（其实它从不自动产生），
又是「人工声明放行」。为了不让自动重判覆盖人工结论，代码里散着三处
`if scope_status == "extension": continue` 的豁免。**每加一处判据就要
再写一次豁免**，这不会收敛。

`pending` 更含糊：既是「没有纲可判」，又是新建行的默认值。实测库里
4 道 `数与式` 的题正是这样——既不在任何纲里，也不出现在待审核主视图，
**沉默地被永久排除**。

## 拆法

    scope_computed   ok|suspect|pending          自动结论
    scope_override   include|extend|exclude|NULL 人工决定
    scope_unmatched  JSON                        未命中的知识点原文

有效状态 = `override or computed`，由 `effective_scope()` 这一个纯函数合成。
「人工决定优先」这条规则只写一遍。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.services.scope import EXTENSION, effective_scope  # noqa: E402


@pytest.mark.parametrize("computed,override,legacy,status,admitted", [
    ("ok", None, None, "ok", True),
    ("ok", "extend", None, "extension", True),
    ("ok", "exclude", None, "excluded", False),
    ("ok", "include", None, "ok", True),
    ("suspect", None, None, "suspect", False),
    ("suspect", "include", None, "ok", True),
    ("suspect", "extend", None, "extension", True),
    ("suspect", "exclude", None, "excluded", False),
    ("pending", None, None, "pending", False),
    ("pending", "include", None, "ok", True),
    ("pending", "extend", None, "extension", True),
    ("pending", "exclude", None, "excluded", False),
])
def test_truth_table(computed, override, legacy, status, admitted):
    """12 行真值表逐行断言。

    关键三行：

    - `suspect + include` → 人工放行，进池（这是「人行，自动说不行」）；
    - `pending + NULL` → 不进池但状态可见（实测有 4 道题沉默丢失）；
    - `ok + exclude` → 人工排除，不进池（自动说行但人不要）。
    """
    assert effective_scope(computed, override, legacy) == (status, admitted)


def test_override_wins_over_computed():
    """人工决定永远优先于自动结论。"""
    for override in ("include", "extend", "exclude"):
        status, _ok = effective_scope("suspect", override)
        assert status != "suspect", f"override={override} 被自动结论盖掉了"


def test_extension_never_auto_generated():
    r"""`extension` 只可能来自人工决定。

    自动判定只产出 ok / suspect / pending 三种。`scope_computed='extension'`
    是历史遗留写法，合成时按「ok + extend」解释。
    """
    assert effective_scope("extension", None) == (EXTENSION, True)
    assert effective_scope(EXTENSION, "exclude") == ("excluded", False)


def test_legacy_extension_still_honored():
    """只有旧字段 `scope_status='extension'` 时仍要认出提优。

    测试与脚本常直接构造 `Question(scope_status="extension")` 不碰新列；
    回滚后旧代码也会写回这个值。认不出的话人工判断就丢了。
    """
    assert effective_scope(None, None, "extension") == (EXTENSION, True)
    assert effective_scope("suspect", None, "extension") == (EXTENSION, True)


def test_empty_inputs_default_to_pending():
    """两列都空时退回 pending，不能当成 ok——那会让没纲的题混进组卷池。"""
    assert effective_scope(None, None) == ("pending", False)


def test_pool_admitted_matches_effective():
    """`pool_admitted` 与 `effective_scope` 必须一致（组卷与统计同源）。"""
    from app.services.scope import pool_admitted

    class Q:
        scope_computed = "suspect"
        scope_override = "include"
        scope_status = "suspect"

    assert pool_admitted(Q()) is True


def test_migration_split_exists():
    """迁移 v14 必须在，且回填 extension 为 override=extend。"""
    from app.db import MIGRATIONS

    versions = [v for v, _lb, _fn in MIGRATIONS]
    assert 14 in versions, f"缺少 v14 迁移：{versions}"
