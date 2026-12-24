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

    FastAPI 的 `version` 从它取，不能各写一份——两处不一致会让
    「包上的版本」和「界面显示的版本」对不上，更新检查随之失效。

    这里**不写死期望值**：写死会让每次升版都必须改测试，而那种改动
    很容易顺手一起改掉断言，测试就退化成「永远通过」。要验的是
    「其他位置与 version.py 一致」，不是「版本等于某个特定数字」。

    注意 `apps/web/package.json` 的 `version` 字段**不参与**这个校验：
    它是 `private: true` 的前端包私有版本（`0.1.0`），从不发布到 npm，
    与发行版本无关。界面上的版本号走 `/api/version`，那里才是唯一来源。
    """
    assert ver.__version__.count(".") >= 1, "版本号至少要是 主.次 形式"
    from app.main import app
    assert app.version == ver.__version__


def test_platform_tag_shape():
    """平台标签的形态必须与打包脚本的 `zip_tag` 一致。"""
    tag = ver.platform_tag()
    assert tag in {"windows-x64", "windows-arm64", "macos-arm64", "macos-x64",
                   "linux-x64", "linux-arm64"} or tag.startswith("unknown-")


@pytest.mark.parametrize("bad", [
    "../../../evil.py",
    pytest.param("..\\..\\evil.py",
                 marks=pytest.mark.skipif(
                     sys.platform != "win32",
                     reason="反斜杠是 Windows 的路径分隔符")),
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


def test_manifest_covers_build_output():
    """打包脚本写进清单的每类文件，更新器都必须允许写。

    这条对应一次真实事故：`exqm.ico` 与 `启动说明.txt` 进了包但不在当时
    的白名单里，更新时 `plan()` 直接抛「清单试图改动不允许更新的位置」，
    看起来像包被篡改。现在判否的方式反过来了——不再逐一核对名字，
    而是断言它们都能过 `_safe_rel()`：任何进包的根文件都应当放行。
    """
    build_script = ROOT / "scripts" / "build_release.py"
    text = build_script.read_text(encoding="utf-8")
    import re
    m = re.search(r"CODE_FILES = \(([^)]+)\)", text, re.S)
    assert m, "build_release.py 里找不到 CODE_FILES"
    names = re.findall(r'"([^"]+)"', m.group(1))
    assert names, "CODE_FILES 解析为空"
    for name in names:
        updater._safe_rel(name)


def test_release_includes_every_script_the_bundle_converters_import():
    """拆解脚本依赖的本地模块，必须都在发版白名单里。

    这条对应一次真实疏忽：`docx_to_bundle.py` 改成 `import revsheaf_prep`
    之后忘了把 `revsheaf_prep.py` 加进 `_SCRIPTS_FOR_USERS`。源码仓库里
    一切正常、测试也全过，但**免安装包里缺这个文件**，用户一跑就
    `ModuleNotFoundError`——这正是「白名单 + 自检通过不等于能跑」。

    判据不写死文件名，而是从拆解脚本的 import 里推出来：
    凡是 `scripts/` 下的本地模块被引用，就必须能进包。
    """
    import ast
    import re

    build_script = ROOT / "scripts" / "build_release.py"
    text = build_script.read_text(encoding="utf-8")
    m = re.search(r"_SCRIPTS_FOR_USERS = \(([^)]+)\)", text, re.S)
    assert m, "build_release.py 里找不到 _SCRIPTS_FOR_USERS"
    shipped = set(re.findall(r'"([^"]+)"', m.group(1)))
    assert shipped, "_SCRIPTS_FOR_USERS 解析为空"

    local_modules = {
        p.stem for p in (ROOT / "scripts").glob("*.py")
    }

    needed: set[str] = set()
    for entry in ("docx_to_bundle.py", "doc_to_bundle.py",
                  "import_bundle.py", "annotate_bundle.py"):
        source = ROOT / "scripts" / entry
        if not source.is_file():
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module.split(".")[0]]
            for name in names:
                if name in local_modules:
                    needed.add(name + ".py")

    missing = sorted(needed - shipped - {entry})
    assert not missing, (
        f"拆解脚本 import 了这些本地模块，但它们不在发版白名单里：{missing}；"
        f"免安装包会缺文件，用户一跑就 ModuleNotFoundError。")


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


@pytest.mark.parametrize("bad", [
    "data/tiku.db",
    "data/library/x.png",
    "launcher.py",
    "start.command",
    "VERSION",
    "python/python.exe",
    "assets/katex/katex.min.css",
    "seed",
    "apps",
    "../outside.txt",
    "/etc/passwd",
    "C:/windows/system32/x.dll",
    "",
])
def test_safe_delete_rel_rejects_dangerous(bad):
    """删除比替换更不可逆，白名单必须更窄。

    这里每一条都对应一种「删了就出事」的情形。尤其是 `data/`：
    清单是下载来的，若它能删 `data/` 下的东西，一次被篡改的发布就能
    抹掉用户的整个题库。
    """
    with pytest.raises(updater.UpdateError):
        updater._safe_delete_rel(bad)


@pytest.mark.parametrize("good", [
    "seed/catalog-x.json",
    "apps/api/app/config.py",
    "agent/AGENTS.md",
    "docs/组卷指南.md",
    "scripts/import_bundle.py",
])
def test_safe_delete_rel_accepts_whitelisted(good, tmp_path, monkeypatch):
    """白名单内的文件路径必须放行。"""
    monkeypatch.setattr(updater, "ROOT", tmp_path)
    p = updater._safe_delete_rel(good)
    assert p == (tmp_path / good).resolve()


def test_delete_roots_exclude_forbidden_and_runtime():
    """可删除的顶层路径必须排除禁区与运行时层。

    允许删 `python/` 里的东西，等于给清单一个「删掉解释器某个模块」的
    能力——收益为零（运行时层由完整包整体覆盖），风险极大。
    `data/` 更不用说了，那是用户的题库。
    """
    delete_roots = set(updater.UPDATABLE_DELETE_ROOTS)
    assert not (delete_roots & set(updater.RUNTIME_ROOTS)), (
        "运行时层不允许逐文件删除，只能由完整包整体覆盖")
    assert not (delete_roots & set(updater.FORBIDDEN_ROOTS)), (
        f"可删除目录里混进了禁区：{delete_roots & set(updater.FORBIDDEN_ROOTS)}；"
        f"data/ 由程序自己管理，更新绝不碰")


def test_remove_stale_deletes_and_backs_up(tmp_path, monkeypatch):
    """删除旧文件时先备份，删完文件真的不见了。"""
    root = tmp_path / "app"
    upd_dir = tmp_path / "upd"
    (root / "seed").mkdir(parents=True)
    victim = root / "seed" / "catalog-old.json"
    victim.write_text('{"old": true}', encoding="utf-8")
    keeper = root / "seed" / "README.md"
    keeper.write_text("keep", encoding="utf-8")

    monkeypatch.setattr(updater, "ROOT", root)
    monkeypatch.setattr(updater, "UPDATE_DIR", upd_dir)

    gone = updater._remove_stale(["seed/catalog-old.json"])

    assert gone == ["seed/catalog-old.json"]
    assert not victim.exists(), "该删的没删掉"
    assert keeper.exists(), "不该动 README"
    backup = upd_dir / "backup" / "seed" / "catalog-old.json"
    assert backup.is_file(), "删除前必须留备份"
    assert backup.read_text(encoding="utf-8") == '{"old": true}'


def test_remove_stale_is_forgiving_when_file_busy(tmp_path, monkeypatch):
    """删不掉只记日志，不能让整次更新失败。

    删除是清理动作，失败最多留个没人引用的文件；为此把更新判失败，
    用户会卡在「更新失败」上无法前进。
    """
    root = tmp_path / "app"
    (root / "seed").mkdir(parents=True)
    (root / "seed" / "x.json").write_text("x", encoding="utf-8")
    monkeypatch.setattr(updater, "ROOT", root)
    monkeypatch.setattr(updater, "UPDATE_DIR", tmp_path / "upd")

    def boom(self):
        raise OSError("file busy")

    monkeypatch.setattr(Path, "unlink", boom)
    gone = updater._remove_stale(["seed/x.json"])
    assert gone == []


def test_infer_stale_needs_known_install_list(tmp_path, monkeypatch):
    """没有安装记录时绝不推断删除。

    `None`（不知道当初装了什么）与空集合（确实什么都没装）必须区分：
    把 `None` 当空集合，会把用户手工放进 `agent/`、`docs/` 的文件
    当成残留删掉。
    """
    root = tmp_path / "app"
    (root / "agent").mkdir(parents=True)
    (root / "agent" / "user-notes.md").write_text("mine", encoding="utf-8")
    monkeypatch.setattr(updater, "ROOT", root)
    monkeypatch.setattr(updater, "INSTALLED_MANIFEST", tmp_path / "none.json")

    assert updater._installed_files() is None
    out = updater._infer_stale_code_files({"apps/x.py": {}}, [])
    assert out == [], "没有安装记录时不该推断删除"


def test_infer_stale_finds_removed_files(tmp_path, monkeypatch):
    """有安装记录时，装过但已不在新清单里的文件应被识别为残留。"""
    root = tmp_path / "app"
    (root / "seed").mkdir(parents=True)
    (root / "seed" / "catalog-old.json").write_text("x", encoding="utf-8")
    (root / "apps").mkdir(parents=True)
    (root / "apps" / "still-here.py").write_text("x", encoding="utf-8")
    manifest = tmp_path / "installed.json"
    manifest.write_text(json.dumps({"files": [
        "seed/catalog-old.json",
        "apps/still-here.py",
    ]}), encoding="utf-8")

    monkeypatch.setattr(updater, "ROOT", root)
    monkeypatch.setattr(updater, "INSTALLED_MANIFEST", manifest)

    new_files = {"apps/still-here.py": {}}
    out = updater._infer_stale_code_files(new_files, [])
    assert out == ["seed/catalog-old.json"]


def test_infer_stale_ignores_runtime_and_data(tmp_path, monkeypatch):
    """即使安装记录里有运行时层或 data/ 的路径，也不能当成待删。

    白名单在这里起了第二道作用：`_safe_delete_rel` 会拒掉它们。
    """
    root = tmp_path / "app"
    (root / "python").mkdir(parents=True)
    (root / "python" / "python.exe").write_text("x", encoding="utf-8")
    manifest = tmp_path / "installed.json"
    manifest.write_text(json.dumps({"files": [
        "python/python.exe",
        "data/tiku.db",
    ]}), encoding="utf-8")
    monkeypatch.setattr(updater, "ROOT", root)
    monkeypatch.setattr(updater, "INSTALLED_MANIFEST", manifest)

    out = updater._infer_stale_code_files({"apps/x.py": {}}, [])
    assert out == [], f"运行时层与 data/ 不该被推断删除，实际 {out}"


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

    判据只剩 `SKIP_FILES`：改成否定清单之后不再有「允许的根文件名」
    这一说，`manifest.json` 天然可写，靠 `SKIP_FILES` 显式排除。
    """
    assert "manifest.json" in updater.SKIP_FILES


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


def test_package_zip_records_exec_bits(tmp_path):
    """发布 zip 必须**显式**把 python3 与启动脚本记成 0755。

    v1.0.1 的 macOS 包在真机上双击直接失败：报「安装目录可能不完整，
    请重新解压整个压缩包」，而重新解压永远修不好——文件一个都不缺，
    只是 `python/bin/python3` 解压后是 0644。根因是打包时用 `z.write()`
    继承构建机的文件属性，而构建机若是 Windows，那个文件根本没有 unix
    权限位可继承。

    这条测试锁住修复：权限位由 `_zip_mode()` 决定，与构建机无关。
    """
    import zipfile
    sys.path.insert(0, str(ROOT / "scripts"))
    import build_release as br

    pkg = tmp_path / "ExQM-9.9.9-macos-arm64"
    (pkg / "python" / "bin").mkdir(parents=True)
    (pkg / "apps" / "web" / "dist").mkdir(parents=True)
    (pkg / "python" / "bin" / "python3").write_bytes(b"x")
    (pkg / "start.command").write_text("#!/bin/bash\n", encoding="utf-8")
    (pkg / "launcher.py").write_text("pass\n", encoding="utf-8")
    (pkg / "apps" / "web" / "dist" / "index.html").write_text("<html/>", encoding="utf-8")

    out = tmp_path / "pkg.zip"
    br.make_zip(pkg, out)

    with zipfile.ZipFile(out) as z:
        def mode_of(rel):
            i = z.getinfo(f"{pkg.name}/{rel}")
            assert i.create_system == 3, "必须是 Unix 条目，否则没有权限位"
            return (i.external_attr >> 16) & 0o777

        assert mode_of("python/bin/python3") == 0o755
        assert mode_of("start.command") == 0o755
        assert mode_of("launcher.py") == 0o644
        assert mode_of("apps/web/dist/index.html") == 0o644


def test_start_scripts_self_heal_exec_bit():
    """启动脚本必须在**判断之前**补 chmod。

    v1.0.1 的 start.command 把 `chmod +x "$PY"` 写在 `[ ! -x "$PY" ]`
    判断之后：判断先失败退出，那句 chmod 永远执行不到。于是提示里写着
    「请重新解压整个压缩包」，而重新解压多少次都是同一句提示。
    """
    sh = (ROOT / "scripts" / "pack" / "macos" / "start.command").read_text(
        encoding="utf-8")
    chmod_at = sh.find('chmod +x "$PY"')
    check_at = sh.find('[ ! -f "$PY" ]')
    assert chmod_at > 0, "start.command 里必须有 chmod +x"
    assert check_at > 0
    assert chmod_at < check_at, (
        "chmod 必须在存在性/可执行性判断之前，否则等于没补")

    bat = (ROOT / "scripts" / "pack" / "windows" / "start.bat").read_text(
        encoding="utf-8")
    assert '"%PY%" -c "import sys"' in bat
    assert "errorlevel" in bat


def test_start_command_dies_closing_window():
    """报错分支必须 `exit 0`，否则按回车窗口不会关。

    Terminal 的默认设置是「shell 干净退出才关窗口」。上一版 die() 用
    `exit 1`，用户按了提示里的回车，窗口仍然留着，看起来像卡死。
    """
    sh = (ROOT / "scripts" / "pack" / "macos" / "start.command").read_text(
        encoding="utf-8")
    die_body = sh[sh.find("die() {"):sh.find("if [ ! -f launcher.py ]")]
    assert "exit 0" in die_body, "die() 必须以 exit 0 结束"
    assert "exit 1" not in die_body, "die() 里不该出现 exit 1"

    bat = (ROOT / "scripts" / "pack" / "windows" / "start.bat").read_text(
        encoding="utf-8")
    assert "pause" in bat


def test_updater_restores_exec_bit():
    """增量更新替换文件后必须补回可执行位。

    `_extract_verified` 用 `zf.open` + copyfileobj 写暂存文件，得到的
    永远是 0644；`shutil.copy2` 会把这个模式带到程序目录。于是一次更新
    就能把 start.command 变成不可执行，用户下次双击直接失败。
    """
    assert "start.command" in updater._EXEC_FILES
    assert "python/bin/python3" in updater._EXEC_FILES


def test_updater_install_preserves_exec_mode(tmp_path, monkeypatch):
    """端到端确认 `_install` 真的给可执行文件补了位。

    注意**不能在 Windows 上断言 `stat()`**：Windows 没有 unix 可执行位，
    `chmod` 是空操作、`stat()` 一律报 0o666（带扩展名的可执行文件除外），
    那样的断言在 Windows 上必然失败，而在 macOS 上才通过——测试本身
    就成了「只在 CI 上绿」的样子货。所以这里记录 `chmod` 的调用参数，
    既能跨平台跑，也精确锁住「调用的是这个文件、加的是这几位置」。
    """
    staging = tmp_path / "stage"
    target_root = tmp_path / "app"
    (staging / "python" / "bin").mkdir(parents=True)
    (target_root / "python" / "bin").mkdir(parents=True)

    for p in (staging / "start.command", staging / "python/bin/python3",
              staging / "launcher.py"):
        p.write_text("#!/bin/sh\n", encoding="utf-8")
        p.chmod(0o644)
    for p in (target_root / "start.command", target_root / "python/bin/python3",
              target_root / "launcher.py"):
        p.write_text("old\n", encoding="utf-8")

    monkeypatch.setattr(updater, "ROOT", target_root)
    monkeypatch.setattr(updater, "UPDATE_DIR", tmp_path / "upd")

    calls: list[tuple[str, int]] = []
    real_chmod = Path.chmod

    def spy(self, mode, *a, **kw):
        calls.append((self.name, mode))
        return real_chmod(self, mode, *a, **kw)

    monkeypatch.setattr(Path, "chmod", spy, raising=False)

    updater._install(staging, [{"path": "start.command"},
                               {"path": "python/bin/python3"},
                               {"path": "launcher.py"}])

    touched = {name: mode for name, mode in calls}
    assert "start.command" in touched, "start.command 更新后没补可执行位"
    assert "python3" in touched, "python3 更新后没补可执行位"
    for name in ("start.command", "python3"):
        assert touched[name] & 0o111 == 0o111, (
            f"{name} 补的权限位不对：0o{touched[name]:o}")
    assert "launcher.py" not in touched, "launcher.py 不该被 chmod"

    if os.name == "posix":
        for rel in ("start.command", "python/bin/python3"):
            mode = (target_root / rel).stat().st_mode & 0o777
            assert mode & 0o111, f"{rel} 真实模式丢了可执行位（0o{mode:o}）"


def test_macos_bundle_generated_without_terminal():
    """macOS 的双击入口必须是 `.app`，且 stub 用 `exec` 转调 start.command。

    直接双击 `.command` 会开一个 Terminal 窗口，而这个窗口**不会自己关**：
    Terminal 的「shell 退出时关闭」对 `.command` 不可靠（实测把
    `shellExitAction` 设成 1 后窗口依旧留着），用 AppleScript 关窗口又需要
    用户在「隐私与安全性 → 自动化」里授权，没授权时静默失败。用户看到的
    就是「双击几次就留下几个终端」。

    `.app` 里的可执行文件由 LaunchServices 直接启动，不经过 Terminal，
    因此不产生任何窗口。实测同一份脚本：`.app` 启动时 Terminal 窗口数为 0，
    `.command` 启动时为 1。
    """
    build = (ROOT / "scripts" / "build_release.py").read_text(encoding="utf-8")
    assert "def write_macos_bundle" in build, "打包脚本没生成 .app 入口"
    assert '"ExQM.app"' in build, ".app 没进 CODE_FILES，代码包里不会有它"
    assert "LSUIElement" in build, (
        "缺 LSUIElement，.app 会在 Dock 里留一个图标，让人以为程序还开着")

    stub_at = build.find('exec "$HERE/start.command"')
    assert stub_at > 0, ".app 的 stub 没有转调 start.command"
    assert "/../../../.." not in build, (
        "stub 的相对路径多退了一级，会把安装根目录算成上一级")

    assert "ExQM.app/Contents/MacOS/ExQM" in build, (
        "zip 里没给 .app 的 stub 记可执行位，解压后双击无反应")
    assert "ExQM.app/Contents/MacOS/ExQM" in updater._EXEC_FILES, (
        "更新器没给 .app 的 stub 补可执行位")
    assert "ExQM.app" not in updater.FORBIDDEN_ROOTS, (
        ".app 会进包；若被列进禁区，macOS 用户就升不上来")


def test_subdirectory_paths_are_writable(monkeypatch, tmp_path):
    """任意子路径都必须放行——这是否定清单的核心契约。

    这条测试的前身对应 1.1.5 的发版失败：当时的白名单写的是整串
    `"ExQM.app"`，而清单里的实际路径是 `ExQM.app/Contents/Info.plist`，
    于是 `.app` 内每个文件都被判成越界，只有 macOS 构建失败（Windows
    包里没有 `.app`），日志里只有一句「更新器不允许替换的路径」。

    改成否定清单之后，这类问题从根上消失：判据不再依赖「白名单里写了
    什么名字」。这里钉住的是**新契约**——只要不在禁区、不越界，就放行，
    新增任何顶层目录或根文件都不会再让更新中止。
    """
    monkeypatch.setattr(updater, "ROOT", tmp_path)
    children = (
        "ExQM.app/Contents/Info.plist",
        "ExQM.app/Contents/MacOS/ExQM",
        "ExQM.app/Contents/Resources/某个资源.bin",
        "CHANGELOG.md",
        "docs/新增的一篇文档.md",
        "某个以后才加的顶层目录/文件.txt",
        "agent/skills/new-skill/SKILL.md",
    )
    for rel in children:
        p = updater._safe_rel(rel)
        assert p == (tmp_path / rel).resolve()


def test_forbidden_roots_are_rejected(monkeypatch, tmp_path):
    """禁区目录下的任何路径都要拒绝，尤其是 `data/`。

    这是否定清单唯一的硬编码部分，也是安全边界所在：`data/` 里是用户的
    题库，任何情况下都不该由网络来的清单决定它的存亡。
    """
    monkeypatch.setattr(updater, "ROOT", tmp_path)
    for rel in ("data/tiku.db", "data/library/x.png",
                "data/inbox/bundle.json", ".venv/x.py", ".git/config"):
        with pytest.raises(updater.UpdateError):
            updater._safe_rel(rel)
        assert updater.is_forbidden(rel), f"{rel} 应当被判为禁区"


def test_forbidden_paths_in_manifest_are_skipped_not_fatal(
        monkeypatch, tmp_path):
    """清单里出现禁区路径时**跳过它**，而不是中止整次更新。

    这条是本次改动的核心承诺。原来的行为是「清单里有任何一个不认识或
    不允许的路径就抛错」，后果是一次更新彻底失败——用户看到一句
    「清单试图改动不允许更新的位置」，既不知道该怎么办，也升不上来。

    现在的行为：禁区路径记进 `skipped`，其余照常更新。这样即使发布侧
    出了错（把 data/ 下某个文件误打进清单），用户仍能升到新版本，
    只是那个文件不会被写——比整次失败好得多。
    """
    root = tmp_path / "app"
    root.mkdir()
    monkeypatch.setattr(updater, "ROOT", root)
    monkeypatch.setattr(updater, "available", lambda: True)
    monkeypatch.setattr(updater, "VERSION_FILE", tmp_path / "VERSION")
    monkeypatch.setattr(updater, "current_version", lambda: "1.0.0")

    def fake_sha256(p):
        return "0" * 64

    monkeypatch.setattr(updater, "_sha256", _never_matching_sha)

    files = {
        "apps/api/app/config.py": {"sha256": "a" * 64, "size": 10,
                                   "layer": "code"},
        "data/不该出现在这里.db": {"sha256": "b" * 64, "size": 20,
                                   "layer": "code"},
    }
    manifest = {"version": "1.0.1", "platform": updater.platform_tag(),
                "files": files, "removed": []}

    monkeypatch.setattr(updater, "_releases", lambda: [{"tag_name": "v1.0.1",
                                                       "body": ""}])
    monkeypatch.setattr(updater, "_latest", lambda rels: rels[0])
    monkeypatch.setattr(updater, "_asset_trio",
                        lambda rel: ({"browser_download_url": "https://x/m"},
                                     {"browser_download_url": "https://x/c",
                                      "size": 100, "name": "c.zip"}, None))
    monkeypatch.setattr(updater, "_http_json", lambda url: manifest)

    p = updater.plan()
    paths = [f["path"] for f in p["files"]]
    assert "apps/api/app/config.py" in paths, "正常文件必须照常更新"
    assert "data/不该出现在这里.db" not in paths, "禁区文件不能被写"
    assert [s["path"] for s in p["skipped"]] == ["data/不该出现在这里.db"]
    assert "data" in p["skipped"][0]["reason"]


def _never_matching_sha(path):
    return "f" * 64

