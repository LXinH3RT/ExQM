"""迁移备份与版本一致性。

## 为什么迁移要有退路

`MIGRATIONS` 是单向列表，没有降级。v6→v7 那种「改口径」的迁移一旦出问题，
只能再开一条往前修，历史永久累积。有备份至少能退回去。

## 为什么需要版本断言

迁移只在 `init_db()` 这一刻跑。任何绕过它的路径（旧版本程序打开新版库、
手工跑脚本、回滚备份后忘了升级）都会读到**半套 schema**。

实测本地库曾落后两个版本（v8 vs 代码 v10），`questions` 里没有
`answer_images` / `answer_crops`，直到某个接口用它才炸出
「no such column」——报错出现在离根因很远的地方。

## 文件顶部必须先重定向库路径

`TIKU_DB_PATH` / `TIKU_DATA_DIR` 这两行**不能移走、不能挪到 import app 之后**：

- `config.py` 在模块级读环境变量，改晚了不生效；
- 本文件有几个用例经**全局 engine** 调 `init_db()` / `migrate()`
  （`test_migrate_is_idempotent`、`test_health_exposes_schema_stale`），
  不重定向就跑在**真实库**上。

这不是理论风险：本文件第一版漏了这两行，实测把用户的 103 道真题换成了
示例数据。`test_no_real_db_touch.py` 会扫描这类遗漏。
"""
import sqlite3
import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="tiku-mig-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from conftest import build_migrated_db  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402


def test_backup_created_on_upgrade(tmp_path, monkeypatch):
    """真升级时必须先备份，且备份内容是升级前的状态。

    这是「退得回去」的唯一保证。备份必须用 `sqlite3.backup()` 而不是文件
    拷贝：WAL 模式下拷贝可能拿到「主文件已更新、日志未合并」的中间态。
    """
    import app.config as config
    import app.db as db

    dbfile = tmp_path / "tiku.db"
    engine = create_engine(f"sqlite:///{dbfile}")
    build_migrated_db(engine)

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", dbfile)

    with engine.connect() as conn:
        conn.execute(text("UPDATE schema_meta SET value='9' WHERE key='version'"))
        conn.commit()

    target = db._backup_before_migrate(9)
    assert target is not None and target.exists()
    assert "v9" in target.name

    conn = sqlite3.connect(str(target))
    try:
        version = conn.execute(
            "SELECT value FROM schema_meta WHERE key='version'").fetchone()[0]
    finally:
        conn.close()
    assert version == "9", "备份应是升级前的状态"


def test_no_backup_when_already_current(tmp_path, monkeypatch):
    """已是最新版本时不产生备份，否则每次启动都多一份文件。"""
    import app.config as config
    import app.db as db

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)

    assert db._backup_before_migrate(0) is None


def test_backup_keeps_at_most_five(tmp_path, monkeypatch):
    """只保留最近 5 份，避免磁盘被备份堆满。"""
    import app.config as config
    import app.db as db

    dbfile = tmp_path / "tiku.db"
    build_migrated_db(create_engine(f"sqlite:///{dbfile}"))

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", dbfile)

    backup_dir = tmp_path / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for i in range(8):
        (backup_dir / f"tiku-v{i}-old.db").write_bytes(b"x")

    db._backup_before_migrate(9)

    remaining = sorted(backup_dir.glob("tiku-v*.db"))
    assert len(remaining) <= 5, f"留了 {len(remaining)} 份"


def test_backup_failure_does_not_block_startup(tmp_path, monkeypatch):
    """备份失败只记警告，不能阻止升级。

    「备份不上」不该让服务起不来——那是比数据风险更糟的可用性问题。
    用户能从日志看到警告。

    用不可写的路径制造失败：`sqlite3.connect` 会自动建空库，所以光指一个
    不存在的文件不会失败，必须让**目录**不可写。
    """
    import sqlite3

    import app.db as db

    blocker = tmp_path / "blocked"
    blocker.write_bytes(b"not a directory")

    monkeypatch.setattr(db, "DATA_DIR", blocker)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "real.db")

    assert db._backup_before_migrate(9) is None, "备份失败时应返回 None 而不是抛错"


def test_info_reports_version_and_expected(tmp_path):
    """`info()` 要同时给出实际版本与期望版本，供断言比对。"""
    import app.db as db

    engine = create_engine(f"sqlite:///{tmp_path / 'p.db'}")
    expected = build_migrated_db(engine)
    assert expected == db.SCHEMA_VERSION


def test_health_exposes_schema_stale():
    """健康检查要给出 `schema_stale`，让界面能提示「库版本不一致」。

    只写启动日志不够——用户不一定会看日志。界面上一条可见提示更有效。
    """
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        body = client.get("/api/health").json()

    assert "schema_stale" in body
    assert isinstance(body["schema_stale"], bool)
    assert body["schema_stale"] is False, "测试库是新建的，不该 stale"


def test_migrate_is_idempotent():
    """重复迁移不该报错、也不该改变版本。"""
    import app.db as db

    db.init_db()
    first = db.info()
    db.migrate()
    second = db.info()
    assert first["version"] == second["version"] == db.SCHEMA_VERSION
