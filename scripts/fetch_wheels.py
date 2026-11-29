"""从 PyPI 镜像手工抓取 wheel 并安装（绕过 pip 解析器卡死问题）。

用法：
    python fetch_wheels.py <包名> [<包名> ...]

只下载 cp312/py3-none-any/win_amd64 匹配的 wheel，解压到目标目录。
不做依赖解析——依赖需按顺序逐个给出。
"""
from __future__ import annotations

import io
import os
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

MIRROR = "https://mirrors.aliyun.com/pypi"
SIMPLE = MIRROR + "/simple"


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "exqm-fetch/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def normalise_pkg(pkg: str) -> str:
    """把包名归一成 simple 索引里的目录名。

    PEP 503 规定「比较时」把 `-`/`_`/`.` 视作等价，但**目录名本身**
    各镜像并不一致：阿里云镜像对 `pydantic-core` 只提供连字符形式，
    用下划线会 404。PyPI 官方也是连字符。
    因此统一转连字符、小写——这是分布名（distribution name）的常见写法。
    """
    return re.sub(r"[-_.]+", "-", pkg).lower()


def latest_wheel(pkg: str, want: str | None = None) -> tuple[str, str, str]:
    """返回 (版本, 下载地址, 文件名)。优先 cp312 win_amd64，其次 py3-none-any。"""
    html = http_get(f"{SIMPLE}/{normalise_pkg(pkg)}/").decode("utf-8", "ignore")
    rows = re.findall(r'<a href="([^"]+)"[^>]*>([^<]+)</a>', html)
    candidates = []
    for href, text in rows:
        fn = text.strip()
        if not fn.endswith(".whl"):
            continue
        if ".dist-info" in fn:
            continue
        low = fn.lower()
        if "cp312" in low and "win_amd64" in low:
            score = 3
        elif "py3-none-any" in low:
            score = 2
        elif "py2.py3-none-any" in low:
            score = 2
        else:
            continue
        norm = normalise_pkg(pkg)
        m = re.match(r"^([A-Za-z0-9_.\-]+?)-(\d[^-]*)-", fn)
        if not m:
            continue
        # wheel 文件名里的项目名同样可能用 `_` 或 `-`，归一后再比
        if normalise_pkg(m.group(1)) != norm:
            continue
        ver = m.group(2)
        if want and ver != want:
            continue
        candidates.append((score, ver_key(ver), href, fn, ver))
    if not candidates:
        raise RuntimeError(f"{pkg}{'==' + want if want else ''}: 未找到可用的 wheel")
    # 先按版本排序，同版本再优先平台专用 wheel
    candidates.sort(key=lambda x: (x[1], x[0]))
    score, _, href, fn, ver = candidates[-1]
    url = href
    if not url.startswith("http"):
        url = MIRROR + "/" + url.lstrip("./").replace("../../", "")
    return ver, url, fn


def ver_key(v: str):
    """版本排序键。预发布版本（a/b/rc/dev/alpha/beta/post）排在稳定版之前。"""
    norm = v.lower().replace("-", ".").replace("_", ".")
    # 任一版本段以预发布标记开头，即视为预发布
    is_pre = bool(re.search(r"(^|\.)(a|b|rc|dev|alpha|beta|c|pre|preview|post)[.\d]*($|\.)", norm))
    parts = [p for p in norm.split(".") if p]
    nums = []
    for p in parts:
        m = re.match(r"^(\d+)", p)
        if m:
            nums.append(int(m.group(1)))
        elif p in ("a", "alpha", "b", "beta", "rc", "c", "pre", "preview", "dev", "post"):
            break
        else:
            break
    while len(nums) < 4:
        nums.append(0)
    # 稳定版取 1，预发布取 0
    return (0 if is_pre else 1, nums[:4])


def install(pkg: str, target: Path) -> None:
    spec = pkg
    want = None
    if "==" in spec:
        spec, want = spec.split("==", 1)
        want = want.strip()
    ver, url, fn = latest_wheel(spec, want)
    print(f"  {spec} {ver}  <- {fn}")
    data = http_get(url)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(target)


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    target = Path(sys.argv[1])
    target.mkdir(parents=True, exist_ok=True)
    for pkg in sys.argv[2:]:
        try:
            install(pkg, target)
        except Exception as e:
            print(f"  [FAIL] {pkg}: {e}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
