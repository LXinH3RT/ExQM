from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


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
    description: Optional[str] = None
    # 该册（纲）覆盖到的已确认题量。组卷页据此把「有题的册」排在前面并默认选中，
    # 否则打开页面看到的是一册一道题都没有的纲，配额表全是 0，像是功能坏了。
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
    analysis: Optional[str] = None
    q_type: str
    difficulty: int
    knowledge_points: list[str] = []
    images: list[dict] = []
    content_format: str = "text"
    scope_status: str
    scope_reason: Optional[str] = None
    status: str
    # 来源信息（由 question_sources 汇总）
    question_no: Optional[str] = None
    source_page: Optional[str] = None
    batch_id: Optional[int] = None
    book_id: Optional[int] = None
    book_title: str = ""
    doc_date: Optional[str] = None
    source_titles: list[str] = []
    # 单元
    unit_name: Optional[str] = None
    unit_seq: Optional[int] = None


class QuestionPatch(BaseModel):
    stem: Optional[str] = None
    stem_html: Optional[str] = None
    options: Optional[list[str]] = None
    answer: Optional[str] = None
    answer_status: Optional[str] = None
    answer_image: Optional[str] = None
    analysis: Optional[str] = None
    q_type: Optional[str] = None
    difficulty: Optional[int] = Field(None, ge=1, le=5)
    knowledge_points: Optional[list[str]] = None
    unit_id: Optional[int] = None
    scope_status: Optional[str] = None
    scope_reason: Optional[str] = None
    status: Optional[str] = None
    tags: Optional[list[str]] = None


class PaperGenerate(BaseModel):
    textbook_id: int
    # 范围：优先用 unit_ids（复选，允许不连续），否则退回 unit_from~unit_to 连续区间。
    # 两个都保留是因为历史试卷里存的是 from~to，读旧卷仍要能解释出范围文案。
    unit_ids: Optional[list[int]] = None
    unit_from: int = 1
    unit_to: Optional[int] = None
    title: Optional[str] = None
    total_score: float = 100
    duration_minutes: int = 60
    include_extension: bool = False
    # 难度区间（含端点，1-5）。None 表示不限。
    difficulty_min: Optional[int] = Field(None, ge=1, le=5)
    difficulty_max: Optional[int] = Field(None, ge=1, le=5)
    counts: dict[str, int] = Field(default_factory=dict, description='按题型要求数量，如 {"单选题":10,"填空题":8}')
    per_type_score: dict[str, float] = Field(default_factory=dict, description="覆盖每种题型每题分值")
    seed: Optional[int] = None


class PaperQuestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    seq: int
    score: float
    question_id: Optional[int] = None
    snapshot: dict[str, Any]


class PaperOut(BaseModel):
    # from_attributes：接口直接拿 ORM 的 Paper 转过来，再补三个只存在于
    # config JSON 里的派生字段（unit_seqs / difficulty_min / difficulty_max）。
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
    unit_seqs: list[int] = []          # 复选范围对应的章号，供卷面文案显示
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


# ------------------------------------------------------------ 答案回填

class AnswerBackfillItem(BaseModel):
    source_id: Optional[int] = None
    batch_id: Optional[int] = None
    book_id: Optional[int] = None
    book_title: Optional[str] = None
    source_file: Optional[str] = None
    question_no: str
    answer: str = ""
    answer_image: Optional[str] = None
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
