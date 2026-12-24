"""ORM 模型：题目、来源、导入批次三表分离。

设计要点见 docs/数据模型与实施决策.md：
- questions 是一道题本身（内容 + 身份 + 教学判定），不含 book_id / question_no
- question_sources 记录这道题在某份文档的哪个位置出现过，题号与答案都在这里
- import_batches 是导入历史，按源文件归批，也是补答案时的抓取入口
"""
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Book(Base):
    """一册书或一份文档。

    唯一键包含 source_file：同名同版本的两份试卷只有靠源文件名才能区分，
    否则会被合并成一个 book 并导致题号冲突。
    """

    __tablename__ = "books"
    __table_args__ = (
        UniqueConstraint("title", "publisher", "subject", "grade", "semester",
                         "edition_year", "source_file", name="uq_book"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(16))
    subject: Mapped[str] = mapped_column(String(16))
    grade: Mapped[int] = mapped_column(Integer)
    semester: Mapped[str] = mapped_column(String(8))
    publisher: Mapped[str] = mapped_column(String(32))
    edition_year: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    source_file: Mapped[str] = mapped_column(Text, default="", nullable=False, server_default="")
    doc_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    exam_year: Mapped[str | None] = mapped_column(String(16), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    units: Mapped[list["Unit"]] = relationship(back_populates="book", cascade="all, delete-orphan")
    batches: Mapped[list["ImportBatch"]] = relationship(back_populates="book", cascade="all, delete-orphan")


class Unit(Base):
    """单元/章。课本单元的 knowledge_points 构成『纲』。"""

    __tablename__ = "units"
    __table_args__ = (UniqueConstraint("book_id", "seq", name="uq_unit"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    knowledge_points: Mapped[list] = mapped_column(JSON, default=list)

    book: Mapped[Book] = relationship(back_populates="units")
    lessons: Mapped[list["Lesson"]] = relationship(back_populates="unit", cascade="all, delete-orphan")
    kp_links: Mapped[list["UnitKP"]] = relationship(
        back_populates="unit", cascade="all, delete-orphan",
        lazy="selectin")


class Lesson(Base):
    __tablename__ = "lessons"
    __table_args__ = (UniqueConstraint("unit_id", "seq", name="uq_lesson"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    pages: Mapped[str | None] = mapped_column(String(64), nullable=True)

    unit: Mapped[Unit] = relationship(back_populates="lessons")


class PageAsset(Base):
    """文件级索引：扫描页/试卷页/课本页。"""

    __tablename__ = "page_assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    unit_id: Mapped[int | None] = mapped_column(ForeignKey("units.id", ondelete="SET NULL"), nullable=True)
    lesson_id: Mapped[int | None] = mapped_column(ForeignKey("lessons.id", ondelete="SET NULL"), nullable=True)
    path: Mapped[str] = mapped_column(Text)
    page_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(16), default="scan")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class ImportBatch(Base):
    """一次导入的历史记录。按源文件归批：同一份文档重导命中同一批次。"""

    __tablename__ = "import_batches"
    __table_args__ = (
        UniqueConstraint("book_id", "source_file", name="uq_batch_file"),
        Index("ix_batch_book", "book_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    doc_kind: Mapped[str] = mapped_column(String(16))
    source_file: Mapped[str] = mapped_column(Text, default="", nullable=False, server_default="")
    doc_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    question_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="active")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    book: Mapped[Book] = relationship(back_populates="batches")
    sources: Mapped[list["QuestionSource"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan")


class Question(Base):
    """一道题。不含 book_id / question_no——那些属于来源，见 QuestionSource。

    scope_status：ok=范围内 extension=提优拓展 suspect=疑似超纲 pending=待定
    answer_status：present=有答案 missing=待补 ai_draft=AI 草稿（默认不入卷）
    content_format：text=文字层直取 omml=公式转换 ocr=视觉识别。
                    决定自动覆盖是否安全：ocr 结果不确定，一律转人工。
    """

    __tablename__ = "questions"
    __table_args__ = (
        UniqueConstraint("subject", "grade", "content_hash", name="uq_question_content"),
        Index("ix_questions_status", "status"),
        Index("ix_questions_scope", "scope_status"),
        Index("ix_questions_type", "q_type"),
        Index("ix_questions_answer_status", "answer_status"),
        Index("ix_questions_unit", "unit_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    subject: Mapped[str] = mapped_column(String(16), nullable=False)
    grade: Mapped[int] = mapped_column(Integer, nullable=False)
    semester: Mapped[str] = mapped_column(String(8), nullable=False)

    stem: Mapped[str] = mapped_column(Text)
    stem_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    options: Mapped[list | None] = mapped_column(JSON, nullable=True)
    answer: Mapped[str] = mapped_column(Text, default="", server_default="")
    answer_status: Mapped[str] = mapped_column(
        String(16), default="missing", server_default="missing")
    answer_image: Mapped[str | None] = mapped_column(Text, nullable=True)
    analysis: Mapped[str | None] = mapped_column(Text, nullable=True)
    q_type: Mapped[str] = mapped_column(String(16))
    difficulty: Mapped[int] = mapped_column(Integer, default=3)
    difficulty_auto: Mapped[float | None] = mapped_column(
        Float, nullable=True)
    knowledge_points: Mapped[list] = mapped_column(JSON, default=list)
    images: Mapped[list] = mapped_column(JSON, default=list)
    answer_images: Mapped[list] = mapped_column(JSON, default=list)
    answer_crops: Mapped[list] = mapped_column(JSON, default=list)
    content: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    content_format: Mapped[str] = mapped_column(
        String(8), default="text", server_default="text")

    unit_id: Mapped[int | None] = mapped_column(ForeignKey("units.id", ondelete="SET NULL"), nullable=True)
    scope_status: Mapped[str] = mapped_column(String(16), default="pending")
    scope_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    scope_computed: Mapped[str | None] = mapped_column(String(16), nullable=True)
    scope_override: Mapped[str | None] = mapped_column(String(16), nullable=True)
    scope_unmatched: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="draft")

    content_hash: Mapped[str] = mapped_column(String(32), nullable=False)

    source_project: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_question_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    tags: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    unit: Mapped[Unit | None] = relationship()
    sources: Mapped[list["QuestionSource"]] = relationship(
        back_populates="question", cascade="all, delete-orphan")


class QuestionSource(Base):
    """这道题在某份文档的某个位置出现过。

    question_no 为 NULL 表示无题号（讲义/教辅），此时由内容哈希确定身份。
    唯一索引为部分索引（见 migrations/0002），question_no IS NULL 的行不参与。
    """

    __tablename__ = "question_sources"
    __table_args__ = (
        Index("ix_source_question", "question_id"),
        Index("ix_source_batch", "batch_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), nullable=False)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("import_batches.id", ondelete="CASCADE"), nullable=False)
    question_no: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source_page: Mapped[str | None] = mapped_column(String(200), nullable=True)
    seq_in_batch: Mapped[int | None] = mapped_column(Integer, nullable=True)
    doc_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    unbound: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    answer: Mapped[str] = mapped_column(Text, default="", server_default="")
    answer_image: Mapped[str | None] = mapped_column(Text, nullable=True)
    answer_status: Mapped[str] = mapped_column(String(16), default="missing", server_default="missing")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    question: Mapped[Question] = relationship(back_populates="sources")
    batch: Mapped[ImportBatch] = relationship(back_populates="sources")


class Paper(Base):
    """一次组卷的记录与配置。"""

    __tablename__ = "papers"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    textbook_id: Mapped[int | None] = mapped_column(ForeignKey("books.id", ondelete="SET NULL"), nullable=True)
    subject: Mapped[str] = mapped_column(String(16))
    grade: Mapped[int] = mapped_column(Integer)
    semester: Mapped[str] = mapped_column(String(8))
    unit_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unit_to: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unit_ids: Mapped[list] = mapped_column(JSON, default=list)
    total_score: Mapped[float] = mapped_column(Float, default=100)
    duration_minutes: Mapped[int] = mapped_column(Integer, default=60)
    include_extension: Mapped[bool] = mapped_column(Boolean, default=False)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    items: Mapped[list["PaperQuestion"]] = relationship(
        back_populates="paper", cascade="all, delete-orphan", order_by="PaperQuestion.seq"
    )


class PaperQuestion(Base):
    """卷中题。snapshot 固化题面，题库后续修改不影响已出试卷。"""

    __tablename__ = "paper_questions"
    __table_args__ = (UniqueConstraint("paper_id", "seq", name="uq_paper_question"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    question_id: Mapped[int | None] = mapped_column(ForeignKey("questions.id", ondelete="SET NULL"), nullable=True)
    seq: Mapped[int] = mapped_column(Integer)
    score: Mapped[float] = mapped_column(Float)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)

    paper: Mapped[Paper] = relationship(back_populates="items")


class AnswerStaging(Base):
    """待匹配答案暂存区。答案文档中无法匹配到题目的条目，不得丢弃。"""

    __tablename__ = "answer_staging"
    __table_args__ = (Index("ix_staging_status", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    raw_text: Mapped[str] = mapped_column(Text)
    question_no: Mapped[str | None] = mapped_column(String(16), nullable=True)
    answer: Mapped[str] = mapped_column(Text, default="", server_default="")
    answer_image: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_batches.id", ondelete="SET NULL"), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ReviewQueue(Base):
    """待复核队列。高风险修订不直接落库，新内容存此处等人工裁决。

    kind 语义（导入端决定）：
    - high_risk_revision      同槽位、内容变了且涉及公式/图片/OCR → 保留旧内容，新内容待裁决
    - suspected_misplacement  同槽位但内容完全不像 → 拆为两题，新题待裁决
    - bad_question            单题缺必填信息（知识点/题型/题干）→ 整题不入库，待补全
    - unparseable_document    整份文档无法可靠拆解 → 整批不入库，待换源文件

    pending_* 字段是「有一份新内容等着入库」的意思。人工在队列里改完，
    点采纳才真正写进 questions；点驳回则连同候选内容一起丢弃。
    """

    __tablename__ = "review_queue"
    __table_args__ = (Index("ix_review_open", "resolved_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int | None] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), nullable=True)
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("question_sources.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    incoming: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    current: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_batches.id", ondelete="SET NULL"), nullable=True)
    book_id: Mapped[int | None] = mapped_column(
        ForeignKey("books.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    source_dir: Mapped[str | None] = mapped_column(Text, nullable=True)


class DifficultyLabel(Base):
    """人工难度校准记录。老师在编辑页改难度时静默记一条。

    ## 为什么保留 `features` 快照

    特征算法会演进。若只存「当时的自动分」，旧记录在新算法下无法复现，
    拿它们拟合出的权重会把新旧算法混在一起算，结果是错的。

    存下当时的八个特征，拟合时直接用快照，与当时的算法版本解耦。

    ## 为什么 `auto` 可空

    人工改难度时若还没算过自动分（历史数据），这条记录仍有价值——它说明
    「人认为这题是几档」，可作标签；`auto` 为空只表示缺这一侧的对照。
    """

    __tablename__ = "difficulty_labels"
    __table_args__ = (
        Index("ix_dl_question", "question_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"))
    auto: Mapped[float | None] = mapped_column(Float, nullable=True)
    human: Mapped[int] = mapped_column(Integer)
    features: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Setting(Base):
    """键值设置（LLM 供应商、key 等）。"""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)


class SchemaMeta(Base):
    """迁移版本记录。"""

    __tablename__ = "schema_meta"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class KPDef(Base):
    """知识点本体。`name` 唯一——同名考点在全书范围内收敛成一条。

    在它出现之前，知识点只是 `units` / `questions` 里 JSON 数组中的字符串。
    三件事做不出来：别名（只能靠去修饰词的近似匹配）、跨册共享（各存一份）、
    统计（扫全部行反序列化）。

    `subject`/`grade`/`stage` 记录**首次被登记的位置**，不参与判定：
    同一个考点可能横跨学段（如「分数」），用哪一册的归属去限制它都会误判。
    """

    __tablename__ = "kp_def"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    subject: Mapped[str | None] = mapped_column(String(32), nullable=True)
    grade: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stage: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class KPAlias(Base):
    """知识点的别名。`alias` 全局唯一——一个写法只能指向一个考点。

    `source` 区分两种来源，这决定了谁能改它：

    - `manual`：人工登记。**永不被自动流程改动**；
    - `approx`：近似匹配自动登记（去修饰词后命中）。算法改进时可重算。

    没有这个区分的话，自动登记会覆盖人工确认——那正是
    `match_approximate` 目前只能「猜」而不能「记住」的原因。
    """

    __tablename__ = "kp_alias"

    __table_args__ = (
        UniqueConstraint("alias", name="uq_kp_alias_alias"),
        Index("ix_kp_alias_kp", "kp_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kp_id: Mapped[int] = mapped_column(ForeignKey("kp_def.id", ondelete="CASCADE"))
    alias: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(16), default="manual")
    created_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class UnitKP(Base):
    """哪一册的哪一章包含这个考点（教材纲）。"""

    __tablename__ = "unit_kp"

    __table_args__ = (
        UniqueConstraint("unit_id", "kp_id", name="uq_unit_kp"),
        Index("ix_unit_kp_kp", "kp_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id", ondelete="CASCADE"))
    kp_id: Mapped[int] = mapped_column(ForeignKey("kp_def.id", ondelete="CASCADE"))
    seq: Mapped[int | None] = mapped_column(Integer, nullable=True)

    unit: Mapped["Unit"] = relationship(back_populates="kp_links")
    kp: Mapped["KPDef"] = relationship(lazy="joined")


class QuestionKP(Base):
    """题与考点的多对多。

    `source` 记录这条关联的来源（`import` = 拆解端给的，`manual` = 人工改的），
    以便「重新导入是否应当覆盖人工标注」有据可依。
    """

    __tablename__ = "question_kp"

    __table_args__ = (
        UniqueConstraint("question_id", "kp_id", name="uq_question_kp"),
        Index("ix_question_kp_kp", "kp_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"))
    kp_id: Mapped[int] = mapped_column(ForeignKey("kp_def.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(16), default="import")

    kp: Mapped["KPDef"] = relationship(lazy="joined")

