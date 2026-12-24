from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class BookOut(ORMModel):
    id: int
    role: str
    subject: str
    grade: int
    semester: str
    publisher: str
    edition_year: int
    title: str
    source_file: str = ""
    doc_date: Optional[str] = None
    exam_year: Optional[str] = None
    description: Optional[str] = None
    question_count: int = 0


class LessonOut(ORMModel):
    seq: int
    name: str
    pages: Optional[str] = None


class UnitOut(ORMModel):
    id: int
    seq: int
    name: str
    description: Optional[str] = None
    knowledge_points: list[str] = []
    lessons: list[LessonOut] = []
    question_count: int = 0


class BookDetailOut(BookOut):
    units: list[UnitOut] = []


class BatchOut(ORMModel):
    id: int
    book_id: int
    doc_kind: str
    source_file: str = ""
    doc_date: Optional[str] = None
    imported_at: datetime
    question_count: int = 0
    status: str = "active"
    notes: Optional[str] = None
    book_title: str = ""


class QuestionOut(ORMModel):
    id: int
    subject: str
    grade: int
    semester: str
    unit_id: Optional[int] = None
    stem: str
    stem_html: Optional[str] = None
    options: Optional[list[str]] = None
    answer: str = ""
    answer_status: str = "missing"
    answer_image: Optional[str] = None
    answer_images: list[str] = []
    answer_crops: list[dict] = []
    analysis: Optional[str] = None
    q_type: str
    difficulty: int
    difficulty_auto: Optional[float] = None
    knowledge_points: list[str] = []
    images: list[dict] = []
    content_format: str = "text"
    scope_status: str
    scope_admitted: bool = False
    scope_unmatched: Optional[list[str]] = None
    scope_alias_suggestions: Optional[list[dict]] = None
    scope_reason: Optional[str] = None
    status: str
    question_no: Optional[str] = None
    source_page: Optional[str] = None
    batch_id: Optional[int] = None
    book_id: Optional[int] = None
    book_title: str = ""
    doc_date: Optional[str] = None
    source_titles: list[str] = []
    unit_name: Optional[str] = None
    unit_seq: Optional[int] = None
    rescope: Optional[dict] = None

    @field_validator("knowledge_points", "images", "answer_images",
                     "answer_crops", mode="before")
    @classmethod
    def _none_json_list_to_empty(cls, value):
        """旧库迁移留下的 NULL JSON 数组必须按空数组读，不能把整页打成 500。

        `answer_images` / `answer_crops` 是后来加的列（老行全是 NULL），模型上
        的 `default=list` 只作用于新插入对象，不会回填已存在的行，也不会把
        从库里读出的 NULL 变成 `[]`。Pydantic 对 `list[...]` 字段收到 None
        直接报 ValidationError——`/api/questions` 序列化第一行就整页 500。
        这里在进入列表校验前把 None 归一为 []。
        """
        return [] if value is None else value


class QuestionPatch(BaseModel):
    stem: Optional[str] = None
    stem_html: Optional[str] = None
    options: Optional[list[str]] = None
    answer: Optional[str] = None
    answer_status: Optional[str] = None
    answer_image: Optional[str] = None
    answer_images: list[str] = []
    answer_crops: list[dict] = []
    analysis: Optional[str] = None
    q_type: Optional[str] = None
    images: Optional[list[dict]] = None
    difficulty: Optional[int] = Field(None, ge=1, le=5)
    knowledge_points: Optional[list[str]] = None
    unit_id: Optional[int] = None
    scope_status: Optional[str] = None
    scope_reason: Optional[str] = None
    status: Optional[str] = None
    tags: Optional[list[str]] = None


class KPAliasIn(BaseModel):
    alias: str = Field(min_length=1, max_length=200)


class PaperGenerate(BaseModel):
    textbook_id: int
    unit_ids: Optional[list[int]] = None
    unit_from: int = 1
    unit_to: Optional[int] = None
    title: Optional[str] = None
    total_score: float = Field(100, gt=0, description="试卷总分，必须为正数")
    duration_minutes: int = 60
    include_extension: bool = False
    difficulty_min: Optional[int] = Field(None, ge=1, le=5)
    difficulty_max: Optional[int] = Field(None, ge=1, le=5)
    difficulty_distribution: dict[int, int] = Field(
        default_factory=dict,
        description="可选：目标难度分布，如 {1:2,3:8,5:2}。键为 1–5 档，值的和必须等于题目总数；为空时按难度区间中点作目标")
    counts: dict[str, int] = Field(default_factory=dict, description='按题型要求数量，如 {"单选题":10,"填空题":8}')
    per_type_score: dict[str, float] = Field(default_factory=dict, description="覆盖每种题型每题分值")
    kp_targets: list[str] = Field(
        default_factory=list,
        description="必须覆盖的知识点。抽完后若有未覆盖的，会在 shortage 里列出")
    require_kp_coverage: bool = Field(
        False,
        description="为 true 时，kp_targets 中有知识点未覆盖就拒绝出卷；默认 false 只记入 shortage")
    allow_short: bool = Field(
        False,
        description="配额凑不齐时是否允许少出。默认 false——少出几题看起来「正常」，"
                    "但不符合要求时应当明确报错")
    seed: Optional[int] = None

    @field_validator("difficulty_distribution")
    @classmethod
    def _check_difficulty_distribution(cls, v):
        if not v:
            return {}
        bad_keys = [k for k in v if k not in (1, 2, 3, 4, 5)]
        if bad_keys:
            raise ValueError("difficulty_distribution 的难度键只能是 1–5")
        bad_counts = [n for n in v.values() if n < 0]
        if bad_counts:
            raise ValueError("difficulty_distribution 的题数必须是非负整数")
        return {int(k): int(n) for k, n in v.items() if int(n) > 0}


class PaperQuestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    seq: int
    score: float
    question_id: Optional[int] = None
    snapshot: dict[str, Any]


class PaperOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    subject: str
    grade: int
    semester: str
    textbook_id: Optional[int] = None
    unit_from: Optional[int] = None
    unit_to: Optional[int] = None
    unit_ids: list[int] = []
    unit_seqs: list[int] = []
    total_score: float
    duration_minutes: int
    include_extension: bool
    difficulty_min: Optional[int] = None
    difficulty_max: Optional[int] = None
    created_at: datetime
    items: list[PaperQuestionOut] = []


class PaperBrief(BaseModel):
    id: int
    title: str
    subject: str
    grade: int
    semester: str
    total_score: float
    duration_minutes: int
    question_count: int
    unit_from: Optional[int] = None
    unit_to: Optional[int] = None
    unit_seqs: list[int] = []
    difficulty_min: Optional[int] = None
    difficulty_max: Optional[int] = None
    created_at: datetime


class SettingsOut(BaseModel):
    llm_provider: str = "glm"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    max_pages: int = 30
    allow_ai_draft_in_paper: bool = False


class SettingsIn(BaseModel):
    llm_provider: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    llm_model: Optional[str] = None
    max_pages: Optional[int] = None
    allow_ai_draft_in_paper: Optional[bool] = None

    @field_validator("llm_base_url")
    @classmethod
    def _check_llm_base_url(cls, v):
        if v is None:
            return v
        url = v.strip()
        if url and not url.lower().startswith("https://"):
            raise ValueError(
                "llm_base_url 只接受 https:// 开头的地址，或留空使用默认端点。")
        return url


class StatsOut(BaseModel):
    books: int
    textbooks: int
    questions: int
    confirmed_questions: int
    draft_questions: int
    suspect_questions: int
    extension_questions: int
    missing_answer_questions: int = 0
    ai_draft_questions: int = 0
    papers: int
    by_subject: dict[str, int] = {}
    by_type: dict[str, int] = {}


class AnswerBackfillItem(BaseModel):
    source_id: Optional[int] = None
    batch_id: Optional[int] = None
    book_id: Optional[int] = None
    book_title: Optional[str] = None
    source_file: Optional[str] = None
    question_no: str
    answer: str = ""
    answer_image: Optional[str] = None
    answer_images: list[str] = []
    answer_crops: list[dict] = []
    answer_status: Optional[str] = None


class AnswerBackfill(BaseModel):
    items: list[AnswerBackfillItem]
    dry_run: bool = False


class AnswerParseRequest(BaseModel):
    """纯文字答案清单的解析请求。"""

    text: str = Field(..., description="原始答案文本，如「1.B 2.C 3.解：...」")
    batch_id: Optional[int] = None
    book_id: Optional[int] = None
    book_title: Optional[str] = None
    source_file: Optional[str] = None


class ReviewAction(BaseModel):
    action: str = Field(..., description="accept | reject")
    question_id: Optional[int] = None
    note: Optional[str] = None
