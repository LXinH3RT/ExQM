"""访问控制：只服务本机，且不让恶意网页借道。

这个系统没有账号体系，题库、题图、LLM API key 都在同一台机器上。
安全性靠把攻击面压到最小，四层各有明确对手：

| 层 | 挡什么 | 没有它会发生什么 |
|---|---|---|
| 只绑回环 | 同网段其它设备 | 访客的手机能删题库、改 LLM base_url |
| Host 白名单 | DNS rebinding | 恶意网页借浏览器读走全部数据 |
| Origin 校验 | CSRF | 跨源表单静默改数据（不需要读响应） |
| 非回环兜底 | 有人改宽了监听 | 无声暴露，日志里只有一行 |

**第 2 层是回环部署下的关键**：只绑 127.0.0.1 对 DNS rebinding 完全无效，
因为那个请求的 TCP 源地址真的是 127.0.0.1。
"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-security-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import ALLOWED_HOSTS, ALLOWED_ORIGINS, API_HOST  # noqa: E402
from app.db import Base, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.security import ADMIN_PASSWORD_ENV, _is_loopback, _split_host  # noqa: E402


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    os.environ.pop(ADMIN_PASSWORD_ENV, None)
    yield
    os.environ.pop(ADMIN_PASSWORD_ENV, None)


@pytest.fixture
def client():
    return TestClient(app)


def _basic(password: str, user: str = "exqm") -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


# ---------------------------------------------------------- 绑定地址

def test_api_host_is_loopback():
    """监听地址写死 127.0.0.1，且**不可用环境变量覆盖**。

    这是第一层防护。写成可配置的不是灵活，是给「临时放一下」留了后门——
    而这类系统一旦被同网段设备看到，攻击者能直接改 LLM 的 base_url
    把真实的 API key 发出去。
    """
    assert API_HOST == "127.0.0.1"


def test_api_host_ignores_env_override(monkeypatch):
    """即便有人设了 TIKU_HOST，也不该起作用（配置里根本没读它）。"""
    monkeypatch.setenv("TIKU_HOST", "0.0.0.0")
    import importlib

    import app.config as cfg

    reloaded = importlib.reload(cfg)
    assert reloaded.API_HOST == "127.0.0.1"
    importlib.reload(cfg)      # 还原，避免影响其它测试


# ---------------------------------------------------------- Host 白名单

def test_rejects_foreign_host_header(client):
    """Host 不是本机名 → 403。

    这条挡的是 DNS rebinding：恶意页面把 evil.com 解析到 127.0.0.1，
    浏览器认为同源，于是请求打到本机服务上。此时 TCP 源地址真是 127.0.0.1，
    只有 Host 头还带着 evil.com。
    """
    for bad in ("evil.com", "attacker.example:8100", "0.0.0.0", "192.168.1.5:8100"):
        r = client.get("/api/health", headers={"Host": bad})
        assert r.status_code == 403, f"Host={bad} 应被拒：{r.status_code}"
        assert "Host" in r.json()["detail"]


def test_allows_loopback_host_headers(client):
    for good in ("127.0.0.1", "127.0.0.1:8100", "localhost", "localhost:8100",
                 "[::1]", "[::1]:8100", "testserver"):
        r = client.get("/api/health", headers={"Host": good})
        assert r.status_code == 200, f"Host={good} 应放行：{r.status_code}"


def _not_blocked(r) -> bool:
    """请求是否穿过了安全中间件。

    不能断言 200：这些端点的业务校验会返回 400（空 body 不是合法 bundle）。
    要验的是「没被安全层拦下」，判据是**不是 403 且没有被安全层写 detail**。
    """
    if r.status_code == 403:
        detail = r.json().get("detail", "") if r.headers.get(
            "content-type", "").startswith("application/json") else ""
        if "Host" in detail or "不允许修改" in detail or "只允许在本机" in detail:
            return False
    return True


def test_write_interfaces_blocked_by_foreign_host(client):
    """写接口同样受 Host 校验保护——不是只保护读接口。"""
    r = client.put("/api/settings", json={"llm_base_url": "https://evil.example/v1"},
                   headers={"Host": "evil.com"})
    assert r.status_code == 403


# ---------------------------------------------------------- Origin 校验

def test_rejects_foreign_origin_on_write(client):
    """跨源写请求 → 403。

    CORS 只管「能不能读响应」，不管「请求有没有被执行」。一个
    `<form enctype="text/plain">` 的 POST 不触发预检，照样打到
    `POST /api/ingest/import` 上——而那个端点直接读原始 body。
    """
    r = client.post("/api/ingest/validate", content=b"{}", headers={
        "Host": "127.0.0.1", "Origin": "https://evil.example"})
    assert r.status_code == 403
    assert "不允许修改" in r.json()["detail"]


def test_allows_own_origin_on_write(client):
    for origin in ALLOWED_ORIGINS:
        r = client.post("/api/ingest/validate", content=b"{}",
                        headers={"Host": "127.0.0.1", "Origin": origin})
        assert _not_blocked(r), f"Origin={origin} 应放行：{r.text}"


def test_read_requests_ignore_origin(client):
    """GET 不校验 Origin：读请求无副作用，且跨源读不到响应（CORS 兜着）。"""
    r = client.get("/api/health", headers={
        "Host": "127.0.0.1", "Origin": "https://evil.example"})
    assert r.status_code == 200


def test_origin_absent_is_allowed(client):
    """没有 Origin 的写请求放行。

    同机脚本（curl、Agent、`scripts/import_bundle.py`）不带 Origin，
    而它们本来就在本机、HOST 校验已经放行过。拦掉它们只会打断正常链路。
    这里只断言「不是被安全层拦下的」——空 `{}` 不是合法 bundle，
    业务层返回 400 是正常的。
    """
    r = client.post("/api/ingest/validate", content=b"{}", headers={"Host": "127.0.0.1"})
    assert _not_blocked(r), r.text


# ---------------------------------------------------------- 非回环来源

def test_loopback_detection_handles_ipv6_and_zone():
    """IPv6 与 zone id 都要能正确识别，否则本机会被误判成远程。"""
    assert _is_loopback("127.0.0.1") is True
    assert _is_loopback("127.1.2.3") is True          # 整个 127/8 都是回环
    assert _is_loopback("::1") is True
    assert _is_loopback("fe80::1%eth0") is False      # zone id 要能剥掉再判
    assert _is_loopback("192.168.1.5") is False
    assert _is_loopback(None) is None                 # 无法判定
    assert _is_loopback("testclient") is None         # 测试客户端占位串


def test_split_host_keeps_ipv6_intact():
    """`[::1]:8100` 按最后一个冒号切会把 ::1 切坏。"""
    assert _split_host("[::1]:8100") == "[::1]"
    assert _split_host("[::1]") == "[::1]"
    assert _split_host("127.0.0.1:8100") == "127.0.0.1"
    assert _split_host("localhost") == "localhost"
    assert _split_host(None) == ""


# ---------------------------------------------------------- CORS 配置

def test_cors_is_not_wildcard():
    """CORS 绝不能是 `*`。

    那等于允许任意网页读走题库、题图与设置（含 API key 前缀）。
    真实前端是同源部署，同源请求不触发 CORS——这份白名单只为 vite dev 存在。
    """
    assert "*" not in ALLOWED_ORIGINS
    for origin in ALLOWED_ORIGINS:
        assert origin.startswith("http://127.0.0.1") or \
               origin.startswith("http://localhost"), origin


def test_cors_rejects_foreign_origin(client):
    """跨源预检不得回显任意来源。"""
    r = client.options("/api/health", headers={
        "Host": "127.0.0.1",
        "Origin": "https://evil.example",
        "Access-Control-Request-Method": "GET",
    })
    allow = r.headers.get("access-control-allow-origin", "")
    assert allow != "*" and "evil.example" not in allow, r.headers


def test_cors_allows_dev_server(client):
    r = client.options("/api/health", headers={
        "Host": "127.0.0.1",
        "Origin": "http://127.0.0.1:5173",
        "Access-Control-Request-Method": "GET",
    })
    assert r.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"


# ---------------------------------------------------------- Settings 提权路径

def test_settings_endpoint_exists_behind_loopback_only(client):
    """`PUT /api/settings` 是本机内最危险的一个端点。

    它可以改 `llm_base_url`，而下一次 LLM 拆解会带着
    `Authorization: Bearer <真实 key>` 请求那个地址——等于把 key 送出去。
    因此它必须同时受 Host 与 Origin 两道校验。
    """
    r = client.put("/api/settings", json={"llm_base_url": "https://evil.example/v1"},
                   headers={"Host": "evil.com"})
    assert r.status_code == 403

    r = client.put("/api/settings", json={"llm_base_url": "https://evil.example/v1"},
                   headers={"Host": "127.0.0.1", "Origin": "https://evil.example"})
    assert r.status_code == 403

    # 本机、同源：正常可用（这是真实用法，不能被误伤）
    r = client.put("/api/settings", json={"llm_provider": "glm"},
                   headers={"Host": "127.0.0.1", "Origin": "http://127.0.0.1:8100"})
    assert r.status_code == 200, r.text


def test_api_key_never_returned_in_full(client):
    """GET 设置只回前 4 位 + 掩码，即便本机也不给全量。

    截图、录屏、误发日志都可能把响应带出去。
    """
    client.put("/api/settings", json={"llm_api_key": "sk-abcdefghijklmn"},
               headers={"Host": "127.0.0.1"})
    body = client.get("/api/settings", headers={"Host": "127.0.0.1"}).json()
    assert body["llm_api_key"].endswith("****")
    assert "abcdefghijklmn" not in body["llm_api_key"]


# ---------------------------------------------------------- 兜底闸门

def test_admin_password_env_is_documented_name():
    assert ADMIN_PASSWORD_ENV == "TIKU_ADMIN_PASSWORD"


def test_host_allowlist_tightens_without_password(monkeypatch):
    """没设口令时，非回环 Host（含任意 IP 字面量）一律拒绝。"""
    monkeypatch.delenv(ADMIN_PASSWORD_ENV, raising=False)
    from app.security import _host_allowed

    for name in ("127.0.0.1", "localhost", "::1"):
        assert _host_allowed(name) is True, name
    for name in ("192.168.1.5", "10.0.0.1", "evil.com", "127.0.0.1.evil.com"):
        assert _host_allowed(name) is False, name


def test_host_allowlist_opens_for_ip_literal_with_password(monkeypatch):
    """设了口令后，IP 字面量要能通过 Host 校验。

    否则「内网 + 口令」这条路根本走不通：从 `192.168.1.5` 访问时浏览器填的
    Host 就是那个 IP，会被白名单直接拒掉，用户设了口令仍然 403——
    一个永远打不开的开关，比没有开关更糟。
    """
    monkeypatch.setenv(ADMIN_PASSWORD_ENV, "s3cret")
    from app.security import _host_allowed

    # IP 字面量放行（仍然要过 Basic Auth）
    for name in ("192.168.1.5", "10.0.0.1", "::1", "127.0.0.1"):
        assert _host_allowed(name) is True, name
    # **域名仍然拒绝**：DNS rebinding 的前提就是攻击者控制域名解析，
    # 放宽口令不能把这条防线一起放开。
    for name in ("evil.com", "127.0.0.1.evil.com", "attacker.example"):
        assert _host_allowed(name) is False, name


def test_ip_literal_detection():
    from app.security import _is_ip_literal

    assert _is_ip_literal("192.168.1.5") is True
    assert _is_ip_literal("::1") is True
    assert _is_ip_literal("[::1]") is True
    assert _is_ip_literal("evil.com") is False
    assert _is_ip_literal("localhost") is False      # 是名字，不是字面量


def test_admin_password_requires_match(monkeypatch):
    """口令比较：没设口令一律不通过；错误口令不通过；正确口令通过。"""
    from app.security import _authorized

    headers = {}
    assert _authorized(headers) is False        # 未设口令 → 谁也别进

    monkeypatch.setenv(ADMIN_PASSWORD_ENV, "s3cret")
    assert _authorized({}) is False
    assert _authorized({"authorization": "Basic " +
                        base64.b64encode(b"exqm:wrong").decode()}) is False
    assert _authorized({"authorization": "Basic " +
                        base64.b64encode(b"exqm:s3cret").decode()}) is True
    # 非 Basic 方案不接受
    assert _authorized({"authorization": "Bearer s3cret"}) is False
    # 畸形 Base64 不炸
    assert _authorized({"authorization": "Basic !!!notbase64"}) is False


def test_hosts_and_origins_are_sets_for_lookup():
    """白名单是集合/列表，判定用成员检查，不做前缀匹配。

    前缀匹配会让 `127.0.0.1.evil.com` 通过——那是攻击者能注册的域名。
    """
    assert isinstance(ALLOWED_HOSTS, (set, frozenset))
    assert "127.0.0.1.evil.com" not in ALLOWED_HOSTS
    assert "evil.com" not in ALLOWED_HOSTS
