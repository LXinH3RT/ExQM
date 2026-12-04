"""在线更新：对比 GitHub 最新发布，按文件增量替换。

## 为什么不能「每次都重下整包」

免安装包约 90 MB，其中 95% 是 Python 解释器与第三方依赖的二进制。
它们在修订级更新里**一个字节都不会变**。让用户为了一个 bug 修复
重下 90 MB，在移动网络上是好几分钟——多数人会直接放弃更新，
这个功能就等于不存在。

## 分层：代码包 与 运行时包

发布产物切成两层，各有自己的 zip：

| 层 | 内容 | 体积 |
|---|---|---|
| `code` | `apps/`（含前端 dist）、`packages/`、`seed/`、启动脚本、README | 约 1 MB |
| `runtime` | `python/`、`deps/`、`assets/katex/` | 约 90 MB |

清单逐文件给出 sha256 和 `layer`。更新时先比 hash：

- 没有差异 → 已是最新，一个字节都不下；
- 只有 `code` 层有差异 → 只下代码包（约 1 MB），且**只解出变化的文件**；
- `runtime` 层有差异（换了解释器或依赖）→ 下完整包。

为什么用 zip 而不是逐文件 URL：前端 `dist` 是构建产物、不入 git，
拿不到稳定的原始文件地址；而 release 附件也不支持单文件下载。
一个约 1 MB 的代码包是这两条限制下最省的做法——仍然只替换变化的
文件，只是下载粒度是一层而不是一个文件。

## 安全边界

更新意味着**把网络上的字节写进程序目录并执行**。约束如下：

1. **只认 `version.REPO` 一个仓库**，不读任何本地配置。不提供
   「自定义更新源」——那等于给攻击者一个往程序目录装任意文件的入口。
2. **只走 HTTPS，逐文件校验 sha256**，不符就整次作废。
3. **先下到 `data/tmp/update/`、全部校验通过，最后才替换**。中途失败
   （断网、磁盘满、hash 不符、文件被占用）程序目录保持原样。
4. **绝不碰 `data/`**。可替换路径是白名单，清单里出现白名单外的路径
   直接拒绝——清单是下载来的，按不可信输入处理。
5. **不自动重启服务**。Python 已把旧模块载入内存，替换后必须重启才
   生效；但让服务进程自己重启自己在 Windows 上会占死端口（旧进程没退
   干净、新进程起不来），现场极难查。所以只把文件换好，重启交给用户。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

from ..config import DATA_DIR, ROOT
from ..version import (ENV_DISABLE, RELEASES_PAGE, RELEASES_URL,
                       is_newer, parse_version, platform_tag)

log = logging.getLogger("exqm.update")

# 可替换的顶层目录 / 根文件。**白名单**而不是黑名单：黑名单要穷举所有
# 不该碰的东西（data/、日志、更新缓存……），漏一个就是一个洞；
# 白名单漏了顶多更新不完整，用户看得见。
#
# `python` 必须在里面：解释器与全部第三方依赖都装在它的 site-packages 里，
# 换运行时层时这些文件要能落地。但它**只能由完整包覆盖**——代码包不含它。
#
# 这份清单必须与 `scripts/build_release.py` 打进包的文件对齐。漏一个的
# 后果不是「不更新」，而是**整个更新被拒绝**：`plan()` 遍历清单里每个
# 文件都要过 `_safe_rel`，任何一个不在白名单里就抛错，用户看到的是
# 「清单试图改动不允许更新的位置」。真正的原因只是这里少写了一行。
#
# `agent` / `docs` / `scripts` 从 1.1.0 起进包：包里要能用「方式一：本地
# Agent 拆解」这条工作流，就必须带上拆解手册、提示词、使用文档，以及
# `scripts/import_bundle.py` 这些用户侧脚本。早先只打运行时需要的文件，
# 于是界面上的指引指向了包里不存在的 `agent/AGENTS.md`。
UPDATABLE_ROOTS = ("apps", "packages", "assets", "seed", "python",
                   "agent", "docs", "scripts")
UPDATABLE_FILES = (
    "launcher.py", "start.bat", "start.command", "启动.bat",
    "README.md", "LICENSE", "VERSION", "manifest.json",
    "启动说明.txt", "exqm.ico",
)

# 这些顶层路径属于运行时层。判定必须与 scripts/build_release.py 的
# RUNTIME_ROOTS 一致，否则会出现「更新只下代码包、但变化的文件在
# 运行时层」→ 永远更新不完。
RUNTIME_ROOTS = ("python", "assets")

# 允许被**删除**的顶层路径。比 UPDATABLE_ROOTS 更窄，这是刻意的。
#
# 为什么需要删除能力：清单只描述「新版包里有什么」，更新器按它替换/新增
# 文件。一个文件从新版包里消失了（例如 1.1.0 删掉了 seed/catalog-*.json），
# 清单里就没有它，更新器**什么也不做**，它原样留在用户的磁盘上。于是
# 「已经删掉的内容」在一半用户机器上继续存在——而且因为没人再引用它，
# 谁也不会发现。
#
# 为什么必须比 UPDATABLE_ROOTS 窄：`python/` 与 `assets/` 属于运行时层，
# 它们只能被**完整包整体覆盖**，不该被逐文件删除。允许删这里面的东西，
# 等于给了清单一个「删掉解释器里某个模块」的能力，收益为零、风险极大。
UPDATABLE_DELETE_ROOTS = ("apps", "packages", "agent", "docs", "scripts", "seed")

UPDATE_DIR = DATA_DIR / "tmp" / "update"
VERSION_FILE = ROOT / "VERSION"
STATE_FILE = DATA_DIR / "update-state.json"

# 清单里出现、但**不该由更新器替换**的文件。
#
# `manifest.json` 是发布附件的元数据，不在包里——更新器只是拿它算差异，
# 替换它既没有意义，又会让「从代码包里找不到它」变成一个假错误：
# 报告的是「安装包里缺少 manifest.json，清单与产物不一致」，而实际
# 清单本来就是独立附件。这类误报最费时间，因为症状指向的方向完全错了。
SKIP_FILES = frozenset({"manifest.json"})

TIMEOUT = 30
_CHUNK = 1 << 16


class UpdateError(RuntimeError):
    """可预期的更新失败。消息直接给用户看，要写人话。"""


# ---------------------------------------------------------------- 基础

def current_version() -> str:
    from ..version import __version__
    return __version__


def _disabled() -> bool:
    v = (os.environ.get(ENV_DISABLE) or "").strip().lower()
    return v not in ("", "0", "false", "no")


def _ssl_contexts() -> list[ssl.SSLContext]:
    """按「谁更可能验得过」排好序的 SSL 上下文候选。

    **顺序不能反：默认上下文优先，certifi 兜底。**

    这是实测出来的，与直觉相反：

    - 在 macOS 上（python-build-standalone），默认上下文去找 OpenSSL 编译期
      的证书路径（`/etc/ssl/cert.pem`），那是 LibreSSL 时代留下的旧库，
      **不含系统 Keychain 里的根证书**；
    - 在 Windows 上默认上下文走系统证书库，覆盖通常最广，但装了 TLS 拦截
      软件时它的根证书也可能只在系统库里、不在 certifi 里。

    所以不能用「固定选一个」，只能按序试：先默认（覆盖系统库更全的环境），
    再 certifi（覆盖 macOS 上默认路径为空的情况），最后是**合并库**（见下）。
    """
    out: list[ssl.SSLContext] = []
    try:
        out.append(ssl.create_default_context())
    except Exception as e:                       # noqa: BLE001
        log.warning("建默认 SSL 上下文失败：%s", e)

    try:
        import certifi
        out.append(ssl.create_default_context(cafile=certifi.where()))
    except Exception as e:                       # noqa: BLE001
        log.warning("建 certifi SSL 上下文失败：%s", e)

    # 合并库放最后：它要读系统钥匙串，代价最大，只在前面都不行时才需要。
    merged = _merged_cafile()
    if merged is not None:
        try:
            out.append(ssl.create_default_context(cafile=str(merged)))
        except Exception as e:                   # noqa: BLE001
            log.warning("用合并证书库建上下文失败：%s", e)

    if not out:
        raise UpdateError("无法初始化 HTTPS 证书库，更新检查不可用。")
    return out


# 合并证书库的落地位置。放 data/tmp/ 而不是程序目录：它是运行期产物，
# 不该被在线更新当成「包内文件」覆盖。
_MERGED_CA = DATA_DIR / "tmp" / "ca-bundle.pem"


def _merged_cafile() -> Path | None:
    """certifi + **系统钥匙串**合并出来的 CA 包。取不到时返回 None。

    ## 为什么需要这个

    macOS 上的 python-build-standalone **不读 Keychain**。而很多机器（尤其是
    装了抓包/加速/游戏辅助类软件的）会在系统钥匙串里装一张自己的根证书，
    用它去改签所有 HTTPS 流量。这类机器上：

        默认上下文 → 读 /etc/ssl/cert.pem（旧库），没有那张根证书 → 失败
        certifi     → 113 张公认 CA，也没有它 → 失败
        合并系统钥匙串 → 有它 → 成功

    开发机上是 Windows 的时候完全看不到这一层，因为 Windows 默认上下文
    读的正好是系统库。真机上踩到了：用户 Mac 上装了 SteamTools，
    `api.github.com` 的证书由 `STEAMTOOLS CERTIFICATE` 签发，前两个候选
    全军覆没。合并后实测 `HTTP 200`。

    ## 只信任系统已有的根证书

    这里**不新增任何信任**：导出的就是这台机器钥匙串里原本被系统信任的
    证书。合并只是让包内那个不看 Keychain 的 OpenSSL 也能看到它们。
    换句话说，信任边界仍然由操作系统决定。
    """
    if sys.platform != "darwin":
        # Windows 的默认上下文已经读系统库；Linux 通常有 /etc/ssl/certs。
        # 只给 macOS 做这件事，避免在别的平台乱改信任来源。
        return None

    try:
        import certifi
        base = Path(certifi.where()).read_bytes()
    except Exception as e:                       # noqa: BLE001
        log.warning("读 certifi 失败，无法合并系统证书：%s", e)
        return None

    chunks = [base]
    for keychain in ("/Library/Keychains/System.keychain",
                     "/Library/Keychains/SystemRootCertificates.keychain"):
        try:
            r = subprocess.run(
                ["security", "find-certificate", "-a", "-p", keychain],
                capture_output=True, timeout=30)
        except Exception as e:                   # noqa: BLE001
            log.warning("导出 %s 失败：%s", keychain, e)
            continue
        if r.returncode == 0 and r.stdout:
            chunks.append(r.stdout)

    if len(chunks) == 1:
        return None                              # 没取到任何系统证书，不必合并

    merged = b"\n".join(chunks)
    try:
        _MERGED_CA.parent.mkdir(parents=True, exist_ok=True)
        _MERGED_CA.write_bytes(merged)
    except OSError as e:
        log.warning("写合并证书库失败：%s", e)
        return None
    log.info("已合并系统证书库：%d 张证书 -> %s",
             merged.count(b"BEGIN CERTIFICATE"), _MERGED_CA)
    return _MERGED_CA


_CTX_CACHE: list[ssl.SSLContext] | None = None
_CTX_LOCK = threading.Lock()


def _ctx() -> ssl.SSLContext:
    """第一个候选上下文。保留给调用方直接用（`_download` 走这个）。"""
    return _contexts()[0]


def _contexts() -> list[ssl.SSLContext]:
    global _CTX_CACHE
    with _CTX_LOCK:
        if _CTX_CACHE is None:
            _CTX_CACHE = _ssl_contexts()
        return _CTX_CACHE


def _http_json(url: str, timeout: int = TIMEOUT):
    """取一个 JSON。**逐个试候选证书库**，第一个成功的就用。

    为什么必须在这里试而不是只在 `_ctx()` 里选一个：证书验不过是个
    「要么全行、要么全不行」的开关，两种环境各自只认自己那套。混在一起
    试一次的代价只是一次额外的 TLS 握手（失败得很快），换来的是两个
    平台都能用。
    """
    last: Exception | None = None
    for ctx in _contexts():
        req = urllib.request.Request(url, headers={
            "User-Agent": f"ExQM/{current_version()}",
            "Accept": "application/vnd.github+json",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError:
            # HTTP 层的错（403/404）与证书无关，换上下文也没用，直接抛
            raise
        except (urllib.error.URLError, OSError) as e:
            last = e
            if not _is_cert_error(e):
                # 不是证书问题（超时、断网），换上下文没有意义
                raise
            log.warning("用当前证书库验不过 GitHub，换下一个再试：%s", e)
    raise last if last else UpdateError("HTTPS 请求失败")


def _is_cert_error(e: BaseException) -> bool:
    """这个异常是不是证书校验失败。

    单独拎出来是因为要据此决定「换证书库重试」还是「直接把错误交给用户」：
    超时重试一万次也没用，而证书失败换个库很可能一次就好。
    """
    text = str(e).lower()
    reason = getattr(e, "reason", None)
    if reason is not None:
        text += " " + str(reason).lower()
    return ("certificate_verify_failed" in text
            or "certificate verify failed" in text
            or "unable to get local issuer" in text)


def _local_meta() -> dict:
    """读包里的 VERSION（构建时写入）。源码运行时没有这个文件。"""
    try:
        return json.loads(VERSION_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def available() -> bool:
    """在线更新只对免安装包有意义。

    源码运行时程序目录是 git 工作区，正确做法是 `git pull`。让更新器
    去覆盖源码树会把工作区弄乱，还可能冲掉本地改动，所以直接判为不可用。
    依据是构建时写入的 `VERSION`：源码库里没有它（gitignored）。
    """
    return VERSION_FILE.is_file()


def _human(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "未知大小"
    if n < 1024:
        return f"{int(n)} B"
    for unit in ("KB", "MB", "GB"):
        n /= 1024
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
    return "未知大小"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _layer_of(rel: str) -> str:
    """路径属于哪一层。与打包脚本 `build_release.py` 的划分必须一致。"""
    first = Path(rel).parts[0] if Path(rel).parts else ""
    return "runtime" if first in RUNTIME_ROOTS else "code"


def _safe_rel(rel: str) -> Path:
    """清单里的相对路径 → ROOT 下的绝对路径，挡住越界。

    清单是**下载来的**，必须当成不可信输入。一个 `../../x` 就能把文件
    写到程序目录外面（Windows 上落到启动目录就是开机自启）。
    """
    if not rel or rel.startswith(("/", "\\")) or ":" in rel:
        raise UpdateError(f"清单里有非法路径：{rel}")
    target = (ROOT / rel).resolve()
    if not target.is_relative_to(ROOT.resolve()):
        raise UpdateError(f"清单里有越界路径，已拒绝：{rel}")
    first = Path(rel).parts[0] if Path(rel).parts else ""
    if first in UPDATABLE_ROOTS:
        return target
    if rel in UPDATABLE_FILES:
        return target
    raise UpdateError(f"清单试图改动不允许更新的位置，已拒绝：{rel}")


def _safe_delete_rel(rel: str) -> Path:
    """清单里的「待删除」路径 → ROOT 下的绝对路径。

    比 `_safe_rel` **更严**，因为删除不可撤销（替换至少还有备份文件）：

    1. 必须在 `UPDATABLE_DELETE_ROOTS` 里，**不接受**根目录下的单个文件。
       清单里出现 `launcher.py` 的删除指令，说明清单有问题——启动器被删掉
       之后用户双击就没有任何反应了，而这是最难自查的一类故障。
    2. **绝不碰 `data/`**。它不是白名单成员所以本来就进不来，但这里再
       显式挡一次：`data/` 里是用户的题库，任何情况下都不该由网络来的
       清单决定它的存亡。
    3. 不允许删白名单目录本身（`rel` 就是 `seed` 这种）。目录整体删除会
       连目录里用户后来手工添加的东西一起带走。
    """
    if not rel or rel.startswith(("/", "\\")) or ":" in rel:
        raise UpdateError(f"清单里有非法的待删除路径：{rel}")
    parts = Path(rel).parts
    if not parts:
        raise UpdateError(f"清单里有非法的待删除路径：{rel}")
    if parts[0] == "data":
        raise UpdateError(
            f"清单试图删除 data/ 下的内容，已拒绝：{rel}。"
            f"题库属于用户，更新绝不触碰。")
    if len(parts) < 2:
        raise UpdateError(
            f"清单试图删除顶层路径 {rel}，已拒绝。只允许删除白名单目录内的文件。")
    if parts[0] not in UPDATABLE_DELETE_ROOTS:
        raise UpdateError(f"清单试图删除不允许删除的位置，已拒绝：{rel}")

    target = (ROOT / rel).resolve()
    if not target.is_relative_to(ROOT.resolve()):
        raise UpdateError(f"清单里有越界的待删除路径，已拒绝：{rel}")
    if target.is_dir():
        raise UpdateError(f"清单里的待删除路径是个目录，已拒绝：{rel}")
    return target


# ---------------------------------------------------------------- 发布信息

def _releases() -> list[dict]:
    data = _http_json(f"{RELEASES_URL}?per_page=20")
    if not isinstance(data, list):
        raise UpdateError("GitHub 返回的数据格式不对。")
    # 草稿与预发布不参与：否则会提示用户升到作者还没打算公开的版本
    return [r for r in data
            if isinstance(r, dict) and not r.get("draft") and not r.get("prerelease")]


def _latest(releases: list[dict]) -> dict:
    return max(releases, key=lambda r: parse_version(r.get("tag_name") or ""))


def _find_asset(release: dict, suffix: str) -> dict | None:
    for a in release.get("assets") or []:
        url = a.get("browser_download_url") or ""
        if (a.get("name") or "").endswith(suffix) and url.startswith("https://"):
            return a
    return None


def _asset_trio(release: dict) -> tuple[dict | None, dict | None, dict | None]:
    """清单 / 代码包 / 完整包。命名约定见 scripts/build_release.py。"""
    tag = platform_tag()
    return (_find_asset(release, f"-{tag}.manifest.json"),
            _find_asset(release, f"-{tag}-code.zip"),
            _find_asset(release, f"-{tag}.zip"))


# ---------------------------------------------------------------- 检查

def _explain_http_error(e: urllib.error.HTTPError) -> str:
    """把 HTTP 错误码翻译成用户能动手的信息。

    原先一律写成「连不上 GitHub」。但 403 与 404 都不是「连不上」：
    403 最常见的原因是匿名 API 每小时 60 次的额度用光了，等一会儿就好；
    404 是仓库或发布不存在（改名、删库、或版本号对不上）。
    把三种说成同一句，用户只能干瞪眼。
    """
    code = getattr(e, "code", 0)
    if code == 403:
        # GitHub 匿名访问限流就是这个码，且会带 X-RateLimit-Remaining: 0
        remain = ""
        try:
            remain = (e.headers or {}).get("X-RateLimit-Remaining") or ""
        except Exception:                        # noqa: BLE001
            pass
        if str(remain).strip() == "0":
            return ("GitHub 接口的访问额度已用完（未登录时每小时 60 次）。"
                    "一小时内会自动恢复；也可以过一会儿再点「检查更新」。")
        return ("GitHub 拒绝了这次请求（HTTP 403）。"
                "通常是访问额度过期或网络出口被限制，稍后重试即可。")
    if code == 404:
        return ("GitHub 上找不到这个仓库或发布（HTTP 404）。"
                "可能是仓库改名、删除，或本次请求的版本不存在。")
    if 500 <= code < 600:
        return f"GitHub 服务端出错（HTTP {code}），稍后重试。"
    return f"GitHub 返回 HTTP {code}。离线环境可忽略此提示。"


def _explain_net_error(e: BaseException) -> str:
    """把网络/证书错误翻译成用户能动手的信息。

    **证书错误与网络不通必须分开说。** 它们的处理办法完全不同：

    - 证书校验失败 → 是这台机器与包内证书的信任链问题，重试一万次也一样，
      要改的是证书配置（见 `_ssl_context` 的说明）；
    - 超时/连不上 → 是网络问题，换个网络或等一会儿可能就好了。

    混成一句「连不上 GitHub」，用户会以为是自己网络的问题，反复重试，
    而真实原因是证书，永远好不了。macOS 上就踩过这个。
    """
    text = str(e)
    lowered = text.lower()

    # urllib 会把底层异常包成 URLError(reason=...)，这里把两条路径都看一遍
    reason = getattr(e, "reason", None)
    if reason is not None:
        text = f"{text} {reason}"
        lowered = text.lower()

    if "certificate_verify_failed" in lowered or \
            "certificate verify failed" in lowered or \
            "unable to get local issuer" in lowered or \
            "ssl" in lowered and "certificate" in lowered:
        return ("HTTPS 证书校验失败。这台机器上的程序没找到可信的根证书，"
                "不是网络不通，重试也不会好。"
                "如果你能上网，请把这条提示发给维护者——这是包内证书配置的问题。")

    if "timed out" in lowered or "timeout" in lowered:
        return "连接 GitHub 超时。检查网络，或稍后重试；离线环境可忽略此提示。"

    if "name or service not known" in lowered or \
            "nodename nor servname" in lowered or \
            "getaddrinfo failed" in lowered or \
            "temporary failure in name resolution" in lowered:
        return "解析不了 api.github.com。看起来是 DNS 或断网，请检查网络连接。"

    if "connection refused" in lowered or "connection reset" in lowered:
        return "连接被拒绝或中断。可能有防火墙/代理拦截，请检查网络设置。"

    return f"连不上 GitHub：{text}"


def check() -> dict:
    """查最新版。**不抛异常**：更新检查失败不该影响任何功能。"""
    out = {
        "available": available(),
        "current": current_version(),
        "latest": None,
        "has_update": False,
        "platform": platform_tag(),
        "page": RELEASES_PAGE,
        "notes": "",
        "published_at": None,
        "disabled": _disabled(),
        "error": None,
    }
    if out["disabled"]:
        # 不静默返回「已是最新」——那会让用户以为真的检查过了
        out["error"] = f"更新检查已关闭（环境变量 {ENV_DISABLE}）"
        return out

    try:
        releases = _releases()
    except urllib.error.HTTPError as e:
        out["error"] = _explain_http_error(e)
        return out
    except (urllib.error.URLError, OSError, ValueError) as e:
        out["error"] = _explain_net_error(e)
        return out

    if not releases:
        out["error"] = "仓库里还没有正式发布版本。"
        return out

    rel = _latest(releases)
    out["latest"] = (rel.get("tag_name") or "").lstrip("vV") or None
    out["notes"] = (rel.get("body") or "")[:4000]
    out["published_at"] = rel.get("published_at")
    out["has_update"] = bool(out["latest"]) and is_newer(out["latest"], out["current"])

    manifest, code_zip, full_zip = _asset_trio(rel)
    if out["has_update"] and manifest is None:
        # 有新版但没有本平台的包（例如只发了 Windows）。如实说明，
        # 否则用户会反复点「更新」而永远失败。
        out["error"] = (f"最新版 {out['latest']} 没有为 {out['platform']} "
                        f"提供安装包，请到发布页手动下载。")
        out["has_update"] = False
    return out


# ---------------------------------------------------------------- 计划

# 本地记录的「本次安装/上次更新后的清单」。
#
# 用途只有一个：判断磁盘上某个代码层文件是「这一版本来就该有的」还是
# 「上一版留下的残留」。没有这份记录，就只能靠 `removed` 字段人工维护，
# 漏写一个就是一份删不掉的内容。
INSTALLED_MANIFEST = DATA_DIR / "installed-files.json"


def _installed_files() -> set[str] | None:
    """读本地记录的清单路径集合。没有记录时返回 None。

    None 与空集合**必须区分开**：None 表示「不知道当初装了哪些文件」，
    此时绝不能推断删除——那会把用户手工加进 agent/ 或 docs/ 的文件
    当成残留删掉。空集合表示「确实一个文件都没装」，只在测试里出现。
    """
    try:
        data = json.loads(INSTALLED_MANIFEST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    files = data.get("files")
    if not isinstance(files, list):
        return None
    return {f for f in files if isinstance(f, str)}


def _save_installed_files(paths) -> None:
    """记下更新完成后磁盘上应有的代码层文件清单。"""
    try:
        INSTALLED_MANIFEST.parent.mkdir(parents=True, exist_ok=True)
        INSTALLED_MANIFEST.write_text(json.dumps({
            "files": sorted(paths),
            "at": datetime.now().isoformat(timespec="seconds"),
            "version": current_version(),
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as e:
        log.warning("记录已安装清单失败：%s", e)


def _infer_stale_dist_files(new_files: dict, already: list[str]) -> list[str]:
    """前端产物目录里的旧文件。

    ## 为什么这条要单独推断，不能靠 `installed-files.json`

    那份清单是更新器**自己**在更新成功后写的，新解压的包里根本没有它。
    于是「第一次从 1.1.0 更新到 1.1.1」时 `_installed_files()` 返回 None，
    任何基于「上次装过什么」的推断都退化成空列表——旧产物一个都清不掉。

    真实后果不是「多占几 MB」，而是**旧界面看起来完好无损**：
    浏览器缓存着旧的 `index.html`，它指名要 `index-DZMczc7i.js`；
    这个文件还在、返回 200，于是 1.1.0 的界面完整地跑了起来。
    用户看到的就是「更新了但功能没修好」。

    ## 为什么只清 `apps/web/dist/`

    这个目录是 Vite 的纯输出目录，**用户不会往里放东西**：源码在
    `apps/web/src/`，构建一次就整体重写。所以「清单里没有它」在这里
    可以直接等同于「上次构建的残留」。
    别的目录不能这样推断——`agent/`、`docs/` 里用户可能放自己的文件。

    ## 保守条件

    新清单里一个 `apps/web/dist/` 条目都没有时**什么都不做**。那说明这次
    更新根本不带前端（代码包不完整、或发布出错），此时按「清单里没有」
    去删会把整套前端删光，界面直接打不开。宁可留几个旧文件。
    """
    prefix = "apps/web/dist/"
    if not any(rel.startswith(prefix) for rel in new_files):
        return []

    base = ROOT / "apps" / "web" / "dist"
    if not base.is_dir():
        return []

    keep = set(new_files) | set(already)
    out: list[str] = []
    for f in sorted(base.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(ROOT).as_posix()
        if rel in keep:
            continue
        out.append(rel)
    return out


def _infer_stale_code_files(new_files: dict, already: list[str]) -> list[str]:
    """推断哪些代码层旧文件应该删掉。

    判据：**上次装过、这次不在了**。这是「文件被删」的唯一可靠信号——
    磁盘上多出来的东西可能是用户自己放的，不能碰；而「装过但现在没有」
    只能是上游删掉了它。

    没有任何已知清单时返回空列表：宁可漏删（用户可以手工清），
    也不能凭猜测删掉用户的文件。
    """
    installed = _installed_files()
    if not installed:
        return []
    keep = set(new_files) | set(already)
    out: list[str] = []
    for rel in sorted(installed):
        if rel in keep:
            continue
        try:
            target = _safe_delete_rel(rel)
        except UpdateError:
            # 运行时层、根文件、白名单外的一律跳过，不做「尽力删」
            continue
        if target.is_file():
            out.append(rel)
    return out


def plan() -> dict:
    """比对本地与最新版，算出要下载什么。**只读，不改任何东西。**"""
    if not available():
        raise UpdateError(
            "当前是源码运行，请用 git pull 更新；在线更新只对免安装包可用。")

    releases = _releases()
    if not releases:
        raise UpdateError("仓库里还没有正式发布版本。")
    rel = _latest(releases)
    manifest_asset, code_asset, full_asset = _asset_trio(rel)
    if manifest_asset is None:
        raise UpdateError(
            f"最新版没有为 {platform_tag()} 提供安装包。"
            f"请到 {RELEASES_PAGE} 手动下载。")

    try:
        manifest = _http_json(manifest_asset["browser_download_url"])
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UpdateError(f"取发布清单失败：{e}") from e
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise UpdateError("发布清单格式不对。")

    # 平台必须匹配。装错平台的包（Windows 包放进 Mac）会立刻崩，
    # 而崩的时候用户看到的是一句看不懂的导入错误。
    want = platform_tag()
    if manifest.get("platform") != want:
        raise UpdateError(
            f"发布清单是 {manifest.get('platform')} 平台的，与当前 {want} 不符。")

    files = manifest["files"]
    if not files:
        raise UpdateError("发布清单里没有文件列表。")

    changed: list[dict] = []
    for rel_path, meta in files.items():
        if not isinstance(meta, dict):
            continue
        if rel_path in SKIP_FILES:
            continue
        digest = str(meta.get("sha256") or "").lower()
        if len(digest) != 64:
            raise UpdateError(f"清单里 {rel_path} 的 hash 不合法。")
        target = _safe_rel(rel_path)
        local = _sha256(target) if target.is_file() else None
        if local == digest:
            continue
        changed.append({
            "path": rel_path,
            "sha256": digest,
            "size": int(meta.get("size") or 0),
            "layer": meta.get("layer") or _layer_of(rel_path),
            "state": "replace" if local else "add",
        })

    changed.sort(key=lambda x: x["path"])
    code_changed = [f for f in changed if f["layer"] == "code"]
    runtime_changed = [f for f in changed if f["layer"] == "runtime"]

    # 运行时层有差异就必须下完整包：它包含代码层，一次替换干净。
    need_full = bool(runtime_changed)

    # 清单里显式列出的待删除文件（发布端用 `removed` 字段给出）。
    removed: list[str] = []
    for rel_path in manifest.get("removed") or []:
        if not isinstance(rel_path, str):
            continue
        if rel_path in SKIP_FILES:
            continue
        target = _safe_delete_rel(rel_path)
        if target.is_file():
            removed.append(rel_path)

    # 只下代码包时，本地残留的**同层旧文件**也该清掉。
    #
    # 为什么不能只靠 `removed`：那份字段要人工维护，漏写一个就是内容残留。
    # 代码层的文件全部来自代码包，一个代码层文件既不在新清单里、又不在
    # 用户安装时的清单里，它必然是「上一版有、这一版没有」的残留。
    # 运行时层不动：那里的文件只能由完整包整体覆盖，逐个推断删除风险太大。
    if not need_full:
        removed.extend(_infer_stale_code_files(files, removed))
        # 前端产物单独再推一次：`installed-files.json` 在新解压的包里不存在，
        # 上面那条推断会退化成空列表，旧 JS/CSS 就永远清不掉。
        # 详见 `_infer_stale_dist_files` 的说明。
        removed.extend(_infer_stale_dist_files(files, removed))

    removed = sorted(set(removed))

    zips = []
    if need_full and full_asset is not None:
        zips.append({"kind": "full", "url": full_asset["browser_download_url"],
                     "size": full_asset.get("size"), "name": full_asset.get("name")})
    elif code_changed and code_asset is not None:
        zips.append({"kind": "code", "url": code_asset["browser_download_url"],
                     "size": code_asset.get("size"), "name": code_asset.get("name")})
    elif code_changed and code_asset is None:
        raise UpdateError("发布里缺少代码包，无法更新，请到发布页手动下载。")

    return {
        "from": current_version(),
        "to": (manifest.get("version") or "").lstrip("vV"),
        "platform": want,
        "tag": rel.get("tag_name"),
        "files": changed,
        "removed": removed,
        "download_bytes": sum(z["size"] or 0 for z in zips),
        "runtime_changed": need_full,
        "zips": zips,
        "notes": (rel.get("body") or "")[:4000],
        # 清单里的全部路径（含未变化的）。更新完成后据此记录「磁盘上应有的
        # 代码层文件」，下次更新才能推断出哪些是被上游删掉的。
        "_manifest_files": sorted(files),
    }


# ---------------------------------------------------------------- 进度

_progress: dict = {"running": False, "done": 0, "total": 0,
                   "stage": "idle", "message": "", "error": None}
_lock = threading.Lock()


def progress() -> dict:
    with _lock:
        return dict(_progress)


def _set(**kw) -> None:
    with _lock:
        _progress.update(kw)


# ---------------------------------------------------------------- 下载

def _download(url: str, dest: Path) -> None:
    if not url.startswith("https://"):
        raise UpdateError(f"下载地址不是 HTTPS，已拒绝：{url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")

    # 与 `_http_json` 同一套证书回退：下载走的是同一台主机，
    # 证书库选错了一样会在第 0 字节就失败。
    last: Exception | None = None
    for ctx in _contexts():
        req = urllib.request.Request(url, headers={
            "User-Agent": f"ExQM/{current_version()}"})
        try:
            with urllib.request.urlopen(req, timeout=300, context=ctx) as r, \
                    open(tmp, "wb") as f:
                shutil.copyfileobj(r, f, _CHUNK)
            tmp.replace(dest)
            return
        except (urllib.error.URLError, OSError) as e:
            tmp.unlink(missing_ok=True)
            last = e
            if not _is_cert_error(e):
                break
            log.warning("下载时证书验不过，换下一个证书库再试：%s", e)
    raise UpdateError(f"下载失败：{last}") from last


def _zip_member(names: set[str], rel_path: str) -> str | None:
    """在 zip 里找到 `rel_path` 对应的成员名。

    发布产物的 zip 有一层顶层目录（`ExQM-1.0.1-windows-x64/apps/...`），
    用户解压后得到的是一个自包含文件夹而不是几千个散文件。但**顶层目录名
    带版本号**，逐版都不同，所以不能写死 `ExQM/`。

    做法：先看有没有直接的 `rel_path`，没有就找出所有「以 `rel_path`
    结尾且层级比它多一层」的成员——那正是带一层顶层目录的情况。
    多候选时报错而不是猜，猜错会把文件写到错误位置。
    """
    if rel_path in names:
        return rel_path
    tail = "/" + rel_path
    cands = [n for n in names if n.endswith(tail) and n.count("/") == rel_path.count("/") + 1]
    if len(cands) == 1:
        return cands[0]
    if len(cands) > 1:
        raise UpdateError(
            f"安装包里有多个位置对应 {rel_path}：{', '.join(cands[:3])}，"
            f"无法确定该用哪个，已放弃更新。")
    return None


def _extract_verified(zip_path: Path, staging: Path, todo: list[dict]) -> int:
    """从 zip 里只解出 todo 里的文件，逐个校验 sha256。"""
    by_path = {f["path"]: f for f in todo}
    n = 0
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        for rel_path, f in by_path.items():
            member = _zip_member(names, rel_path)
            if member is None:
                raise UpdateError(
                    f"安装包里缺少 {rel_path}，清单与产物不一致，已放弃更新。")
            out = staging / rel_path
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            got = _sha256(out)
            if got != f["sha256"]:
                raise UpdateError(
                    f"{rel_path} 校验失败（期望 {f['sha256'][:12]}…，"
                    f"实际 {got[:12]}…），已放弃更新。")
            n += 1
            _set(done=n, message=f"已校验 {n}/{len(todo)}：{rel_path}")
    return n


# 更新后必须保持可执行位的文件。zip 里的可执行位在**解压环节**就丢了
# （见 scripts/build_release.py 里 make_zip 的说明），而 _extract_verified
# 是用 `zf.open` + copyfileobj 写的文件，拿到的永远是 0644。于是更新一次
# start.command 就把它变成不可执行——用户下次双击直接失败，且报错指向
# 一个「文件明明存在」的路径，极难自查。
_EXEC_FILES = frozenset({"start.command", "python/bin/python3",
                         "python/bin/python3.12", "启动.bat", "start.bat"})


def _install(staging: Path, todo: list[dict]) -> list[str]:
    """把 staging 里的文件搬到程序目录，旧文件先备份。"""
    done: list[str] = []
    for f in todo:
        rel_path = f["path"]
        target = _safe_rel(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file():
            bak = UPDATE_DIR / "backup" / rel_path
            bak.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(target, bak)
            except OSError:
                # 备份只是出事时的人工保险，失败不该拦下更新
                pass
        try:
            shutil.copy2(staging / rel_path, target)
        except OSError as e:
            raise UpdateError(
                f"无法写入 {rel_path}：{e}。"
                f"如果程序正在运行，请先关闭再更新。") from e
        # 补回可执行位。失败不影响更新本身（Windows 上没有这个概念），
        # 但 macOS 上丢了它启动脚本就失效，所以尽力补、不抛。
        if rel_path in _EXEC_FILES or "/bin/" in rel_path:
            try:
                target.chmod(target.stat().st_mode | 0o111)
            except OSError:
                pass
        done.append(rel_path)
    return done


def _remove_stale(rel_paths: list[str]) -> list[str]:
    """删掉新版包里已不存在的旧文件。返回实际删掉的路径。

    **删除前先备份**，与 `_install` 一致：删除比替换更不可逆，用户若因为
    别的原因想回退版本，备份是唯一能还原的东西。

    删不掉（文件被占用、权限不足）时**不抛错**，只记日志。理由：删除是
    清理动作，失败最多让磁盘上多一个没人引用的文件，不影响程序正确性；
    而为此把整次更新判失败，会让用户卡在「更新失败」上无法前进。
    """
    done: list[str] = []
    for rel_path in rel_paths:
        try:
            target = _safe_delete_rel(rel_path)
        except UpdateError as e:
            log.warning("跳过删除 %s：%s", rel_path, e)
            continue
        if not target.is_file():
            continue
        bak = UPDATE_DIR / "backup" / rel_path
        try:
            bak.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, bak)
        except OSError:
            pass
        try:
            target.unlink()
            done.append(rel_path)
        except OSError as e:
            log.warning("删除 %s 失败：%s", rel_path, e)
    return done


# ---------------------------------------------------------------- 执行

def apply() -> dict:
    """下载、校验、替换。同步执行，由路由层放到后台线程。

    任何一步失败都抛 `UpdateError`，程序目录保持原样。

    ## 更新期间禁止「随页面退出」

    替换要动几十到几百个文件，中途把进程关掉会让程序目录停在「一半新
    一半旧」——比更新失败严重得多，而且用户毫无预期（他只是顺手关了
    一个标签页）。所以整段用 `_hold_session_exit()` 包住。

    只 hold 不 stop：更新结束后服务照旧按心跳判定退不退出，
    用户不需要理解这里发生过什么。
    """
    with _lock:
        if _progress["running"]:
            raise UpdateError("已经有一个更新在进行中。")
        _progress.update(running=True, done=0, total=0,
                         stage="planning", message="正在比对文件…", error=None)
    try:
        with _hold_session_exit():
            return _apply_locked()
    finally:
        _set(running=False)


class _hold_session_exit:
    """更新期间挂住自动退出。没有装心跳判定器时什么都不做。"""

    _REASON = "在线更新正在进行"

    def __enter__(self):
        from .. import session

        w = session.watcher()
        if w is not None:
            w.hold(self._REASON)
        return self

    def __exit__(self, *exc):
        from .. import session

        w = session.watcher()
        if w is not None:
            w.release(self._REASON)
        return False


def _apply_locked() -> dict:
    """真正干活的部分。`apply()` 负责进度锁与「不许中途退出」。"""
    try:
        p = plan()
        todo = p["files"]
        to_remove = p.get("removed") or []
        if not todo and not to_remove:
            _set(stage="done", message="已是最新版本，无需更新")
            return {"updated": [], "removed": [], "version": p["to"],
                    "restart_required": False, "bytes": 0}

        if UPDATE_DIR.exists():
            shutil.rmtree(UPDATE_DIR, ignore_errors=True)
        UPDATE_DIR.mkdir(parents=True, exist_ok=True)
        staging = UPDATE_DIR / "stage"
        staging.mkdir(parents=True, exist_ok=True)

        total_bytes = p["download_bytes"]
        _set(total=len(todo), done=0, stage="downloading",
             message=f"需要更新 {len(todo)} 个文件，下载约 {_human(total_bytes)}")

        for z in p["zips"]:
            local = UPDATE_DIR / ("package.zip" if z["kind"] == "full" else "code.zip")
            _set(stage="downloading",
                 message=f"正在下载{'完整安装包' if z['kind'] == 'full' else '代码包'}"
                         f"（{_human(z['size'])}）…")
            _download(z["url"], local)
            _set(stage="verifying", message="正在校验文件…")
            _extract_verified(local, staging, todo)
            local.unlink(missing_ok=True)

        # 全部校验通过后才动程序目录；到这之前失败，程序都是原来的
        _set(stage="applying", message="正在替换文件…")
        done = _install(staging, todo)
        # 替换完成后清理旧文件。放在替换之后：先保证新文件到位，
        # 再删旧文件；反过来一旦删除成功而替换失败，用户就没有程序了。
        if to_remove:
            _set(stage="applying",
                 message=f"正在清理 {len(to_remove)} 个旧文件…")
        gone = _remove_stale(to_remove)
        # 记下这次更新后磁盘上应有的代码层文件，供下次推断残留
        _save_installed_files(set(p.get("_manifest_files") or []) | set(done))
        # 下载下来的 zip 与暂存目录用完就删。留着只会让 data/ 里多出
        # 几十 MB 的垃圾，而用户根本不知道那是什么。
        # 备份目录保留：替换出问题时它是唯一能人工还原的东西。
        for leftover in (staging, UPDATE_DIR / "code.zip",
                         UPDATE_DIR / "package.zip"):
            if leftover.is_dir():
                shutil.rmtree(leftover, ignore_errors=True)
            else:
                leftover.unlink(missing_ok=True)

        _write_state(p)
        parts = f"共替换 {len(done)} 个文件"
        if gone:
            parts += f"，清理 {len(gone)} 个旧文件"
        _set(stage="done", done=len(done),
             message=f"更新完成，{parts}。请重启程序。")
        return {"updated": done, "removed": gone, "version": p["to"],
                "restart_required": True, "bytes": total_bytes}
    except UpdateError as e:
        _set(stage="failed", error=str(e), message=str(e))
        raise
    except Exception as e:                       # noqa: BLE001
        log.exception("更新失败")
        _set(stage="failed", error=str(e), message=str(e))
        raise UpdateError(f"更新失败：{e}") from e


def _write_state(p: dict) -> None:
    """记录「已更新到哪个版本」，供设置页显示与排障。

    只写 `data/`（可写、不入 git）。**不改 VERSION 文件**：它描述的是
    这个包按哪次构建做的，更新只换了文件、没重新构建过，改它会让下次
    更新算错运行时层的差异。真实版本以代码里的 `__version__` 为准——
    所以更新后必须重启，重启后 `__version__` 才变成新版。
    """
    try:
        STATE_FILE.write_text(json.dumps({
            "target_version": p["to"],
            "tag": p["tag"],
            "from_version": p["from"],
            "at": datetime.now().isoformat(timespec="seconds"),
            "files": len(p["files"]),
            "download_bytes": p["download_bytes"],
            "runtime_changed": p["runtime_changed"],
            "note": "重启程序后生效",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def last_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
