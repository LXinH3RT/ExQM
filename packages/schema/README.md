# 拆解产物 schema

两套 schema，Agent 模式与内置 LLM 模式共用，`bundle_import.validate_bundle()`
按内容自动识别是哪种。

| 文件 | 用途 | 产物形态 |
|---|---|---|
| `catalog-bundle.schema.json` | 目录级拆解：册 → 单元 → 课时/页 | 课本即「纲」，其单元的 `knowledge_points` 是判定题目是否超纲的标尺 |
| `question-bundle.schema.json` | 题目级拆解：册 + 题目列表 | 试卷/教辅/讲义的题目，含 `question_no`、`answer_status` 等桥接字段 |

## 与旧版的差异

`question-bundle` 已扩展为可承载 ZhiTi 精加工产物（ExQM 阶段 0a）：

- `answer` 不再必填，允许空字符串 —— 无答案题可入库
- `difficulty` 放宽到 1–5
- `q_type` 收敛为 **四类**：`单选题` / `多选题` / `填空题` / `解答题`。
  另接受一个旧写法 `计算题`，导入端折为**填空题**。
  其余旧名（`口算`、`选择`、`填空`、`判断`、`拼音`、`连线`、`默写`、`作文题`、
  `阅读理解`、`其他` 等）已于 2026-11-29 按用户决定**删除**，不再是合法输入；
  含这些名字的 bundle 会在导入前预检时被拒，并指出是第几题、应改成什么。
  卷面原始写法可用可选的 `raw_q_type` 留档（该字段不受枚举限制）
- 新增 `stem_html` / `content` / `content_format` / `answer_status` / `answer_image` /
  `question_no` / `seq_in_batch` / `source_project` / `source_question_id`
- `question_no` 为 **string**：一题多小问用 `"3-1"`，不允许 int 混用

`catalog-bundle` 的 `book` 新增 `doc_date`，`role` 收敛为 `textbook` / `paper` / `misc` 三档
（旧值 `paper_set`、`self_made` 视同 `paper`，`workbook`、`lecture` 视同 `misc`）。

1.1.6 起 `book` 再新增两项：

- **`exam_year`**（字符串，可选）：考学年份，如 `2026-2027`。
  与 `edition_year`（教材版别年份，如 2025 年版）是**两个概念，不能合并**——
  混用会让「2026」同时命中教材和试卷。缺省时导入端从标题自动解析，
  解析不出就留空（资料库里按「未标注」筛），不猜。
- **`pages`**（数组，可选）：原卷整页图索引，供审核时对照原卷。
  每项含 `path`（必填）、`page_no`、`kind`、`note`。
  `page_no` 是**卷面页序**，与 PDF 物理页不一定相同——部分试卷把 3 页卷面
  并排印在一张纸上，拆页时会切开，此时一页 PDF 对应多张图。
  生成方式见 [Word 拆解指南](../../docs/Word拆解指南.md#对照原卷)。

## 关键约定

- **`additionalProperties: false`**：每个新字段都必须显式加入 schema，否则整包被拒
- **`question_no` 语义**：卷面印刷题号，不是题目在库内的序号，也不是 ZhiTi 的全局 `order`
- **`seq_in_batch`**：文档内排列序，是重导对齐的依据（题号本身可能正是要修正的对象）
- **`content_format`**：`text` / `omml` / `ocr`，决定重导时能否自动覆盖（`ocr` 一律转人工）

## 怎么用这两套 schema

三个场景，判据都在 schema 里，不必另找文档：

| 场景 | 读哪份 | 要点 |
|---|---|---|
| 建纲（课本目录 + 知识点） | `catalog-bundle` | `units[].knowledge_points` 不能空——空纲等于没有标尺，所有题都会被判「疑似超纲」 |
| 拆题（试卷/教辅逐题） | `question-bundle` | 每题 `knowledge_points` 必须与挂靠课纲里的名字**逐字一致** |
| 校验而不入库 | 任一份 | 见 [agent/AGENTS.md](../../agent/AGENTS.md) 的「只校验不入库」一节 |

`$ref` 可以跨文件引用：`question-bundle` 里的 `book` 允许写成
`{"$ref": "catalog-bundle.schema.json#/$defs/book"}`，导入前会被就地展开。

## 关于本仓库的 schema 校验

`additionalProperties: false` 是刻意的。放宽它会让拼错的字段静默丢失——
`knowledge_pionts` 这种笔误能通过校验，然后在导入时被忽略，题目落进
「待对纲」而没有任何报错。整包被拒、明确指出哪一条不合规，比静默丢数据好。

## 代码约定

schema 文件里的 `description` 字段属于**数据契约**，随 bundle 一起分发、
也会出现在校验报错里，因此保留（它们不是注释，是契约的一部分）。
本仓库源码不写注释，理由见根 [AGENTS.md](../../AGENTS.md)。
