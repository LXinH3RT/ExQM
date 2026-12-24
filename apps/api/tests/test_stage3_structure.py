"""第三阶段结构与前端工程化守卫（报告第 18–21 项、前端缺陷表）。

这些是源码级断言：不启动浏览器，但钉住重构后最容易回退的形状——
待审核页仍通过 async component 懒加载、错误/确认走 composable、
旧角色名不再回流、公式纯函数有 vitest 用例。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "apps" / "web"
SRC = WEB / "src"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_review_tabs_split_and_lazy_loaded():
    review = _text(SRC / "views" / "Review.vue")
    assert "defineAsyncComponent" in review
    for comp in ("QuarantineTab", "ContentReviewTab", "MissingAnswerTab",
                 "FormulaMissingTab", "SuspectTab", "DraftTab", "PendingTab"):
        assert comp in review, f"Review.vue 未使用 {comp}"
        path = SRC / "components" / "review" / f"{comp}.vue"
        assert path.is_file(), f"缺少组件 {path.name}"
    for name in ("useReviewCounters.js", "useBatchAnswers.js", "useAsync.js",
                 "useConfirm.js"):
        assert (SRC / "composables" / name).is_file(), f"缺少 composable {name}"
    assert len(review.splitlines()) < 100, "Review.vue 仍是过载的单文件"


def test_confirm_calls_go_through_composable():
    files = [
        SRC / "components" / "QuestionCard.vue",
        SRC / "views" / "Books.vue",
        SRC / "views" / "Papers.vue",
        SRC / "views" / "Questions.vue",
    ]
    for p in files:
        text = _text(p)
        assert "confirmAction" in text, p.name
        assert "confirm(" not in text.replace("confirmAction(", ""), p.name


def test_use_async_adopted_by_all_error_ref_files():
    adopters = set()
    for p in SRC.rglob("*.vue"):
        text = _text(p)
        if "const err = ref('')" in text:
            raise AssertionError(f"{p.name} 仍自己创建 err ref")
        if "useAsync" in text or "useBatchAnswers" in text:
            adopters.add(p.name)
    assert len(adopters) >= 11, adopters


def test_math_pure_functions_have_vitest_cases():
    cfg = _text(WEB / "vitest.config.js")
    assert "src/**/*.test.js" in cfg
    test = _text(SRC / "math.test.js")
    for name in ("renderMathText", "stripMath", "rangeText"):
        assert name in test, f"vitest 未覆盖 {name}"


def test_eslint_flat_config_and_scripts_present():
    import json
    cfg = _text(WEB / "eslint.config.js")
    assert "eslint-plugin-vue" in cfg and "flat/essential" in cfg
    assert "'vue/no-v-html': 'warn'" in cfg
    pkg = json.loads(_text(WEB / "package.json"))
    assert "vitest" in pkg["devDependencies"] and "eslint" in pkg["devDependencies"]
    assert pkg["scripts"]["test"] == "vitest run"
    assert pkg["scripts"]["lint"] == "eslint ."


def test_role_labels_no_longer_include_folded_roles():
    api = _text(SRC / "api.js")
    for old in ("paper_set", "self_made"):
        assert f"{old}:" not in api, f"ROLE_LABEL 仍残留旧角色 {old}"


def test_books_replace_import_uses_api_helper():
    books = _text(SRC / "views" / "Books.vue")
    assert "fetch('/api/ingest/import-file'" not in books
    assert "api.postForm('/api/ingest/import-file'" in books
