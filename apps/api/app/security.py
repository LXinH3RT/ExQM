"""访问控制：只服务本机浏览器，且不让恶意网页借道。

这个系统没有任何账号体系——题库、题图、LLM 的 API key 全在同一台机器上。
因此安全性不靠「登录」，而靠把攻击面压到最小。三层，各挡一类真实攻击：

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

**非回环来源一律拒绝，没有例外开关。** 早先版本提供过一个
`TIKU_ADMIN_PASSWORD` 环境变量，设了它就让非本机来源凭 Basic Auth 进来。
那条路已经删除：本系统的使用方式是「每台电脑各自跑一份、题库各存本地」，
跨机共享题库靠导出 bundle 文件再由另一台导入，而不是让一台机器对外提供
HTTP 服务。保留一个「放开监听」的开关只会让「暂时放一下」变成常驻的暴露面，
而一旦有外部来源能调写接口，它就能改 `llm_base_url`，把真实的 API key
发到自己的服务器上。

本机浏览器直接使用，不受任何打扰：回环来源既不需要口令也没有额外请求头。
"""
from __future__ import annotations

import ipaddress
import logging

from starlette.responses import JSONResponse

from .config import ALLOWED_HOSTS, ALLOWED_ORIGINS

log = logging.getLogger("exqm.security")

# 改数据的 HTTP 方法。这些请求要核 Origin。
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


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


def _host_allowed(host: str) -> bool:
    """Host 是否可接受。

    只认回环名，**没有任何放宽分支**。曾经有过一条「设了口令就额外接受
    IP 字面量」的例外，为的是支持内网直连；那条用法已从产品里删除，
    例外也就没有存在理由了。一个可以打开的后门迟早会被打开。
    """
    return host in ALLOWED_HOSTS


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

        # ---- 第 1 层的运行时兜底：非回环来源无条件拒绝
        # `API_HOST` 写死回环已经挡住了这种情况，但 uvicorn CLI 的
        # `--host 0.0.0.0` 能绕过 `main()`。这里让它「放开监听也立刻不能用」，
        # 而不是无声地暴露出去。
        client = scope.get("client")
        client_host = client[0] if client else None
        if _is_loopback(client_host) is False:
            log.warning("拒绝非本机来源 %s 的请求", client_host)
            await _deny(
                403,
                "本系统只允许在本机访问。若要在多台电脑之间共享题库，"
                "请在「资料库」页导出 bundle 文件，拷到另一台电脑再导入，"
                "不要通过网络直连本服务。",
            )(scope, receive, send)
            return

        await self.app(scope, receive, send)
