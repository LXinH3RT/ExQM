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

DANGEROUS = (r"\binit_db\b", r"\bmigrate\b")

SAFE = "TIKU_DB_PATH"

SAFE_OVERRIDE = "dependency_overrides[get_db]"


def _code_only(text: str) -> str:
    """去掉 docstring 与注释，只留可执行代码。

    守卫最初直接在全文里找 `init_db()`，于是把**文档里提到它**的测试文件
    也判成危险。`test_content_hash_single_source.py` 就因一句
    「迁移跑在 `init_db()` 期间」的说明被误报。

    误报的代价不只是吵：它会推着人把说明文字改得含糊，而那正是要保留的。

    注意两处细节：

    - 剥掉字符串后 token 之间是**空格分隔**的：`init_db()` 变成
      `init_db ( )`，所以判据用不带括号的函数名；
    - 必须加**词边界**：`migrate` 会匹配到 `build_migrated_db`，
      于是十几个用测试辅助函数的文件全被误报。

    判据用正则 `\b`，不是子串匹配。
    """
    import io
    import tokenize

    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in (tokenize.COMMENT, tokenize.STRING):
                continue
            out.append(tok.string)
    except (tokenize.TokenError, IndentationError):
        return text
    return " ".join(out)


def _imports_app_globally(text: str) -> int | None:
    """返回 `from app...` / `import app` 首次出现的行号（1-based）。"""
    for line_no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("from app") or stripped.startswith("import app"):
            return line_no
    return None


def test_dangerous_tests_redirect_db_path_first():
    """用全局 engine 的测试必须在 import app 之前设好临时库路径。

    ## 判据只看 `init_db()` / `migrate()` 的**实际调用**

    `TestClient(app)` 本身不算危险：它只是构造客户端，真正碰库的是请求时
    经 `get_db` 拿的 session。用 `dependency_overrides[get_db]` 的测试完全
    不碰全局库。

    真正直接调 `init_db()` / `migrate()` 的才是危险的——它们绑死模块级
    `engine`，也就是 `DB_PATH` 指向的那个库。本轮的事故正是这样发生的。

    **匹配前先剥掉字符串与注释**：只看文档里提到 `init_db()` 不算调用，
    否则说明写「迁移跑在 init_db() 期间」就会被误判。
    """
    offenders = []

    for path in sorted(TESTS.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")

        code = _code_only(text)
        uses_danger = [m for m in DANGEROUS if re.search(m, code)]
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

def test_conftest_sets_safe_default_env_before_app_import():
    """conftest 必须在收集测试前把全局 engine 的落点指到临时目录。

    真实事故链：新测试模块 import app.main 前没设 `TIKU_DB_PATH` →
    `app.config` 读定默认真实库 → 后面的 `test_quarantine` 再设环境变量
    已经晚了（模块缓存），它的 `init_db()` 直接 drop 掉真实库。
    """
    text = (TESTS / "conftest.py").read_text(encoding="utf-8")
    assert 'os.environ.setdefault("TIKU_DB_PATH"' in text
    assert 'os.environ.setdefault("TIKU_DATA_DIR"' in text


def test_global_db_path_never_points_at_real_database():
    from app.config import DB_PATH

    real = (ROOT / "data" / "tiku.db").resolve()
    assert Path(DB_PATH).resolve() != real, (
        f"全局 DB_PATH 指向真实库 {real}；测试会把它当成普通临时库 drop/init")
