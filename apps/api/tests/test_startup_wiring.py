"""`startup()` 必须调用的那几个函数，一个都不能少。

## 事故（1.2.0 发版被它拦住）

在 `startup()` 里插入 `_check_schema()` 时，整段替换把 `_warn_if_exposed()`
与 `_watch_session()` **收进了 `_check_schema` 的函数体**，而且位于它的
`if ...: return` 之后。于是正常启动时这两个调用**永远不执行**：

- **「关掉页面就退出」彻底失效**：服务永不退出，用户只能去任务管理器
  杀进程；
- 监听地址被改宽时的那条告警也没了。

CI 的「解压即用回归测试」真跑了一个包才抓到（心跳不被接受、停心跳后
45 秒仍不退出）。单元测试全绿——因为没有一条测试验证 `startup()` 的调用
清单。

## 为什么这类缺陷单元测试抓不到

它不影响任何函数自身的正确性：`_check_schema` 工作正常、`_watch_session`
工作正常，只是**没人调用**它们。这是「装配错误」，只有把调用关系本身
写进断言才能防住。

## 判据

不看源码文本（那样会被注释、换行、重排骗过），而是**执行 `startup()` 并
记录哪些被调用**。这样任何一次重构只要漏掉一个调用，测试就红。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "apps" / "api" / "tests"))


def _startup_calls(monkeypatch):
    """执行 startup 并返回被调用的函数名列表。"""
    import app.main as main_mod

    called: list[str] = []

    def stub(name):
        def _f(*_a, **_kw):
            called.append(name)
        return _f

    for name in ("ensure_dirs", "init_db", "_check_schema",
                 "_check_registry", "_warn_if_exposed", "_watch_session"):
        monkeypatch.setattr(main_mod, name, stub(name), raising=False)

    main_mod.startup()
    return called


def test_startup_calls_every_required_step(monkeypatch):
    r"""`startup()` 必须调这六个函数。

    事故里丢的是 `_warn_if_exposed` 与 `_watch_session`——后者失效意味着
    **关掉页面服务也不退出**，而这在单元测试里完全看不出来。
    """
    called = _startup_calls(monkeypatch)

    for need in ("ensure_dirs", "init_db", "_check_schema", "_check_registry",
                 "_warn_if_exposed", "_watch_session"):
        assert need in called, f"startup() 没有调用 {need}：{called}"


def test_watch_session_is_called_unconditionally(monkeypatch):
    r"""`_watch_session` 不能藏在某个条件分支后面。

    事故里它位于 `_check_schema` 的 `if version == expected: return` 之后，
    于是**只在版本不一致时才被调用**——正好与需求相反。

    当年的 `EXQM_SESSION_WATCH` 守卫在 `session.py` 内部判断，`startup()`
    这一层必须无条件调用它。
    """
    import app.main as main_mod

    called: list[str] = []
    monkeypatch.setattr(main_mod, "_check_schema", lambda: called.append("schema"))
    monkeypatch.setattr(main_mod, "_warn_if_exposed", lambda: called.append("warn"))
    monkeypatch.setattr(main_mod, "_watch_session",
                        lambda: called.append("watch"))
    monkeypatch.setattr(main_mod, "ensure_dirs", lambda: None)
    monkeypatch.setattr(main_mod, "init_db", lambda: None)
    monkeypatch.setattr(main_mod, "_check_registry", lambda: None)

    main_mod.startup()
    assert "watch" in called, f"_watch_session 没被无条件调用：{called}"


def test_startup_survives_version_mismatch(monkeypatch):
    """版本不一致时只记日志，不能阻止后续步骤运行。

    「起不来」比「带着旧 schema 跑」更糟——用户至少还能进界面看提示。
    """
    import app.main as main_mod

    called: list[str] = []
    monkeypatch.setattr(main_mod, "ensure_dirs", lambda: None)
    monkeypatch.setattr(main_mod, "init_db", lambda: None)
    monkeypatch.setattr(main_mod, "_check_registry", lambda: None)
    monkeypatch.setattr(main_mod, "_warn_if_exposed",
                        lambda: called.append("warn"))
    monkeypatch.setattr(main_mod, "_watch_session",
                        lambda: called.append("watch"))

    import app.db as db_mod
    monkeypatch.setattr(db_mod, "info", lambda: {
        "version": 1, "expected": 999, "tables": []})

    main_mod.startup()
    assert "watch" in called, "版本不一致时后续步骤仍应执行"


def test_check_schema_does_not_call_session_stuff():
    r"""`_check_schema` 自己不该调 `_watch_session` 之类。

    它只负责比对版本并记日志。这个边界让「装配」集中在 `startup()` 一处，
    上面两条测试才能覆盖全部。
    """
    src = (ROOT / "apps" / "api" / "app" / "main.py").read_text(encoding="utf-8")

    start = src.find("def _check_schema")
    assert start != -1
    end = src.find("\ndef ", start + 10)
    body = src[start:end if end != -1 else start + 2000]

    assert "_watch_session" not in body, "_check_schema 管了不该管的事"
    assert "_warn_if_exposed" not in body, "_check_schema 管了不该管的事"
    assert "_check_registry" not in body
