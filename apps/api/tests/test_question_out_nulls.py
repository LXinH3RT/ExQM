"""旧库 NULL JSON 列的题目序列化回归测试。

真实运行库里 `answer_images` / `answer_crops` 是后加的可空列，早期 20865 道
旧题这两列全是 SQL NULL（新库声明为 NOT NULL，所以只能直接构造 ORM 形状）。
`GET /api/questions` 在 `QuestionOut.model_validate(q)` 就被 Pydantic 拒绝：
Input should be a valid list，整页 500 Internal Server Error。

这里不经过数据库，直接验证 `QuestionOut` 对 NULL 列表字段的容错；ORM 的
`default=list` 只对新对象生效，不能替代读取时的归一化。
"""
from types import SimpleNamespace

from app.schemas import QuestionOut


def _row(**overrides):
    base = dict(
        id=1, subject="数学", grade=9, semester="上册",
        stem="旧数据里的题目", q_type="解答题", difficulty=3,
        scope_status="ok", status="confirmed",
        answer_images=None, answer_crops=None,
        knowledge_points=None, images=None, options=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_question_out_reads_sql_null_json_lists_as_empty():
    out = QuestionOut.model_validate(_row())
    assert out.answer_images == []
    assert out.answer_crops == []
    assert out.knowledge_points == []
    assert out.images == []
    assert out.options is None


def test_question_out_keeps_real_list_values():
    out = QuestionOut.model_validate(_row(
        answer_images=["images/a.png"], answer_crops=[{"x": 1}],
        knowledge_points=["一元二次方程"], images=[{"path": "b.png"}],
        options=["A", "B"]))
    assert out.answer_images == ["images/a.png"]
    assert out.answer_crops == [{"x": 1}]
    assert out.knowledge_points == ["一元二次方程"]
    assert out.images == [{"path": "b.png"}]
    assert out.options == ["A", "B"]
