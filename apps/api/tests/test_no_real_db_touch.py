"""测试绝不能碰到真实题库。

## 为什么这条守卫必须存在

本轮开发中真实库被测试**整体覆盖**过一次：`test_migration_backup.py` 里
两个用例经全局 engine 调 `init_db()`，而该文件没把 `TIKU_DB_PATH` 指到
临时目录。于是它们跑在真实库上，与示例种子数据一起把用户的 103 道题
换成了 37 道示例题。

这类事故的特征是**没有任何报错**：测试全绿，服务照常启动，只有用户某天
打开界面发现题库空了。靠人记得「新测试要设路径」是不可靠的。

## 判据

一个 test 模块如果：

- 调用了 `init_db()` / `migrate()` / `TestClient(app)`（这三者会经全局
  engine 建表或迁移），**且**
- 没有在 import app 之前设置 `TIKU_DB_PATH`，

就是危险模块。`config.py` 在模块级读环境变量，晚设等于没设，所以必须
出现在文件前半部分。

纯函数测试、DB 用 `create_engine("sqlite:///{tmp_path}")` 自建引擎的测试
不受此限——它们根本不碰全局 engine。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TESTS = ROOT / "apps" / "api" / "tests"

DANGEROUS = ("init_db()", "migrate()")

SAFE = "TIKU_DB_PATH"

SAFE_OVERRIDE = "dependency_overrides[get_db]"


def _imports_app_globally(text: str) -> int | None:
    """返回 `from app...` / `import app` 首次出现的行号（1-based）。"""
    for line_no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("from app") or stripped.startswith("import app"):
            return line_no
    return None


def test_dangerous_tests_redirect_db_path_first():
    """用全局 engine 的测试必须在 import app 之前设好临时库路径。

    ## 判据只看 `init_db()` / `migrate()`

    `TestClient(app)` 本身**不算危险**：它只是构造一个客户端，真正碰库的是
    请求时经 `get_db` 拿到的 session。测试若用 `dependency_overrides[get_db]`
    换成自己的 engine，就完全不碰全局库。

    真正直接调 `init_db()` / `migrate()` 的才是危险的——它们绑死模块级
    `engine`，也就是 `DB_PATH` 指向的那个库。本轮的事故正是这样发生的。
    """
    offenders = []

    for path in sorted(TESTS.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")

        uses_danger = [m for m in DANGEROUS if m in text]
        if not uses_danger:
            continue

        app_line = _imports_app_globally(text)
        if app_line is None:
            continue

        prefix = "\n".join(text.splitlines()[:app_line - 1])
        if SAFE not in prefix:
            offenders.append(
                f"{path.name}（调了 {'/'.join(uses_danger)}，"
                f"但 import app 之前没设 {SAFE}）")

    assert not offenders, (
        "这些测试会经全局 engine 建表/迁移，却没有把库指到临时目录——"
        "它们会跑在**真实库**上，可能整体覆盖用户的题库：\n  "
        + "\n  ".join(offenders))


def test_seed_test_always_redirects():
    """`test_seed_import_and_paper.py` 会写示例数据，必须重定向。"""
    path = TESTS / "test_seed_import_and_paper.py"
    text = path.read_text(encoding="utf-8")
    assert SAFE in text, "这个文件会造示例教材/示例卷，不重定向就会写进真实库"


def test_conftest_documents_the_hazard():
    """conftest 必须留下这条原因的说明，否则后人会「顺手简化」掉。"""
    text = (TESTS / "conftest.py").read_text(encoding="utf-8")
    assert "TIKU_DB_PATH" in text
    assert "真实库" in text or "real" in text.lower()
