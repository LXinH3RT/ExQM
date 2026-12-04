"""更新时清理旧前端产物。

这是 1.1.1 真机反馈里最隐蔽的一环：更新成功后，旧 JS 仍然留在
`apps/web/dist/assets/` 里。浏览器缓存着旧的 `index.html`，它指名要那个
旧 JS——文件在、返回 200，于是 1.1.0 的界面**完整地**跑了起来。
用户看到的是「更新了但功能没修好」，而磁盘上的代码确实已经是新的。

根因是 `installed-files.json` 只由更新器在更新成功后写，新解压的包里
没有它，于是「上次装过什么」的推断全部退化成空列表。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))


@pytest.fixture()
def fake_pkg(tmp_path, monkeypatch):
    """把 update 的 ROOT 指向一个临时包目录。"""
    from app.services import updater

    pkg = tmp_path / "pkg"
    dist = pkg / "apps" / "web" / "dist" / "assets"
    dist.mkdir(parents=True)
    # 上一版留下的产物
    (dist / "index-OLD.js").write_text("old", encoding="utf-8")
    (dist / "index-OLD.css").write_text("old", encoding="utf-8")
    # 磁盘上已有的 favicon 之类（不在清单里，也属残留）
    (pkg / "apps" / "web" / "dist" / "stray.txt").write_text("x", encoding="utf-8")

    monkeypatch.setattr(updater, "ROOT", pkg)
    return pkg


def test_old_dist_files_are_removed_without_installed_manifest(fake_pkg):
    """没有 installed-files.json 也要能清掉旧产物。

    这是关键回归点：一旦这里退回「空列表」，旧 JS 就会留在用户机器上，
    而症状（界面是旧的）看起来完全不像更新器的问题。
    """
    from app.services import updater

    assert updater._installed_files() is None, "夹具里不该有清单"

    new_files = {
        "apps/web/dist/index.html": {},
        "apps/web/dist/assets/index-NEW.js": {},
        "apps/api/app/main.py": {},
    }
    stale = updater._infer_stale_dist_files(new_files, [])

    assert "apps/web/dist/assets/index-OLD.js" in stale
    assert "apps/web/dist/assets/index-OLD.css" in stale
    assert "apps/web/dist/stray.txt" in stale
    # 新清单里有的不能删
    assert "apps/web/dist/assets/index-NEW.js" not in stale
    assert "apps/web/dist/index.html" not in stale


def test_dist_cleanup_is_scoped_to_dist(fake_pkg):
    """只能清 `apps/web/dist/`，绝不能碰到别的地方。

    `apps/web/src/` 是源码，`agent/`、`docs/` 里用户可能放自己的文件。
    这些目录不能用「清单里没有」来推断删除。
    """
    from app.services import updater

    (fake_pkg / "apps" / "web" / "src").mkdir(parents=True)
    (fake_pkg / "apps" / "web" / "src" / "mine.vue").write_text("x", encoding="utf-8")
    (fake_pkg / "agent").mkdir()
    (fake_pkg / "agent" / "我的笔记.md").write_text("x", encoding="utf-8")

    stale = updater._infer_stale_dist_files(
        {"apps/web/dist/index.html": {}}, [])

    assert all(p.startswith("apps/web/dist/") for p in stale), stale
    assert "apps/web/src/mine.vue" not in stale
    assert "agent/我的笔记.md" not in stale


def test_no_cleanup_when_update_carries_no_frontend(fake_pkg):
    """清单里一个 dist 条目都没有时，什么都不做。

    这种情况说明这次更新不带前端（发布出错、或只发了部分代码）。此时按
    「清单里没有它」去删会把整套前端删光——界面直接打不开，比留下几个
    旧文件严重得多。
    """
    from app.services import updater

    stale = updater._infer_stale_dist_files(
        {"apps/api/app/main.py": {}}, [])
    assert stale == [], f"没有前端条目却要删前端文件：{stale}"


def test_already_removed_paths_are_not_listed_twice(fake_pkg):
    """已经在 `removed` 里的路径不要重复列出。

    重复项本身无害，但会让「清理了 N 个文件」这个数字虚高，日志也会
    出现两次同样的删除记录，排障时容易误判。
    """
    from app.services import updater

    already = ["apps/web/dist/assets/index-OLD.js"]
    stale = updater._infer_stale_dist_files(
        {"apps/web/dist/index.html": {}}, already)
    assert "apps/web/dist/assets/index-OLD.js" not in stale


def test_plan_includes_dist_cleanup():
    """`plan()` 必须真的把这条推断接进去。

    单独测推断函数是不够的：这个 bug 的本质就是「函数存在，但没被调用」
    ——更新器一直有 `_infer_stale_code_files`，只是它在没有清单时返回空。
    """
    src = (ROOT / "apps" / "api" / "app" / "services" / "updater.py").read_text(
        encoding="utf-8")
    body = src.split("def plan()")[1].split("def progress()")[0]
    assert "_infer_stale_dist_files" in body, "plan() 里没有调用前端残留推断"


def test_cleanup_only_runs_for_code_updates():
    """运行时层变化（下完整包）时整体覆盖，不需要也不应该逐文件清理。"""
    src = (ROOT / "apps" / "api" / "app" / "services" / "updater.py").read_text(
        encoding="utf-8")
    body = src.split("def plan()")[1].split("def progress()")[0]
    # 推断必须挂在 `if not need_full:` 分支下
    tail = body.split("if not need_full:")[1]
    assert "_infer_stale_dist_files" in tail[:600], (
        "前端残留推断不在 need_full 为假的分支里")
