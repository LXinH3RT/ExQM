# 拆解产物 schema

两套 schema，Agent 模式与内置 LLM 模式共用，`bundle_import.validate_bundle()` 按内容自动识别。

| 文件 | 用途 | 产物形态 |
|---|---|---|
| `catalog-bundle.schema.json` | 目录级拆解：册 → 单元 → 课时/页 | 课本即「纲」，其单元的 `knowledge_points` 是判定题目是否超纲的标尺 |
| `question-bundle.schema.json` | 题目级拆解：册 + 题目列表 | 试卷/教辅/讲义的题目，含 `question_no`、`answer_status` 等桥接字段 |

## 与旧版的差异

`question-bundle` 已扩展为可承载 ZhiTi 精加工产物（ExQM 阶段 0a）：

- `answer` 不再必填，允许空字符串 —— 无答案题可入库
- `difficulty` 放宽到 1–5
- `q_type` 追加中学题型（单选题/多选题/…/作文题）
- 新增 `stem_html` / `content` / `content_format` / `answer_status` / `answer_image` /
  `question_no` / `seq_in_batch` / `source_project` / `source_question_id`
- `question_no` 为 **string**：一题多小问用 `"3-1"`，不允许 int 混用

`catalog-bundle` 的 `book` 新增 `doc_date`，`role` 追加 `lecture`（讲义）。

## 关键约定

- **`additionalProperties: false`**：每个新字段都必须显式加入 schema，否则整包被拒
- **`question_no` 语义**：卷面印刷题号，不是题目在库内的序号，也不是 ZhiTi 的全局 `order`
- **`seq_in_batch`**：文档内排列序，是重导对齐的依据（题号本身可能正是要修正的对象）
- **`content_format`**：`text` / `omml` / `ocr`，决定重导时能否自动覆盖（`ocr` 一律转人工）

完整数据模型与撞车规则见 `docs/数据模型与实施决策.md`。
