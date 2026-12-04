"""版本号的唯一来源。

打包脚本、后端、启动器、前端都从这里读，**不要在其他地方再写一遍版本号**。
改版本时只改 `__version__`，然后跑 `python scripts/build_release.py`。

语义化版本（主.次.修订）：
- 修订号：只修 bug，题库数据结构不变；
- 次版本号：加功能或改数据库结构（`db.SCHEMA_VERSION` 会跟着变）；
- 主版本号：不兼容的安装形态变更。

版本号只用于「本地与 GitHub 最新发布」的比较，不参与任何业务判断。
"""
from __future__ import annotations

import platform

# 当前版本。打包产物、/api/version、前端「设置」页都取这一个值。
__version__ = "1.1.4"

# 更新检查的目标仓库。写死而不是可配置：用户机器上的题库不含任何
# 更新源信息，可配置只会多出一个被篡改的入口（把下载地址指向别处，
# 就能让应用执行任意文件）。私有部署要换源，请改代码重新打包。
REPO = "LXinH3RT/ExQM"
API_BASE = "https://api.github.com"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"

# 用户可见的更新开关。设为 0 可完全关掉检查（离线环境、内网部署）。
ENV_DISABLE = "TIKU_NO_UPDATE_CHECK"


def platform_tag() -> str:
    """发布产物的平台标识，必须与打包脚本写进清单的那个字符串一致。

    取值：`windows-x64` / `macos-arm64` / `macos-x64` / `linux-x64` 等。
    未知平台返回 `unknown-<machine>`，更新检查会因此找不到匹配产物并
    明确报错——比默默下载一个装不上的包好。
    """
    system = platform.system().lower()
    machine = (platform.machine() or "").lower()
    if machine in ("amd64", "x86_64", "x64"):
        arch = "x64"
    elif machine in ("arm64", "aarch64"):
        arch = "arm64"
    elif machine in ("i386", "i686", "x86"):
        arch = "x86"
    else:
        arch = machine or "unknown"

    if system == "windows":
        return f"windows-{arch}"
    if system == "darwin":
        return f"macos-{arch}"
    if system == "linux":
        return f"linux-{arch}"
    return f"unknown-{arch}"


def parse_version(text: str) -> tuple[int, ...]:
    """把 `v1.0.1` / `1.0.1` / `1.0` 解析成可比较的元组。

    只取开头的数字段。**遇到预发布标记就停**：`1.0.1-beta.2` 当作
    `(1, 0, 1)`，不当作 `(1, 0, 1, 2)`。否则预发布版会被判成比正式版
    更新（`1.0.1-beta.2` > `1.0.1`），用户会被提示升到一个作者还没打算
    公开的版本上。这个函数的目的不是完整 semver 解析，而是
    「不让一个怪异标签把更新检查搞崩」。

    段分隔符是 `.` 与 `-`；但 `-` 之后的一切都视为预发布后缀，直接丢弃。
    """
    s = str(text or "").strip().lstrip("vV")
    # `-` 之后是预发布标识（1.0.1-beta.2、1.0.1-rc1），整体不看
    s = s.split("-", 1)[0]
    parts: list[int] = []
    for chunk in s.split("."):
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
        if len(parts) >= 4:
            break
    return tuple(parts) or (0,)


def is_newer(latest: str, current: str) -> bool:
    """latest 是否比 current 新。按段逐个比，短的一方补 0。"""
    a, b = parse_version(latest), parse_version(current)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))

