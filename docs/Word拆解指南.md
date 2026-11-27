# 从 Word 文档（docx）拆解题目

适用于**有电子原稿**的试卷/教辅。docx 里的公式是 OMML（Word 公式对象），
可以无损转成 LaTeX，质量远好于截图识别。扫描 PDF 请走视觉识别路线（见 [Agent拆解指南](Agent拆解指南.md)）。

## 为什么直接用 docx，而不是转 PDF 再识别

| 路线 | 公式质量 | 图片 | 结论 |
|---|---|---|---|
| docx → 直读 `word/document.xml` 的 OMML | 结构精确，实测一次映射 124/124 全对 | 原图可直接取出 | **首选** |
| docx → docx-preview → MathML → LaTeX | 两次有损转换 | 需另取 | 不采用 |
| docx → PDF → 文字层抽取 | 公式全部丢失，只剩字符 | 需裁剪 | 仅在无 docx 时用 |
| 扫描件 → 视觉识别 | 结果不确定，重导必须转人工 | 整页图 | 兜底 |

关键结论：**不要走 docx-preview → MathML → LaTeX**。`docx-preview` 确实把 `m:oMath`
解析成 MathML，但那是两次有损转换；直接读 `m:oMath` 做一次映射即可。

## 三步流程

```bash
# 1) 机械转换：docx -> bundle（题干、公式、选项、题图）
.venv/Scripts/python scripts/docx_to_bundle.py 卷子.docx data/inbox/bundle.json meta.json

# 2) 教学标注：按题号补知识点与单元（这一步必须由人/Agent 判断）
.venv/Scripts/python scripts/annotate_bundle.py data/inbox/bundle.json data/inbox/kmap.json

# 3) 校验并入库
.venv/Scripts/python scripts/import_bundle.py data/inbox/bundle.json
```

`meta.json` 只需给册元信息：

```json
{ "title": "某校八年级上学期期中数学试卷", "subject": "数学", "grade": 8,
  "semester": "上册", "publisher": "人教版", "edition_year": 2025, "role": "paper_set" }
```

`kmap.json` 按题号给知识点，键是卷面题号字符串：

```json
{ "3": { "knowledge_points": ["全等三角形的性质"], "unit_hint": { "seq": 14 } } }
```

## 第 1 步做了什么

- 解析 `word/document.xml`，按文档顺序抽取文字、`m:oMath` 公式、内嵌图片；
- 公式转成 `$...$` 内联 LaTeX，图片以 `[图]` 占位并落到 `<bundle名>_assets/`；
- 按题号切题（题号后必须跟 `．、` 等分隔符，否则标题里的年份会被误认成题号）；
- 把 `A．… B．…` 拆进 `options` 数组（支持 `A．3B．5` 这类短选项）；
- 判定 `content_format`：有公式为 `omml`，否则 `text`。**带插图不等于 OCR**——
  文字来自文字层时标成 `ocr` 会让每次重导都被强制转人工。

第 1 步产出的知识点是占位值 `待标注`，这是有意为之：题型和考点属于教学判断，
机械转换器不猜。未标注的题入库后判为 `suspect`，落到待审核页，不会静默混进组卷池。

## 第 2 步为什么单独存在

知识点必须与教材纲里的名字**逐字一致**，否则对纲校验会判为「疑似超纲」。
把这一步拆成独立脚本，是为了让标注结果可复核、可重跑、可 diff，
而不是埋在转换器里靠启发式猜测。

## 常见坑

- **题图全丢**：`document.xml.rels` 的 `Target` 是相对 `word/` 的，必须补前缀成
  `word/media/image1.png`，否则 `zipfile.read()` 抛 KeyError 后静默跳过。
- **题号错乱**：`2026-2027学年…` 这类标题行不能当题号；判据是数字后必须跟分隔符。
- **选项粘连**：`A．3B．5C．9D．15` 的字母前面紧贴数字，不能用「前一字符不是字母数字」界定。
- **公式打印不出**：见 [本地部署](本地部署.md) 中关于打印视图内联 KaTeX 的说明。
- **Windows 编码**：所有文件读写显式 `encoding="utf-8"`。

## 自检

```bash
.venv/Scripts/python -m pytest apps/api/tests -q
```

`tests/test_docx_to_bundle.py` 覆盖上面每一个坑：它自己生成最小 docx，
不依赖任何版权素材，因此可以在公开仓库里长期作为护栏。
