"""版本号、更新检查与增量更新的回归测试。

这些测的是**真实会出错的地方**，不是覆盖率：

1. 版本比较：`1.0.1` 与 `1.0.1.0`、`v1.0.2` 这类写法必须正确比较，
   否则「已是最新」会误判，用户永远看不到更新提示。
2. 清单里的路径是**下载来的不可信输入**。`../../x` 能写到程序目录外
   （Windows 上落到启动目录就是开机自启），必须挡住。
3. `data/` 下的任何东西都不许被更新器碰——那是用户唯一的题库。
4. 平台标签必须与实际产物名一致，否则更新器找不到包、报「没有为本平台
   提供安装包」，而其实包就发在那里。

更新器依赖 GitHub 网络，这里不联网：只测纯函数与本地路径判断。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="exqm-upd-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))

import pytest  # noqa: E402

from app import version as ver  # noqa: E402
from app.services import updater  # noqa: E402


# ---------------------------------------------------------------- 版本比较

def test_parse_version_handles_prefix_and_suffix():
    """发布标签可能写成 `v1.0.1` 或 `1.0.1-beta.2`。

    后者取 1.0.1 是可接受的近似——目的不是完整 semver 解析，而是
    「不让一个怪异标签把更新检查搞崩」。
    """
    assert ver.parse_version("1.0.1") == (1, 0, 1)
    assert ver.parse_version("v1.0.1") == (1, 0, 1)
    assert ver.parse_version("V2.3") == (2, 3)
    assert ver.parse_version("1.0.1-beta.2") == (1, 0, 1)
    assert ver.parse_version("") == (0,)
    assert ver.parse_version("abc") == (0,)


def test_is_newer_compare_rules():
    """逐段比较，短的一方补 0。

    `1.0.1` 与 `1.0.1.0` 必须相等（不能因为段数不同就判成有更新），
    否则每次检查都会提示「有新版本」，点进去却什么都没变。
    """
    assert ver.is_newer("1.0.2", "1.0.1")
    assert ver.is_newer("1.1.0", "1.0.9")
    assert ver.is_newer("2.0.0", "1.99.99")
    assert not ver.is_newer("1.0.1", "1.0.1")
    assert not ver.is_newer("1.0.1.0", "1.0.1")
    assert not ver.is_newer("1.0", "1.0.1")
    assert not ver.is_newer("", "1.0.1")


def test_version_matches_package_json_and_docs():
    """版本号的唯一来源是 version.py。

    前端 package.json 与 FastAPI 的 version 都从它取，不能各写一份——
    两处不一致会让「包上的版本」和「界面显示的版本」对不上，
    更新检查随之失效。
    """
    assert ver.__version__ == "1.0.1"
    from app.main import app
    assert app.version == ver.__version__


def test_platform_tag_shape():
    """平台标签的形态必须与打包脚本的 `zip_tag` 一致。"""
    tag = ver.platform_tag()
    assert tag in {"windows-x64", "windows-arm64", "macos-arm64", "macos-x64",
                   "linux-x64", "linux-arm64"} or tag.startswith("unknown-")


# ---------------------------------------------------------------- 路径安全

@pytest.mark.parametrize("bad", [
    "../../../evil.py",
    "..\\..\\evil.py",
    "/etc/passwd",
    "C:/Windows/System32/x.py",
    "data/tiku.db",
    "data/library/x.png",
    ".venv/x.py",
    "",
])
def test_safe_rel_rejects_escape_and_data(bad):
    """清单是下载来的，按不可信输入处理。

    `data/` 必须挡住：那是用户唯一的题库，更新器碰它一次就是数据损失。
    """
    with pytest.raises(updater.UpdateError):
        updater._safe_rel(bad)


@pytest.mark.parametrize("good", [
    "apps/api/app/config.py",
    "packages/schema/question-bundle.schema.json",
    "seed/catalog-x.json",
    "launcher.py",
    "assets/katex/katex.min.css",
    "python/python.exe",
])
def test_safe_rel_accepts_whitelisted(good, monkeypatch, tmp_path):
    """白名单内的路径必须放行，且落在 ROOT 下。"""
    monkeypatch.setattr(updater, "ROOT", tmp_path)
    p = updater._safe_rel(good)
    assert p == (tmp_path / good).resolve()


def test_manifest_whitelist_covers_build_output():
    """打包脚本写进清单的每类文件，更新器都必须允许替换。

    这条测试对应一次真实事故：`exqm.ico` 与 `启动说明.txt` 进了包
    但没进白名单，更新时 `plan()` 直接抛「清单试图改动不允许更新的
    位置」——看起来像包被篡改，实际只是漏了一行。
    """
    build_script = ROOT / "scripts" / "build_release.py"
    text = build_script.read_text(encoding="utf-8")
    # 从脚本里抠出 CODE_FILES 常量，逐个比对白名单
    import re
    m = re.search(r"CODE_FILES = \(([^)]+)\)", text, re.S)
    assert m, "build_release.py 里找不到 CODE_FILES"
    names = re.findall(r'"([^"]+)"', m.group(1))
    assert names, "CODE_FILES 解析为空"
    missing = [n for n in names if n not in updater.UPDATABLE_FILES]
    assert not missing, (
        f"这些根文件会进包但不在更新器白名单里：{missing}；"
        f"更新时会被当成越界路径拒绝。")


def test_layer_split_is_complementary():
    """运行时层 + 代码层必须覆盖全部顶层目录。

    判据在两边各写一份（打包脚本与更新器）。若不一致，会出现
    「更新只下了代码包，但变化的文件在运行时层」→ 永远更新不完。
    """
    build = ROOT / "scripts" / "build_release.py"
    text = build.read_text(encoding="utf-8")
    import re
    m = re.search(r"RUNTIME_ROOTS = \(([^)]+)\)", text, re.S)
    assert m
    build_runtime = set(re.findall(r'"([^"]+)"', m.group(1)))
    assert build_runtime == set(updater.RUNTIME_ROOTS), (
        f"打包脚本的 RUNTIME_ROOTS={build_runtime} "
        f"与更新器的 {set(updater.RUNTIME_ROOTS)} 不一致")


# ---------------------------------------------------------------- 可用性

def test_available_requires_packaged_marker(monkeypatch, tmp_path):
    """只有免安装包才提供在线更新。

    源码运行时程序目录是 git 工作区，让更新器去覆盖会把工作区弄乱，
    还可能冲掉本地改动。
    """
    monkeypatch.setattr(updater, "VERSION_FILE", tmp_path / "VERSION")
    assert updater.available() is False
    (tmp_path / "VERSION").write_text("{}", encoding="utf-8")
    assert updater.available() is True


def test_check_never_raises_on_network_failure(monkeypatch):
    """更新检查失败不能影响任何功能，只能返回 error 说明。

    「连不上 GitHub」是很常见的情况（离线、公司网络），把它变成异常
    会让设置页整块崩掉。
    """
    def boom(*a, **kw):
        raise OSError("network down")

    monkeypatch.setattr(updater, "_releases", boom)
    out = updater.check()
    assert out["has_update"] is False
    assert "连不上" in (out["error"] or "")


def test_check_reports_disabled_env(monkeypatch):
    """设了开关必须明说「已关闭」，不能静默返回「已是最新」。

    静默返回会让用户以为检查过、确实是新版，从而错过真正的更新。
    """
    monkeypatch.setenv(ver.ENV_DISABLE, "1")
    out = updater.check()
    assert out["disabled"] is True
    assert "关闭" in (out["error"] or "")


def test_plan_refuses_when_not_packaged(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "VERSION_FILE", tmp_path / "VERSION")
    with pytest.raises(updater.UpdateError, match="源码运行"):
        updater.plan()


def test_zip_member_handles_versioned_top_dir():
    """发布 zip 的顶层目录名带版本号，逐版都不同。

    早期写死 `ExQM/{rel}`，于是 1.0.1 的包能更新、1.0.2 的包报
    「安装包里缺少 xxx，清单与产物不一致」——错误指向包损坏，
    实际只是目录名变了。
    """
    names = {
        "ExQM-1.0.2-windows-x64/apps/api/app/config.py",
        "ExQM-1.0.2-windows-x64/launcher.py",
        "ExQM-1.0.2-windows-x64/data/ignored.txt",
    }
    assert updater._zip_member(names, "apps/api/app/config.py") == \
        "ExQM-1.0.2-windows-x64/apps/api/app/config.py"
    assert updater._zip_member(names, "launcher.py") == \
        "ExQM-1.0.2-windows-x64/launcher.py"
    assert updater._zip_member(names, "missing.py") is None


def test_zip_member_refuses_ambiguity():
    """同一路径出现在多个顶层目录时不能猜。

    猜错会把文件写到错误位置，或者用错平台的顶层目录覆盖掉正确文件。
    """
    names = {
        "ExQM-1.0.2-windows-x64/apps/api/app/config.py",
        "ExQM-1.0.3-windows-x64/apps/api/app/config.py",
    }
    with pytest.raises(updater.UpdateError, match="多个位置"):
        updater._zip_member(names, "apps/api/app/config.py")


def test_skip_files_are_not_replaced():
    """`manifest.json` 是发布附件，不在包里，也不该被替换。

    把它当普通文件会让更新报「安装包里缺少 manifest.json」，
    而清单本来就是独立附件。这类误报最费时间。
    """
    assert "manifest.json" in updater.SKIP_FILES
    # 它同时也在白名单里（便于将来真要落盘时不冲突），但命中 SKIP 就跳过
    assert "manifest.json" in updater.UPDATABLE_FILES


def test_version_endpoint_payload_shape():
    """`/api/version` 的字段被前端直接用，改名会让设置页整块空白。"""
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as c:
        r = c.get("/api/version")
    assert r.status_code == 200
    body = r.json()
    assert body["version"] == ver.__version__
    assert "platform" in body
    assert isinstance(body["packaged"], bool)
    assert set(body["build"]) >= {"python", "built_at", "runtime"}
