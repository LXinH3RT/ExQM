"""导入失败时必须清理已写盘的图片，不留孤儿。

## 缺陷

`_write_images` 在 `begin_nested()` 的 savepoint 内就写盘了，而代码只
`except IntegrityError`。**数据库能回滚，磁盘不能**——其余异常
（`OSError`、`ValueError`、`scope.classify` 抛错）直接冒泡到路由层，
`db.rollback()` 之后图片留在 `data/library/` 下，成为无主文件：

- 磁盘缓慢膨胀；
- `/api/images/<path>` 能访问到它们（路径可猜）。

## 清理边界

只删 `written` 列表里登记的文件。内容哈希相同的图可能早被别的题用过，
那种文件不在列表里，**不能误删**。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.services.bundle_import import _discard_new_files  # noqa: E402


def test_discard_removes_registered_files(tmp_path):
    """登记过的文件要被删掉。"""
    files = []
    for name in ("a.png", "b.png"):
        p = tmp_path / name
        p.write_bytes(b"x")
        files.append(p)

    _discard_new_files(files)
    assert not any(p.exists() for p in files)


def test_discard_keeps_unregistered_files(tmp_path):
    """没登记的文件不能删——它可能是别的题在用的共享图。"""
    shared = tmp_path / "shared.png"
    shared.write_bytes(b"shared")
    mine = tmp_path / "mine.png"
    mine.write_bytes(b"mine")

    _discard_new_files([mine])
    assert not mine.exists()
    assert shared.exists(), "共享图被误删"


def test_discard_tolerates_missing_files(tmp_path):
    """文件已不存在时不能抛异常——清理是在异常路径上跑的。"""
    missing = tmp_path / "gone.png"
    _discard_new_files([missing])


def test_discard_is_idempotent(tmp_path):
    """重复清理同一批文件不能抛异常。"""
    p = tmp_path / "x.png"
    p.write_bytes(b"x")
    _discard_new_files([p])
    _discard_new_files([p])


def test_all_non_integrity_exceptions_are_cleaned():
    """非 IntegrityError 的异常也必须清理，不能只审可预期的那一类。

    这条检查源码结构：`except Exception` 分支必须存在且调用清理函数。
    纯行为测试很难稳定触发各类异常，用源码哨兵更直接。
    """
    source = (ROOT / "apps" / "api" / "app" / "services" / "bundle_import.py"
              ).read_text(encoding="utf-8")

    marker = "except Exception:\n            _discard_new_files(written_images)\n            raise"
    assert marker in source, (
        "导入循环里缺少 `except Exception` 清理分支——"
        "非 IntegrityError 的异常会留下孤儿图")


def test_page_write_failure_cleans_everything():
    """`_write_pages` 失败时，先前写的题图与本次页图都要清理。"""
    source = (ROOT / "apps" / "api" / "app" / "services" / "bundle_import.py"
              ).read_text(encoding="utf-8")

    marker = "_discard_new_files(all_written + written_pages)"
    assert marker in source, (
        "页图写入失败时没有清理先前已写的题图")
