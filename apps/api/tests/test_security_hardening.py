"""安全加固与分发健壮性。

报告第七节列出的加固项：
- 响应头防点击劫持（X-Frame-Options / CSP frame-ancestors）；
- 写请求的 Sec-Fetch-Site 兜底（比 Origin 更难伪造）；
- `llm_base_url` 只接受 https:// 或空；变更 base_url 时清掉已存 key；
- bundle schema 补 maxItems/maxLength；导入先看 Content-Length 再读 body；
- 在线更新 `_install` 中途失败必须回滚；
- `launcher._self_version` 先读代码 `__version__`，再回退 VERSION（更新后
  VERSION 不会跟着改，否则重启后会被误判 stale）；
- `launcher` 在 pythonw 下 stderr 为 None 时的提示不能静默消失。
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-security-hardening-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP
os.environ.setdefault("TIKU_LIBRARY_DIR", str(Path(_TMP) / "library"))

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "apps" / "api" / "tests"))
sys.path.insert(0, str(ROOT))

from conftest import build_migrated_db  # noqa: E402

from app.db import get_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def http(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite3'}",
                           connect_args={"check_same_thread": False})
    build_migrated_db(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app), factory
    app.dependency_overrides.clear()


def test_security_headers_on_normal_and_denied_responses(http):
    client, _ = http
    ok = client.get("/api/health", headers={"Host": "127.0.0.1"})
    assert ok.status_code == 200
    assert ok.headers.get("x-frame-options") == "DENY"
    assert "frame-ancestors 'none'" in ok.headers.get("content-security-policy", "")

    bad = client.get("/api/health", headers={"Host": "evil.example"})
    assert bad.status_code == 403
    assert bad.headers.get("x-frame-options") == "DENY"


def test_sec_fetch_site_cross_site_write_rejected(http):
    client, _ = http
    r = client.post("/api/ingest/validate", content=b"{}", headers={
        "Host": "127.0.0.1", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert "Sec-Fetch-Site" in r.json()["detail"]

    same = client.post("/api/ingest/validate", content=b"{}", headers={
        "Host": "127.0.0.1", "Sec-Fetch-Site": "same-origin"})
    assert same.status_code != 403


def test_llm_base_url_must_be_https_and_change_clears_key(http):
    client, factory = http
    r = client.put("/api/settings", json={"llm_api_key": "sk-abcdefghijklmn"},
                   headers={"Host": "127.0.0.1"})
    assert r.status_code == 200, r.text

    bad = client.put("/api/settings", json={"llm_base_url": "http://evil.example/v1"},
                     headers={"Host": "127.0.0.1"})
    assert bad.status_code == 422, bad.text

    same_url = client.put("/api/settings", json={"llm_base_url": "",
                                                  "llm_provider": "glm"},
                          headers={"Host": "127.0.0.1"})
    assert same_url.status_code == 200, same_url.text
    with factory() as db:
        from app.services import ingest_llm
        assert ingest_llm.get_settings(db).get("llm_api_key") == "sk-abcdefghijklmn"

    changed = client.put("/api/settings",
                         json={"llm_base_url": "https://api.example.com/v1"},
                         headers={"Host": "127.0.0.1"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["llm_api_key"] == ""
    with factory() as db:
        from app.services import ingest_llm
        assert ingest_llm.get_settings(db).get("llm_api_key") == ""

    new_key = client.put("/api/settings",
                         json={"llm_base_url": "https://api2.example.com/v1",
                               "llm_api_key": "sk-new-key-12345"},
                         headers={"Host": "127.0.0.1"})
    assert new_key.status_code == 200
    with factory() as db:
        from app.services import ingest_llm
        assert ingest_llm.get_settings(db).get("llm_api_key") == "sk-new-key-12345"


def test_bundle_schemas_have_size_limits():
    import json
    for name in ("question-bundle.schema.json", "catalog-bundle.schema.json"):
        text = (ROOT / "packages" / "schema" / name).read_text(encoding="utf-8")
        assert "maxItems" in text and "maxLength" in text, name
    d = json.loads((ROOT / "packages" / "schema" /
                    "question-bundle.schema.json").read_text(encoding="utf-8"))
    assert d["properties"]["questions"]["maxItems"] > 0
    q = d["$defs"]["question"]["properties"]
    assert q["stem"]["maxLength"] > 0
    assert q["options"]["maxItems"] > 0


def test_ingest_checks_declared_size_before_reading_body():
    from app.config import MAX_BUNDLE_BYTES
    from app.routers.ingest import _check_declared_size

    class FakeReq:
        def __init__(self, value):
            self.headers = {"content-length": value}

    _check_declared_size(FakeReq("100"))
    with pytest.raises(Exception) as exc:
        _check_declared_size(FakeReq(str(MAX_BUNDLE_BYTES + 1)))
    assert getattr(exc.value, "status_code", None) == 413


def test_install_rolls_back_on_midway_failure(monkeypatch, tmp_path):
    from app.services import updater

    root = tmp_path / "pkg"
    root.mkdir()
    (root / "one.txt").write_text("old-one", encoding="utf-8")
    staging = tmp_path / "stage"
    staging.mkdir()
    (staging / "one.txt").write_text("new-one", encoding="utf-8")
    (staging / "new.txt").write_text("new-file", encoding="utf-8")
    (staging / "two.txt").write_text("new-two", encoding="utf-8")

    update_dir = tmp_path / "update"
    monkeypatch.setattr(updater, "ROOT", root)
    monkeypatch.setattr(updater, "UPDATE_DIR", update_dir)
    real_copy = updater._copy_atomic

    def flaky(src, target):
        if src.parent == staging and src.name == "two.txt":
            raise OSError("file is locked")
        return real_copy(src, target)

    monkeypatch.setattr(updater, "_copy_atomic", flaky)
    todo = [{"path": "one.txt"}, {"path": "new.txt"}, {"path": "two.txt"}]
    with pytest.raises(updater.UpdateError):
        updater._install(staging, todo)

    assert (root / "one.txt").read_text(encoding="utf-8") == "old-one"
    assert not (root / "new.txt").exists(), "回滚时应删掉本次新建的文件"
    assert not (root / "two.txt").exists()


def test_launcher_self_version_prefers_code_over_stale_version(monkeypatch, tmp_path):
    import launcher

    (tmp_path / "apps" / "api" / "app").mkdir(parents=True)
    (tmp_path / "apps" / "api" / "app" / "version.py").write_text(
        '__version__ = "1.2.1"\n', encoding="utf-8")
    (tmp_path / "VERSION").write_text('{"version": "1.2.0"}', encoding="utf-8")
    monkeypatch.setattr(launcher, "ROOT", tmp_path)
    assert launcher._self_version() == "1.2.1"


def test_launcher_notify_error_does_not_crash_without_stderr(monkeypatch):
    import launcher

    monkeypatch.setattr(launcher.sys, "stderr", None)
    monkeypatch.setattr(launcher, "IS_WIN", False)
    monkeypatch.setattr(launcher, "log", lambda *a, **k: None)
    launcher._notify_error("测试提示")
