"""「公式待补」标记与筛选的回归测试。

## 这组测试守的是什么

拆解时遇到转坏的公式，会把那一处就地写成 `〔公式待补〕`，其余公式照常
入库。这样做的理由是：一份卷子 164 条公式里坏 2 条，整份回退等于把另外
162 条的好处一起丢掉，而用户真正的诉求只是「别让我拿到错公式」。

但光打标记不够——**用户得能看到并找到它**。所以：

1. 占位符常量必须在「拆解侧」与「后端筛选」两处一致，
   否则筛选会静默失效（找得到标记、却筛不出题）；
2. 后端要能只筛出带占位符的题，且不误捞正常题；
3. 占位符出现在 `stem_html` 里时也要能筛到（拆解端两处都会写）。

## 文件顶部的两行环境变量不能移走

本文件的夹具会调 `init_db()` 并写入样例题。`config.py` 在模块级读
`TIKU_DB_PATH`，所以这两行必须在 `import app.*` **之前**；挪到后面就等于
没设，样例题会写进**真实题库**。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

_TMP = tempfile.mkdtemp(prefix="tiku-formula-")
os.environ["TIKU_DB_PATH"] = str(Path(_TMP) / "test.db")
os.environ["TIKU_DATA_DIR"] = _TMP

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "apps" / "api"))


def test_placeholder_constant_matches_across_sides():
    """拆解侧与后端侧的占位符字符串必须逐字一致。

    两处各写一份是隐患：改一处漏一处，筛选会永远返回空，
    而界面上「公式待补（0）」看着像「本来就没有」，没人会发现。
    """
    from app.services.word_placeholder import (
        FORMULA_PLACEHOLDER as backend_side,
    )
    from word_common import FORMULA_PLACEHOLDER as scripts_side

    assert backend_side == scripts_side


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """带 4 道样例题的 API 客户端。

    **模块级 scope。** `config.DB_PATH` 在 `app.config` 首次 import 时就读定，
    每个测试各建一份库既做不到（环境变量改不动已加载的模块），
    又会因为重复插入同样数据撞 `UNIQUE(subject, grade, content_hash)`。
    一份库、四条数据、只读断言，是这个测试集最简的形态。

    （「环境变量改不动已加载的模块」指的是**本文件已经 import 之后**。
    本文件顶部在 import `app` 之前就把它设到了临时目录，所以不碰真实库。）

    也**不要在这里 `sys.modules.pop("app.*")`**：那会把 test_xss 等模块
    已经 import 的 `app` 对象换掉，后续测试拿到半新半旧的模块，
    实测导致 10 条无关测试连锁失败（单独跑 test_xss 全过，混跑才炸）。
    """
    from fastapi.testclient import TestClient

    from app.db import SessionLocal, init_db
    from app.main import app
    from app.models import Question
    from app.services.identity import compute_content_hash

    init_db()
    session = SessionLocal()
    try:
        cases = [
            ("已知向量〔公式待补〕，则值为", ""),
            ("一张图上的线段比", ""),
            ("代数式的根", "〔公式待补〕在这里"),
            ("完全正常的题", ""),
        ]
        for stem, html in cases:
            payload = {
                "stem": stem, "stem_html": html, "q_type": "单选题",
                "options": [], "knowledge_points": ["数与式"],
            }
            exists = session.query(Question).filter_by(
                content_hash=compute_content_hash("数学", 10, payload)).first()
            if exists is not None:
                continue
            row = Question(
                subject="数学", grade=10, semester="上册",
                stem=stem, stem_html=html, q_type="单选题",
                knowledge_points=["数与式"], status="draft",
                content_format="text",
            )
            row.content_hash = compute_content_hash("数学", 10, payload)
            session.add(row)
        session.commit()
    finally:
        session.close()

    return TestClient(app)


def test_filter_returns_only_questions_with_placeholder(client):
    """筛「公式待补」只返回带占位符的题，不误捞正常题。"""
    data = client.get("/api/questions?formula_missing=true&page_size=50").json()
    assert data["total"] == 2, f"应当只命中 2 条，实际 {data['total']}"


def test_filter_catches_placeholder_in_html(client):
    """占位符只在 `stem_html` 里时也要筛得到。

    拆解端对题干与 HTML 两处都会写占位符，只看 `stem` 会漏。
    """
    data = client.get("/api/questions?formula_missing=true&page_size=50").json()
    stems = [q["stem"] for q in data["items"]]
    assert "代数式的根" in stems, "占位符在 stem_html 里的题没被筛出来"


def test_filter_off_returns_everything(client):
    """不加筛选时不会漏掉带占位符的题——这个参数不能有副作用。

    断言写成「比筛选时多」，而不是「等于某个固定总数」：测试库是模块级
    共享的，别的模块可能也往里写，写死总数会让这条测试随运行顺序失败。
    """
    with_filter = client.get(
        "/api/questions?formula_missing=true&page_size=200").json()["total"]
    without = client.get("/api/questions?page_size=200").json()["total"]
    assert without > with_filter, (
        f"不筛选时应当看到更多题（{without} vs {with_filter}）"
    )


def test_placeholder_bearing_question_still_enters_library():
    """带占位符的题不会被拦在库外，而是正常入库等人工补。

    这是刻意的：占位符只标记「这一处公式待补」，题目其余部分是有用的。
    整题隔离会让用户失去上下文（不知道原句长什么样），
    补起来反而更难。
    """
    from app.services.identity import check_question_ready

    q = {
        "stem": "已知向量〔公式待补〕，则〔公式待补〕的值为（ ）",
        "q_type": "单选题",
        "options": ["A", "B", "C", "D"],
        "knowledge_points": ["平面向量"],
    }
    assert check_question_ready(q) == []
