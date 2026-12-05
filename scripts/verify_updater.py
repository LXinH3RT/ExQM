"""端到端验证更新器：用本地 HTTP 服务冒充 GitHub，跑真实的下载/校验/替换。

这个脚本只用于开发机验证，**不进包、不进发布产物**。

它做的事：
1. 起一个本地 HTTP 服务，按 GitHub Releases API 的形状回包；
2. 把 dist/ 里的 zip 与 manifest 当附件提供出去；
3. 把更新器的 API 基址临时指到本地；
4. 调用 `updater.plan()` / `updater.apply()`，逐项检查结果。

要验证的东西（都是真实会出问题的点）：
- 清单平台不匹配时必须拒绝（防止把 Windows 包装进 Mac）；
- hash 不符时必须整次作废，且程序目录保持原样；
- 只替换变化的文件，没变的一个字节都不动（比对 mtime）；
- 绝不碰 data/ 下的任何东西；
- 越界路径必须拒绝。

用法：
    python scripts/verify_updater.py <解压出来的包目录> <dist 目录>
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DIST = Path(sys.argv[2] if len(sys.argv) > 2 else "dist").resolve()
SRC_PKG = Path(sys.argv[1]).resolve()
if not (SRC_PKG / "VERSION").is_file():
    raise SystemExit(f"{SRC_PKG} 不像一个打了包的目录（没有 VERSION）")

def _scratch(prefix: str) -> Path:
    """给副本用的临时目录。

    不能用 `tempfile.mkdtemp()` 了事：受限环境里系统临时目录可能不可写，
    而 `tempfile.gettempdir()` 会**静默退回当前工作目录**——于是临时目录
    被建到仓库根下，跑一次多一个 `exqm-updverify-*`，还会被 `git status`
    看到。所以这里要显式排除「gettempdir 恰好等于工作目录」这种退回结果，
    再退而使用包内的 data/tmp。
    """
    root = Path(__file__).resolve().parent.parent
    cands = []
    tmp = Path(tempfile.gettempdir()).resolve()
    if tmp != Path.cwd().resolve() and tmp != root.resolve():
        cands.append(tmp)
    cands.append(root / "data" / "tmp")
    for base in cands:
        try:
            base.mkdir(parents=True, exist_ok=True)
            probe = base / f".w-{os.getpid()}"
            probe.write_bytes(b"")
            probe.unlink()
            return Path(tempfile.mkdtemp(prefix=prefix, dir=base))
        except OSError:
            continue
    raise SystemExit("找不到可写的临时目录")


WORK = _scratch("exqm-updverify-")
PKG = WORK / SRC_PKG.name
shutil.copytree(SRC_PKG, PKG, symlinks=True)

META = json.loads((PKG / "VERSION").read_text(encoding="utf-8"))
TAG = "exqm-test"

TAG_SUFFIX = META["platform"]
PKG_VERSION = META["version"]
attachments = {}
for f in DIST.iterdir():
    if not f.name.endswith((".zip", ".json")):
        continue
    if f"-{PKG_VERSION}-" not in f.name:
        continue
    if f"{TAG_SUFFIX}." not in f.name and f"-{TAG_SUFFIX}-" not in f.name:
        continue
    attachments[f.name] = f.read_bytes()
if not attachments:
    raise SystemExit(f"{DIST} 里没有 {PKG_VERSION} {TAG_SUFFIX} 的产物")
has_code = any(n.endswith("-code.zip") for n in attachments)
has_full = any(n.endswith(".zip") and not n.endswith("-code.zip")
               for n in attachments)
has_man = any(n.endswith(".manifest.json") for n in attachments)
if not (has_code and has_full and has_man):
    raise SystemExit(
        f"产物不全：完整包={has_full} 代码包={has_code} 清单={has_man}")
print("附件：" + ", ".join(sorted(attachments)))


served: dict[str, tuple[int, bytes]] = {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):                 # noqa: N802
        path = self.path.split("?")[0]
        if path == "/repos/x/y/releases":
            versions = served.get("__tag__", (0, b"1.0.2"))[1].decode()
            body = json.dumps([{
                "tag_name": f"v{versions}",
                "draft": False,
                "prerelease": False,
                "body": "测试用的发布说明",
                "published_at": "2026-12-01T00:00:00Z",
                "assets": [
                    {"name": name,
                     "browser_download_url":
                         f"http://127.0.0.1:{PORT}/dl/{name}",
                     "size": len(data)}
                    for name, data in attachments.items()
                ],
            }]).encode()
            self._send(200, body, "application/json")
            return
        if path.startswith("/dl/"):
            name = path[4:]
            data = attachments.get(name)
            if data is None:
                self._send(404, b'{"detail":"not found"}', "application/json")
                return
            self._send(200, data, "application/octet-stream")
            return
        self._send(404, b"{}", "application/json")

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


sys.path.insert(0, str(PKG / "apps" / "api"))
os.environ["TIKU_DATA_DIR"] = str(PKG / "data")
os.environ["TIKU_ASSETS_DIR"] = str(PKG / "assets")
os.chdir(PKG)

from app.services import updater          # noqa: E402
from app.version import platform_tag     # noqa: E402

updater.RELEASES_URL = f"http://127.0.0.1:{PORT}/repos/x/y/releases"
updater.RELEASES_PAGE = f"http://127.0.0.1:{PORT}/"

_orig_find_asset = updater._find_asset


def _find_asset_allow_http(release: dict, suffix: str):
    for a in release.get("assets") or []:
        url = a.get("browser_download_url") or ""
        name = a.get("name") or ""
        if name.endswith(suffix) and (
                url.startswith("https://")
                or url.startswith("http://127.0.0.1:")):
            return a
    return None


updater._find_asset = _find_asset_allow_http

_orig_fetch = updater._http_json


def _http_json_allow_http(url: str, timeout: int = updater.TIMEOUT):
    return _orig_fetch(url, timeout)


for fn_name in ("_download",):
    _orig = getattr(updater, fn_name)

    def _make(orig):
        def wrapper(url: str, dest: Path, *a):
            if url.startswith("http://127.0.0.1:"):
                name = url.rsplit("/", 1)[-1]
                data = attachments[name]
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                return
            return orig(url, dest, *a)
        return wrapper

    setattr(updater, fn_name, _make(_orig))


fails: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    mark = "OK  " if cond else "FAIL"
    print(f"  [{mark}] {name}{(' — ' + detail) if detail else ''}")
    if not cond:
        fails.append(name)


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 16), b""):
            h.update(c)
    return h.hexdigest()


def snapshot(root: Path) -> dict[str, tuple[int, float]]:
    """路径 → (size, mtime)，用来判断「有没有被碰过」。"""
    out = {}
    for f in root.rglob("*"):
        if f.is_file():
            st = f.stat()
            out[f.relative_to(root).as_posix()] = (st.st_size, st.st_mtime)
    return out


for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

print(f"包目录 {PKG}")
print(f"当前版本 {updater.current_version()} · 平台 {platform_tag()}")
print(f"伪造 GitHub 在 127.0.0.1:{PORT}\n")

print("[1] 平台不匹配")
man = next(n for n in attachments if n.endswith(".manifest.json"))
orig = attachments[man]
fake = json.loads(orig)
fake["platform"] = "plan9-sparc"
attachments[man] = json.dumps(fake).encode()
try:
    updater.plan()
    check("平台不符时拒绝", False, "居然通过了")
except updater.UpdateError as e:
    check("平台不符时拒绝", "不符" in str(e), str(e)[:60])
attachments[man] = orig

print("[2] 已是最新")
try:
    p = updater.plan()
    check("无差异时不下载任何文件", len(p["files"]) == 0,
          f"{len(p['files'])} 个文件")
    check("不需要完整包", not p["runtime_changed"])
except updater.UpdateError as e:
    check("plan 能跑通", False, str(e)[:80])

print("[3] 改一个文件后重新 plan")
target = PKG / "apps" / "api" / "app" / "config.py"
if not target.is_file():
    raise SystemExit("找不到 config.py，包目录不对？")
backup = target.read_bytes()
target.write_bytes(backup + b"\n# test-marker\n")
try:
    p = updater.plan()
    names = [f["path"] for f in p["files"]]
    check("只认出被改的那个文件", names == ["apps/api/app/config.py"],
          str(names))
    check("没有退化成完整包", p["download_bytes"] < 5_000_000,
          f"{p['download_bytes']} 字节")
    check("不需要完整包", not p["runtime_changed"])
except updater.UpdateError as e:
    check("plan 能跑通", False, str(e)[:80])

print("[4] data/ 不受影响")
data_dir = PKG / "data"
user_file = data_dir / "tiku.db"
user_file.write_bytes(b"user database content")
before_data = snapshot(data_dir)

print("[5] 执行更新")
untouched = PKG / "apps" / "api" / "app" / "main.py"
mt_before = untouched.stat().st_mtime
size_before = untouched.stat().st_size

try:
    r = updater.apply()
    check("更新成功", r.get("restart_required") is True, str(r)[:100])
    check("替换的文件数=1", len(r.get("updated") or []) == 1,
          str(r.get("updated")))
except updater.UpdateError as e:
    check("更新成功", False, str(e)[:120])
    r = {}

check("被改的文件已恢复", sha(target) == json.loads(orig)["files"][
    "apps/api/app/config.py"]["sha256"], sha(target)[:12])
check("未变化的文件没被碰", untouched.stat().st_mtime == mt_before
      and untouched.stat().st_size == size_before)

after_data = snapshot(data_dir)
check("data/ 一个字节都没动", after_data.get("tiku.db") == before_data.get("tiku.db"))
allowed_new = {"update-state.json"}
allowed_prefixes = ("tmp/update/",)
unexpected = [
    p for p in set(after_data) - set(before_data)
    if p not in allowed_new and not p.startswith(allowed_prefixes)
]
check("data/ 只多了更新记录与备份", not unexpected, str(unexpected)[:100])

if os.name == "posix":
    for rel in ("start.command", "python/bin/python3"):
        p = PKG / rel
        if not p.is_file():
            continue
        mode = p.stat().st_mode & 0o777
        check(f"{rel} 更新后仍可执行", bool(mode & 0o111),
              f"当前 0o{mode:o}")

print("[6] hash 不符时作废")
target.write_bytes(backup + b"\n# tampered-again\n")
bad_man = json.loads(orig)
bad_man["files"]["apps/api/app/config.py"]["sha256"] = "0" * 64
attachments[man] = json.dumps(bad_man).encode()
before_cfg = target.read_bytes()
try:
    updater.apply()
    check("hash 不符时抛错", False, "居然成功了")
except updater.UpdateError as e:
    check("hash 不符时抛错", "校验失败" in str(e), str(e)[:70])
    check("程序目录保持原样", target.read_bytes() == before_cfg)
attachments[man] = orig

print("[7] 越界路径")
for bad in ("../../../evil.py", "/etc/passwd", "data/tiku.db", "C:/x.py"):
    try:
        updater._safe_rel(bad)
        check(f"拒绝 {bad}", False, "居然通过了")
    except updater.UpdateError:
        check(f"拒绝 {bad}", True)

updater._find_asset = _orig_find_asset
user_file.unlink(missing_ok=True)
(PKG / "data" / "update-state.json").unlink(missing_ok=True)
srv.shutdown()

print()
if fails:
    print(f"失败 {len(fails)} 项：")
    for f in fails:
        print(f"  - {f}")
    raise SystemExit(1)
print("全部通过")
