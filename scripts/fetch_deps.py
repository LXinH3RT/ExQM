"""从 PyPI 镜像直接抓 wheel/源码包并解到目录里（不调用 pip）。

## 为什么要绕开 pip

在本项目的开发机上，`pip install` 的解析阶段会无限期挂住（CPU 占满、
不产出任何输出），`pip install --no-deps` 也一样。这是本机的既有问题，
`scripts/fetch_wheels.py` 就是为绕开它而写的，但那份只做「最新的
cp312 win_amd64」，不适合打包用——打包要**跨平台**且**版本钉死**。

所以这里重写一版，专门服务打包：

- 版本从 `requirements-pack.txt` 读，`==` 钉死，不解析版本区间；
- 目标平台由参数给出（`win-amd64` / `macos-arm64` / `macos-x64` /
  `linux-x64`），据此挑 wheel 标签，**因此可以在 Windows 上给 Mac 抓包**；
- 纯 Python 包（`py3-none-any`）两边共用；
- 遇到没有对应 wheel 的二进制包直接报错退出，不静默降级——降级的
  后果是打到包里才发现导入失败，那时已经很难查了。

## 安全

只用 HTTPS + 国内镜像（阿里云）。镜像不可用时依次回落到 USTC、腾讯、
PyPI 官方。wheel 是 zip，解包时**校验成员路径不越界**（zip 里可以塞
`../` 条目，解出来会写到目标目录外面）。

用法（由 build_release.py 调用，也可单独用）：
    python scripts/fetch_deps.py --target win-amd64 --dest out/deps
    python scripts/fetch_deps.py --target macos-arm64 --dest out/deps --list
"""
from __future__ import annotations

import argparse
import hashlib
import io
import re
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQ_FILE = ROOT / "scripts" / "requirements-pack.txt"

# 国内镜像优先；末尾放官方源作为最后手段。
# 顺序不是随意的：阿里云实测完整且稳定；清华对本项目的某个版本返回过
# 403；官方源单个请求曾耗到 100 秒以上，只用作兜底。
MIRRORS = [
    "https://mirrors.aliyun.com/pypi/simple",
    "https://mirrors.cloud.tencent.com/pypi/simple",
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://pypi.org/simple",
]

TARGETS = {
    # 目标 → (可接受的平台标签, 是否 posix)
    #
    # 匹配规则见 `_plat_matches`：标签按 `.` 拆成多个候选，逐个判。
    # macOS 的标签有几种写法，都必须认：
    #   macosx_11_0_arm64           arm64 专用
    #   macosx_10_13_universal2     一个文件同时含 arm64 与 x86_64
    #   macosx_10_9_x86_64          Intel 专用
    # `universal2` 尤其不能漏：uvloop 只发这个标签，漏了就会报
    # 「没有适配的 wheel」——而其实有，只是标签名不同。
    "win-amd64":  (("win", "amd64"), False),
    "win-arm64":  (("win", "arm64"), False),
    "macos-arm64": (("mac", "arm64"), True),
    "macos-x64":  (("mac", "x64"), True),
    "linux-x64":  (("linux", "x64"), True),
}

# 目标 → 该平台"无 wheel"的包（装源码包也编不出来，只能明确不支持）
_NO_WHEEL = {
    "uvloop": {"win_amd64", "win_arm64"},
}


def _fix_stdout_encoding() -> None:
    """让脚本在 cp1252 / cp936 控制台里也能打印中文。

    Windows 的系统默认编码不是 UTF-8，`print("抓取…")` 会抛
    `UnicodeEncodeError: 'charmap' codec can't encode characters`。
    开发机是 UTF-8 所以看不到，CI 的英文版 Windows 上一跑就崩。
    """
    for stream in (sys.stdout, sys.stderr):
        enc = (getattr(stream, "encoding", "") or "").lower()
        if enc in ("utf-8", "utf8"):
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass


def say(msg: str) -> None:
    print(f"  {msg}", flush=True)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _ver_key(v: str) -> tuple:
    """版本排序键。够用即可：只处理 `1.2.3` / `1.2.3.post1` 这类。"""
    nums = []
    for part in re.split(r"[.\-+]", v):
        m = re.match(r"^(\d+)", part)
        if m:
            nums.append(int(m.group(1)))
        else:
            break
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums[:4])


def parse_requirements(path: Path = REQ_FILE) -> list[dict]:
    """读 requirements-pack.txt。

    只支持打包用得到的子集：`name==version` 加可选的
    `; win` / `; posix` 标记。写别的语法会明确报错，不悄悄忽略。
    """
    out: list[dict] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        cond = None
        if ";" in line:
            line, cond = line.split(";", 1)
            cond = cond.strip().lower()
            line = line.strip()
        if "==" not in line:
            raise SystemExit(f"requirements-pack.txt 里这行不是 `name==version`：{raw!r}")
        name, ver = line.split("==", 1)
        out.append({"name": name.strip(), "version": ver.strip(), "when": cond})
    return out


def applies_to(req: dict, posix: bool) -> bool:
    w = req["when"]
    if w is None:
        return True
    if w == "win":
        return not posix
    if w == "posix":
        return posix
    raise SystemExit(f"不认识的平台标记：{w!r}（只支持 win / posix）")


# ---------------------------------------------------------------- 索引

def _fetch(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "exqm-pack/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _index(pkg: str) -> tuple[str, str]:
    """取 simple 索引页，逐个镜像试。返回 (HTML, 实际使用的页面 URL)。

    **必须把页面 URL 一起返回。** 索引里的 href 是相对地址（形如
    `../../packages/52/b3/.../x.whl`），要相对**这个页面**解析才对。
    早先按 `<mirror>/` 拼，结果少了一层 `/pypi`，全部 404——而且报错
    长得像「镜像没有这个包」，很有误导性。
    """
    errors = []
    for base in MIRRORS:
        page = f"{base}/{_norm(pkg)}/"
        try:
            return _fetch(page).decode("utf-8", "replace"), page
        except urllib.error.HTTPError as e:
            errors.append(f"{base}: HTTP {e.code}")
        except (urllib.error.URLError, OSError) as e:
            errors.append(f"{base}: {e}")
    raise SystemExit(f"{pkg}: 所有镜像都取不到索引\n    " + "\n    ".join(errors))


_WHEEL_RE = re.compile(r"^(?P<name>[^-]+)-(?P<ver>[^-]+)(?:-(?P<build>\d[^-]*))?"
                       r"-(?P<py>[^-]+)-(?P<abi>[^-]+)-(?P<plat>[^-]+)\.whl$")


def _py_tag_ok(py: str, abi: str) -> bool:
    """解释器标签是否兼容 CPython 3.12。

    要处理的写法：
      - `cp312`：精确匹配；
      - `cp311` + `abi3`：稳定 ABI，3.12 可用；
      - `cp39`/`cp310`… 且非 abi3：不行；
      - `py3`：通用；
      - **`py2.py3`**：压缩过的「两者都行」。早先只判 `startswith("py3")`，
        把 `py2.py3` 误判成不兼容，于是 colorama 这种纯 Python 包直接
        报「没有适配目标平台的 wheel」——错误信息还指向二进制编译，
        方向完全错了。
    """
    tags = py.split(".")
    for t in tags:
        if t.startswith("py3") or t in ("py2", "py30", "py31"):
            # py3 / py30 这类都覆盖 3.x；py2 单列时靠后面的 py3 命中
            if t.startswith("py3"):
                return True
        if t.startswith("cp"):
            m = re.match(r"^cp3(\d+)$", t)
            if not m:
                continue
            minor = int(m.group(1))
            if minor == 12:
                return True
            if minor < 12 and abi.startswith("abi3"):
                return True
    return False


def _plat_matches(plat: str, target: tuple[str, str]) -> int:
    """这个平台标签适配目标吗？返回权重（0 表示不适配）。

    目标形如 `("mac", "arm64")`。要处理的真实写法：

        标签                                    mac-arm64  mac-x64  win-amd64
        ----------------------------------------------------------------
        any                                        0        0        0
        macosx_11_0_arm64                          2        -        -
        macosx_10_13_universal2                    2        2        -
        macosx_10_13_x86_64                        -        3        -
        win_amd64                                  -        -        3
        win32                                      -        -        -
        manylinux2014_x86_64                       -        -        -

    纯 `any` 由调用方单独处理（权重 0 表示「通用」）。
    `universal2` 对两种 mac 架构都算适配，但权重低于架构专用
    wheel——专用版体积更小、也更快。
    """
    os_kind, arch = target
    best = 0
    for cand in plat.split("."):
        low = cand.lower()
        if low == "any":
            continue
        if os_kind == "mac" and low.startswith("macosx"):
            if "universal2" in low:
                best = max(best, 2)
            elif "arm64" in low and arch == "arm64":
                best = max(best, 3)
            elif ("x86_64" in low or low.endswith("_intel")) and arch == "x64":
                best = max(best, 3)
        elif os_kind == "win" and low.startswith("win"):
            if arch == "amd64" and low in ("win_amd64", "win64"):
                best = max(best, 3)
            elif arch == "arm64" and low == "win_arm64":
                best = max(best, 3)
        elif os_kind == "linux" and ("linux" in low or "linux" in cand):
            has64 = "x86_64" in low or "amd64" in low
            hasArm = "aarch64" in low or "arm64" in low
            if arch == "x64" and has64:
                best = max(best, 3)
            elif arch == "arm64" and hasArm:
                best = max(best, 3)
    return best


def _wheel_rank(fname: str, target: tuple[str, str]) -> tuple | None:
    """给一个 wheel 文件名打分；不适用于目标平台则返回 None。

    分数越高越优先。纯 Python 的 `py3-none-any` 分数低但通用，
    平台专用 wheel 分数高。
    """
    m = _WHEEL_RE.match(fname)
    if not m:
        return None
    py, abi, plat = m.group("py"), m.group("abi"), m.group("plat")
    if not _py_tag_ok(py, abi):
        return None
    if plat == "any":
        return (1, 0)
    w = _plat_matches(plat, target)
    if w == 0:
        return None
    return (2, w)


def _same_version(a: str, b: str) -> bool:
    """版本是否等价，忽略尾随的 `.0`。

    wheel 文件名里的版本是**规范化后的**：`17.4.0` 会写成 `17.4`，
    `1.2.0.post1` 可能写成 `1.2.post1`。直接用字符串比会漏掉大量包，
    报错却是「没有适配目标平台的 wheel」——方向完全错。必须按元组比。
    """
    return _ver_key(a) == _ver_key(b)


def _is_prerelease(v: str) -> bool:
    """版本串里带 alpha/beta/rc/dev/pre 等标记。"""
    return bool(re.search(r"(?i)(a|b|rc|dev|alpha|beta|pre|preview)\d*$",
                          re.sub(r"[._-]", "", v)))


def pick_wheel(pkg: str, want_version: str, target: tuple[str, str],
               allow_sdist: bool = False) -> tuple[str, str, str]:
    """返回 (版本, 下载地址, 文件名)。找不到就报错。"""
    html, page = _index(pkg)
    rows = re.findall(r'href="([^"]+)"[^>]*>([^<]+)</a>', html)
    cands = []
    sdists = []
    for href, text in rows:
        fname = text.strip()
        if fname.endswith(".whl"):
            if _norm(fname.split("-")[0]) != _norm(pkg):
                continue
            m = _WHEEL_RE.match(fname)
            if not m or not _same_version(m.group("ver"), want_version):
                continue
            rank = _wheel_rank(fname, target)
            if rank is None:
                continue
            # 同版本里优先**正式版**：`0.4.6` 与 `0.4.6rc1` 的版本元组
            # 相同，只按元组排序会挑到 rc（实测 colorama 就中了招标，
            # 报错「解包后版本是 0.4.6rc1」）。这里给预发布降一档。
            exact = 0 if _is_prerelease(m.group("ver")) else 1
            cands.append((rank, exact, _abs_url(href, page), fname))
        elif fname.endswith((".tar.gz", ".zip")):
            base = fname[: -7] if fname.endswith(".tar.gz") else fname[:-4]
            if _norm(base.split("-")[0]) != _norm(pkg):
                continue
            rest = base[len(pkg) + 1:] if base.startswith(pkg) else base
            if not _same_prefix_version(rest, want_version):
                continue
            sdists.append((_abs_url(href, page), fname))

    if cands:
        cands.sort(key=lambda x: (x[0], x[1], -len(x[3])))
        _, _, url, fname = cands[-1]
        return want_version, url, fname

    if allow_sdist and sdists:
        url, fname = sdists[-1]
        return want_version, url, fname

    raise SystemExit(
        f"{pkg}=={want_version}: 没有适配目标平台的 wheel。\n"
        f"    目标平台：{target[0]}-{target[1]}\\n"
        f"    这是二进制包，源码包装在构建机上编不出目标平台的扩展。")


def _same_prefix_version(rest: str, want: str) -> bool:
    """源码包文件名里版本后面可能还带 `-1` 之类的后缀，取开头一段比。"""
    m = re.match(r"^(\d[\w.]*?)(?:\.tar|\.zip|$)", rest)
    if not m:
        return False
    return _same_version(m.group(1), want) or rest.startswith(want)


def _abs_url(href: str, page: str) -> str:
    """把索引里的相对地址补全。

    索引页里的 href 形如 `../../packages/52/b3/.../x.whl`，相对的是
    **页面自己的 URL**。用 urljoin 解析，别手写字符串截断——不同镜像的
    相对层数不一样（阿里云多一层 `/pypi`，官方源没有）。
    """
    if href.startswith(("http://", "https://")):
        return href
    from urllib.parse import urljoin
    return urljoin(page, href)


def _download(url: str) -> bytes:
    """下载，镜像间回落。"""
    tried = []
    for _ in range(len(MIRRORS) + 1):
        try:
            return _fetch(url, timeout=300)
        except (urllib.error.URLError, OSError) as e:
            tried.append(f"{url[:70]}: {e}")
            # 换镜像重试同一路径：把 host 部分替换掉
            url = _swap_mirror(url)
            if url is None:
                break
    raise SystemExit("下载失败：\n    " + "\n    ".join(tried))


def _swap_mirror(url: str) -> str | None:
    """把 URL 的镜像前缀换成下一个。返回 None 表示换不动了。"""
    for i, base in enumerate(MIRRORS):
        if url.startswith(base):
            nxt = MIRRORS[(i + 1) % len(MIRRORS)]
            return nxt + url[len(base):]
    return None


# ---------------------------------------------------------------- 解包

def extract_wheel(data: bytes, dest: Path, fname: str) -> None:
    """把 wheel 当 zip 解开。

    wheel 的顶层就是 site-packages 的内容（`foo/`、`foo-1.0.dist-info/`），
    直接平铺到 dest 即可，与 pip 装出来的布局一致。

    **必须校验成员路径**：zip 里可以塞 `../../x` 条目，解出来会写到
    dest 外面。这里逐个判断解析后的绝对路径是否仍在 dest 内。
    """
    dest.mkdir(parents=True, exist_ok=True)
    base = dest.resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            name = info.filename
            if name.endswith("/"):
                continue
            target = (base / name).resolve()
            if not target.is_relative_to(base):
                raise SystemExit(f"{fname}: 包含越界路径 {name!r}，已拒绝解包")
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                out.write(src.read())
            # 保留可执行位（wheel 里 .so / 脚本需要）
            mode = (info.external_attr >> 16) & 0o777
            if mode:
                try:
                    target.chmod(mode)
                except OSError:
                    pass


def installed_version(dest: Path, pkg: str) -> str | None:
    """从 dest 里的 dist-info 读出已装版本（用于校验与去重）。

    **不要靠解析 dist-info 目录名。** 目录名里项目名和版本都用 `-` 分隔，
    而项目名本身可能含 `-`（`python-multipart-0.0.34.dist-info`），
    版本号里也可能含 `.`/`-`（`python_dotenv-1.2.4.dist-info`）。
    按分隔符切再归一化，会把 `1.2.4` 归一成 `1-2-4`——实测踩到，
    报错是「解包后版本是 1-2-4，期望 1.2.4」，看着像下载错了包。

    可靠做法是读 dist-info 里的 `METADATA`，它头部的 `Name:` 与
    `Version:` 是规范字段，不受目录命名风格影响。
    """
    want = _norm(pkg)
    for d in dest.glob("*.dist-info"):
        meta = d / "METADATA"
        name = ver = None
        try:
            with open(meta, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("Name: "):
                        name = line[6:].strip()
                    elif line.startswith("Version: "):
                        ver = line[9:].strip()
                    elif not line.strip():
                        break          # 空行之后是正文，头部结束
        except OSError:
            continue
        if name and ver and _norm(name) == want:
            return ver
    return None


def size_of(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0


# ---------------------------------------------------------------- 主流程

def fetch_all(target: str, dest: Path, *, verbose: bool = True) -> dict:
    """抓取并解包全部依赖。返回统计信息。"""
    if target not in TARGETS:
        raise SystemExit(f"未知目标平台 {target}，可选：{', '.join(TARGETS)}")
    tgt, posix = TARGETS[target]
    reqs = [r for r in parse_requirements() if applies_to(r, posix)]

    dest.mkdir(parents=True, exist_ok=True)
    ok, skipped = [], []
    for r in reqs:
        name, ver = r["name"], r["version"]
        if target in _NO_WHEEL.get(_norm(name), set()):
            # 这个平台本来就不该有它（uvloop 只有 posix 版）
            skipped.append(f"{name}（该平台无此包）")
            continue
        have = installed_version(dest, name)
        # 用元组比而不是字符串比：wheel 里的版本是规范化过的，
        # `17.4.0` 会写成 `17.4`，字符串比会误判成版本不符
        if have and _same_version(have, ver):
            skipped.append(f"{name}=={ver}（已就位）")
            continue
        try:
            _, url, fname = pick_wheel(name, ver, tgt)
        except SystemExit as e:
            raise SystemExit(f"{target}: {e}") from e
        if verbose:
            say(f"{name} {ver} <- {fname}")
        extract_wheel(_download(url), dest, fname)
        got = installed_version(dest, name)
        if not got or not _same_version(got, ver):
            raise SystemExit(f"{name}: 解包后版本是 {got}，期望 {ver}")
        ok.append(f"{name}=={ver}")

    return {"target": target, "installed": ok, "skipped": skipped,
            "files": len(list(dest.rglob("*"))), "bytes": size_of(dest)}


def main() -> int:
    _fix_stdout_encoding()
    ap = argparse.ArgumentParser(description="抓取打包用依赖（不经过 pip）")
    ap.add_argument("--target", required=True, choices=sorted(TARGETS))
    ap.add_argument("--dest", required=True)
    ap.add_argument("--list", action="store_true", help="只列出计划，不下载")
    args = ap.parse_args()

    dest = Path(args.dest).resolve()
    if args.list:
        tgt, posix = TARGETS[args.target]
        for r in parse_requirements():
            if applies_to(r, posix):
                print(f"{r['name']}=={r['version']}")
        return 0

    info = fetch_all(args.target, dest)
    print(f"\n{info['target']}: {len(info['installed'])} 个包，"
          f"{info['files']} 个文件，{info['bytes'] / 1024 / 1024:.1f} MB")
    for s in info["skipped"]:
        print(f"  跳过 {s}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
