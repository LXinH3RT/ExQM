"""测试建库必须走完整迁移，不能裸 `create_all`。

## 为什么这条守卫必要

部分不变式**只存在于迁移里**，不在声明式模型中。最典型的是
`uq_source_slot`——「题号在同一文档内唯一」的唯一保证来源，模型侧刻意
不重复声明（否则两处会漂移）。

用 `create_all` 建库的测试里这条索引**根本不存在**，于是「题号撞车」
「重导对齐」这类用例测不出真东西：它们看起来在测，实际什么都没验。
审查报告称这种覆盖为「假象」，是准确的。

## 怎么守

扫源码文本：任何 test 模块都不该再出现 `Base.metadata.create_all`。
比逐个 fixture 检查更直接，也不会因为新增测试文件而漏掉。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TESTS = ROOT / "apps" / "api" / "tests"

sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(TESTS))


def test_no_test_uses_bare_create_all():
    """任何 test 模块都不该用 `Base.metadata.create_all` 建库。

    本文件自己除外：它的 docstring 必须提到这个写法才能解释清楚在防什么。
    """
    offenders = []
    for path in sorted(TESTS.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"'):
                continue
            if "metadata.create_all" in line:
                offenders.append(f"{path.name}:{line_no}")
    assert not offenders, (
        "这些地方用裸 create_all 建库，会漏掉只在迁移里存在的不变式"
        f"（如 uq_source_slot）：{offenders}。改用 conftest.build_migrated_db。")


def test_helper_builds_full_schema(tmp_path):
    """辅助函数必须真的跑完全部迁移，产出与生产一致的 schema。"""
    from sqlalchemy import create_engine, text

    from conftest import build_migrated_db
    from app.db import SCHEMA_VERSION

    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}")
    version = build_migrated_db(engine)
    assert version == SCHEMA_VERSION

    with engine.connect() as conn:
        names = {r[0] for r in conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type='index'"))}
        assert "uq_source_slot" in names, (
            "uq_source_slot 没建出来——这条索引是「题号同文档内唯一」的"
            "唯一保证来源，测试里缺了它，撞车类用例就是空跑")

        cols = {r[1] for r in conn.execute(
            text("PRAGMA table_info(questions)"))}
        for name in ("answer_images", "answer_crops", "difficulty_auto"):
            assert name in cols, f"迁移没补上 {name} 列"
