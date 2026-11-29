"""访问控制：只服务本机浏览器，且不让恶意网页借道。

这个系统没有任何账号体系——题库、题图、LLM 的 API key 全在同一台机器上。
因此安全性不靠「登录」，而靠把攻击面压到最小。四层，各挡一类真实攻击：

1. **只绑回环地址**（`config.API_HOST` 写死 127.0.0.1）。
   挡的是同网段的其它设备：访客的手机、智能家居、被攻陷的 IoT 设备。
   没有这一层，局域网内任何设备都能直接调用全部写接口。

2. **Host 头白名单**。挡 DNS rebinding。
   这是回环部署下**最关键**的一层，因为前一层对它无效：恶意页面把
   `evil.com` 解析成 127.0.0.1，浏览器认为目标与页面同源，
   于是把请求发到本机服务并能读回响应。此时 TCP 源地址真的是 127.0.0.1，
   「来源 IP 是不是本机」这个判据完全看不出异常。唯一可靠的信号是 Host 头：
   浏览器按 URL 里的域名填写，rebinding 时它就是 `evil.com`。

3. **写请求的 Origin 校验**。挡 CSRF。
   CORS 只管「能不能读响应」，不管「请求有没有被执行」。
   一个跨源的 `<form>` POST（`enctype` 用 text/plain）不触发预检，
   请求照样打到 `POST /api/ingest/import` 上——而那个端点直接读原始 body、
   不看 Content-Type。因此对改数据的请求要显式核对 Origin。

4. **非回环来源的兜底闸门**。`API_HOST` 被改成非回环时（例如有人为了
   平板访问去动它），除非同时设置了 `TIKU_ADMIN_PASSWORD`，否则一律 403。
   默认配置下这一层永远不触发——它的作用是让「悄悄放开监听」变成
   「放开后立刻不能用」，而不是无声地暴露出去。

本机浏览器直接使用，不受任何打扰：回环来源既不需要口令也没有额外请求头。
"""
from __future__ import annotations

import base64
import ipaddress
import logging
import os
import secrets

from starlette.responses import JSONResponse

from .config import ALLOWED_HOSTS, ALLOWED_ORIGINS

log = logging.getLogger("exqm.security")

# 改数据的 HTTP 方法。这些请求要核 Origin。
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# 非回环来源的口令。默认没有：那就谁也别进。
ADMIN_PASSWORD_ENV = "TIKU_ADMIN_PASSWORD"


def _split_host(raw: str | None) -> str:
    """从 Host 头里取出主机名，去掉端口。

    IPv6 要特殊处理：`[::1]:8100` 的方括号内是主机，按最后一个 `:` 切会把
    `::1` 切坏。这里只在方括号**外**找端口分隔符。
    """
    if not raw:
        return ""
    raw = raw.strip()
    if raw.startswith("["):
        end = raw.find("]")
        return raw[:end + 1] if end > 0 else raw
    if raw.count(":") == 1:
        return raw.rsplit(":", 1)[0]
    return raw


def _is_ip_literal(host: str) -> bool:
    """主机名是不是 IP 字面量（而非域名）。"""
    try:
        ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
        return True
    except ValueError:
        return False


def _host_allowed(host: str) -> bool:
    """Host 是否可接受。

    默认只认回环名。**但在设置了口令时，额外接受任意 IP 字面量**——
    否则「内网 + 口令」这个兜底方案根本走不通：从 `192.168.1.5` 访问时
    浏览器填的 Host 就是那个 IP，会被白名单直接拒掉，用户设了口令仍然 403，
    而且无从判断原因。一个永远打不开的开关比没有开关更糟。

    放宽到「IP 字面量」而不是「任意主机名」，是因为要防的东西是 DNS rebinding：
    它的前提是攻击者**控制某个域名**并改它的解析。IP 字面量没有可被改写的解析，
    这条攻击路径不成立。攻击者仍可以写死 `http://192.168.1.5:8100` 发请求，
    但那需要先知道内网 IP，而且仍然过不了 Basic Auth。
    """
    if host in ALLOWED_HOSTS:
        return True
    if os.environ.get(ADMIN_PASSWORD_ENV) and _is_ip_literal(host):
        return True
    return False


def _is_loopback(host: str | None) -> bool | None:
    """来源是不是本机回环。无法判定时返回 None。

    None 的情况：ASGI 的 client 可能是 unix socket，测试客户端给的是
    `"testclient"` 这种占位串。**这种情况放行**——真实的远程 TCP 连接
    必然带一个可解析的 IP，解析不出来说明根本不可能是外部主机。
    """
    if not host:
        return None
    candidate = host.split("%", 1)[0]      # 去掉 IPv6 zone id（fe80::1%eth0）
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return None


def _authorized(headers) -> bool:
    """校验 Basic 口令。未配置口令时**一律不通过**。"""
    expected = os.environ.get(ADMIN_PASSWORD_ENV, "")
    if not expected:
        return False
    raw = headers.get("authorization", "")
    if not raw.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(raw[6:].strip()).decode("utf-8", "replace")
    except Exception:
        return False
    _, _, supplied = decoded.partition(":")
    # 定时安全比较：口令比较不该泄露前缀长度
    return secrets.compare_digest(supplied, expected)


def _deny(status: int, message: str) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=status)


class SecurityMiddleware:
    """纯 ASGI 中间件。

    刻意不用 `BaseHTTPMiddleware`：它会把响应缓冲一遍，对 `FileResponse`
    （PDF 下载、题图）与大文件上传都有副作用。这里只在最前面判几个头，
    判完就原样交给内层应用。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers") or []}

        # ---- 第 2 层：Host 白名单（DNS rebinding）
        # 比较用「去掉方括号、转小写」的裸主机名。白名单里存的是裸名，
        # 但 `_split_host` 对 IPv6 会保留方括号（去掉就分不清是地址还是端口），
        # 所以这里统一剥掉再比——两边必须是同一种形式，否则 `[::1]` 会被拒。
        host = _split_host(headers.get("host"))
        bare = host.strip("[]").lower()
        if not _host_allowed(bare):
            log.warning("拒绝 Host=%r 的请求（不在白名单内，疑似 DNS rebinding）",
                        headers.get("host"))
            await _deny(403, f"不接受 Host {headers.get('host')!r} 的访问。"
                             f"请用 http://127.0.0.1 或 http://localhost 打开本系统。")(scope, receive, send)
            return

        # ---- 第 3 层：写请求的 Origin 校验（CSRF）
        if scope["method"] in MUTATING_METHODS:
            origin = headers.get("origin")
            if origin is not None and origin not in ALLOWED_ORIGINS:
                log.warning("拒绝 Origin=%r 的写请求（来源不在白名单内）", origin)
                await _deny(403, f"来源 {origin!r} 不允许修改本系统的数据。")(scope, receive, send)
                return

        # ---- 第 4 层：非回环来源的兜底闸门
        client = scope.get("client")
        client_host = client[0] if client else None
        loopback = _is_loopback(client_host)
        if loopback is False:
            if not _authorized(headers):
                log.warning("拒绝非本机来源 %s 的请求", client_host)
                await _deny(
                    403,
                    "本系统只允许在本机访问。若确需从其它设备连接，"
                    f"请设置环境变量 {ADMIN_PASSWORD_ENV} 后用 Basic Auth 访问，"
                    "或改用 SSH 端口转发 / Tailscale。",
                )(scope, receive, send)
                return

        await self.app(scope, receive, send)
