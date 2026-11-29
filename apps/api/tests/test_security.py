"""访问控制：只服务本机，且不让恶意网页借道。

这个系统没有账号体系，题库、题图、LLM API key 都在同一台机器上。
安全性靠把攻击面压到最小，三层各有明确对手：

| 层 | 挡什么 | 没有它会发生什么 |
|---|---|---|
| 只绑回环 | 同网段其它设备 | 访客的手机能删题库、改 LLM base_url |
| Host 白名单 | DNS rebinding | 恶意网页借浏览器读走全部数据 |
| Origin 校验 | CSRF | 跨源表单静默改数据（不需要读响应） |

**第 2 层是回环部署下的关键**：只绑 127.0.0.1 对 DNS rebinding 完全无效，
因为那个请求的 TCP 源地址真的是 127.0.0.1。

**非本机来源一律拒绝，没有口令开关**。早先版本有 `TIKU_ADMIN_PASSWORD`
这一层 Basic Auth 兜底，让其它设备凭口令访问；产品定位改成「每台电脑各自
一份、题库各存本地、跨机靠 bundle 文件搬运」之后，那条路被删除。
本文件同时钉住「这个开关不会被悄悄加回来」。
"""
from __future__ import annotations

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
from app.security import SecurityMiddleware, _is_loopback, _split_host  # noqa: E402


@pytest.fixture(autouse=True)
def _db():
    Base.metadata.drop_all(engine)
    init_db()
    yield


@pytest.fixture
def client():
    return TestClient(app)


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


def _call_middleware(*, client_ip: str | None, method: str = "GET",
                     host: str = "127.0.0.1", origin: str | None = None,
                     authorization: str | None = None) -> tuple[int, bytes]:
    """直接驱动中间件，自造 scope。

    不能用 `TestClient(client=...)`：那是 httpx 的参数，`TestClient.get()`
    不认它，而 TestClient 自身把 `scope["client"]` 写死成
    `("testclient", 50000)`——恰恰是「无法判定」那一档，永远走不到
    「非回环来源」这条分支。要测那一层只能自己拼 scope。
    """
    headers = [(b"host", host.encode("latin-1"))]
    if origin is not None:
        headers.append((b"origin", origin.encode("latin-1")))
    if authorization is not None:
        headers.append((b"authorization", authorization.encode("latin-1")))

    scope = {
        "type": "http",
        "method": method,
        "path": "/api/health",
        "headers": headers,
        "client": (client_ip, 51234) if client_ip else None,
    }
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    async def inner(_scope, _receive, _send):
        await _send({"type": "http.response.start", "status": 200, "headers": []})
        await _send({"type": "http.response.body", "body": b'{"ok":true}'})

    import asyncio

    mw = SecurityMiddleware(inner)
    asyncio.run(mw(scope, receive, send))

    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent
                    if m["type"] == "http.response.body")
    return start["status"], body


def test_non_loopback_client_is_rejected():
    """非回环来源 → 403，且报错要指向「导出 bundle」而不是「设口令」。

    这一层是 `API_HOST` 写死的运行时兜底：uvicorn CLI 的 `--host 0.0.0.0`
    能绕过 `main()`，有了这一层，放开监听的结果是「立刻不能用」而不是
    「无声暴露」。
    """
    status, body = _call_middleware(client_ip="192.168.1.50")
    assert status == 403, body
    detail = body.decode("utf-8")
    assert "只允许在本机" in detail
    # 报错要把正确出路讲出来：跨机搬题库靠文件，不靠连服务
    assert "bundle" in detail
    assert "Basic" not in detail


def test_loopback_client_is_allowed():
    """回环来源不受打扰：不需要任何请求头。"""
    status, _ = _call_middleware(client_ip="127.0.0.1")
    assert status == 200


def test_unknown_client_is_allowed():
    """无法判定来源时放行（unix socket / TestClient 占位串）。

    真实的远程 TCP 连接必然带可解析 IP，解析不出来说明不可能是外部主机。
    """
    assert _call_middleware(client_ip=None)[0] == 200
    assert _call_middleware(client_ip="testclient")[0] == 200


# ---------------------------------------------------------- 口令开关已删除

def test_no_admin_password_bypass_exists():
    """早先那套 `TIKU_ADMIN_PASSWORD` + Basic Auth 的放行路径必须彻底消失。

    它当初存在，是为了让「内网直连」成为可能。产品定位改成「每台电脑各自
    一份、跨机靠 bundle 文件」之后，那条路没有任何合法用途，只留下一个
    「设个环境变量就把无账号体系的服务暴露出去」的开关。

    这条测试是防止它被悄悄加回来的哨兵：删掉一个安全开关容易，
    但要确保下一位不会因为「这样比较方便」又加回来。
    """
    import inspect

    src = inspect.getsource(SecurityMiddleware.__call__)
    assert "TIKU_ADMIN_PASSWORD" not in src
    assert "Authorization" not in src
    assert "compare_digest" not in src

    # 整个 security 模块里都不该再出现口令相关符号
    import app.security as sec

    assert not hasattr(sec, "ADMIN_PASSWORD_ENV")
    assert not hasattr(sec, "_authorized")


def test_setting_admin_password_env_does_not_open_anything(monkeypatch):
    """即便有人在环境里设了这个变量，也不该改变任何判定。

    旧实现读 `os.environ`，所以「删掉代码里的读取」是关键的：
    只删文档不删代码等于没删。
    """
    monkeypatch.setenv("TIKU_ADMIN_PASSWORD", "s3cret")

    # 非回环来源照样被拒
    assert _call_middleware(client_ip="192.168.1.50")[0] == 403

    # 内网 IP 作为 Host 照样被拒（旧实现会在这里放行）
    assert _call_middleware(client_ip="127.0.0.1", host="192.168.1.5:8100")[0] == 403

    # 带 Basic Auth 头也一样（旧实现会在这里放行）
    assert _call_middleware(
        client_ip="192.168.1.50", host="192.168.1.5:8100",
        authorization="Basic ZXhxbTpzM2NyZXQ=")[0] == 403

    # 回环来源仍然正常——变的是「多了一个放行开关」，不是「把正常用法也关掉」
    assert _call_middleware(client_ip="127.0.0.1")[0] == 200


def test_host_allowlist_has_no_relaxation_branch():
    """白名单是纯成员检查，没有任何「满足条件就放宽」的分支。"""
    from app.security import _host_allowed

    for name in ("127.0.0.1", "localhost", "::1"):
        assert _host_allowed(name) is True, name
    for name in ("192.168.1.5", "10.0.0.1", "evil.com",
                 "127.0.0.1.evil.com", "0.0.0.0"):
        assert _host_allowed(name) is False, name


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


# ---------------------------------------------------------- 白名单数据结构

def test_hosts_and_origins_are_sets_for_lookup():
    """白名单是集合/列表，判定用成员检查，不做前缀匹配。

    前缀匹配会让 `127.0.0.1.evil.com` 通过——那是攻击者能注册的域名。
    """
    assert isinstance(ALLOWED_HOSTS, (set, frozenset))
    assert "127.0.0.1.evil.com" not in ALLOWED_HOSTS
    assert "evil.com" not in ALLOWED_HOSTS


def test_library_is_reachable_only_via_loopback():
    """题图端点同样受保护——它是数据泄露最直接的出口。

    导出图库给另一台电脑是靠拷 `data/` 目录，不是靠浏览器下载 URL。
    """
    assert _call_middleware(client_ip="127.0.0.1",
                            host="evil.com")[0] == 403
    assert _call_middleware(client_ip="10.0.0.9")[0] == 403
