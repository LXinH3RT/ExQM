# 本地 Agent 拆解手册

> 给谁看：ZCode / Claude Code / Cursor 等本地编码 Agent，以及想手动跑流程的人。
> 你的任务：把用户指定的课本 / 教辅 / 试卷 PDF，拆解成符合本仓库 schema 的 JSON bundle，
> 投递到 `data/inbox/`。
>
> 这份手册同时适用于**免安装包**与**源码仓库**两种环境。两者唯一的差别是
> Python 解释器在哪，见下面「校验命令」一节——请先确认用户是哪种环境再给命令。

## 铁律（先读这个）

1. **版权**：只处理用户本地的文件。拆解产物 JSON 是结构化数据，投递到 `data/inbox/`
   （不进版本控制）。**绝不**把 PDF、扫描图、整页图片提交进代码仓库，也不要写进 `seed/`。
   `seed/` 是随程序分发的目录，放进去的内容会被所有用户看到。
2. **产物必须过校验**：写完 bundle 必须执行 `scripts/import_bundle.py`
   （会校验并入库，命令按环境见下节），失败就修到通过。
3. **只在 `data/` 里写东西**：拆解产物、题图、临时文件都放 `data/` 下。
   程序目录里的其他部分是代码，改动会在下次更新时被覆盖。
4. **先查后拆**：拆之前先看库里是否已有同名书（`GET /api/books`，或直接查
   `data/tiku.db`），避免重复建册。
5. **不猜**：元信息（年级、学期、出版社、版别年份、资料类型）读不出来就问用户。
   挂错册的返工成本比问一句高得多。

## 两种拆解任务

### A. 目录级拆解（课本 / 教辅的目录索引）

产物：**catalog-bundle**（book + units）。课本（`role=textbook`）是全系统的『纲』，
它的 `knowledge_points` 决定后面的题算不算超纲——宁可细，不要空着。
知识点命名保持人类可读的中文短语，如 `分与合`、`两拼音节拼读`。

做法：

1. 把目录页/每页转成 PNG：用仓库脚本 `scripts/pdf_to_pages.py`，
   它已处理好多页与文字层统计；不要直接调用某个 PDF 库的 API。
2. 逐页读图（你有视觉能力），识别：单元序号与名称、课时名、页码。
3. 为每个单元整理 knowledge_points（依据单元名 + 页面内容，不要编造超前的考点名）。
4. 产出 bundle，格式以 `packages/schema/catalog-bundle.schema.json` 为准。

   **没有现成的例子可抄。** 仓库不再附带任何教材纲（原因见 `seed/README.md`），
   所以你只能读 schema。这是有意为之：纲的内容必须来自用户自己的课本。

### B. 题目级拆解（试卷 / 教辅的每道题）

产物：**question-bundle**（book + questions）。要求：

1. 每道题独立拆出：stem（图形用 ●▲★■○ 等符号写在题干里）、options、answer、
   analysis、q_type、difficulty、knowledge_points。
2. `q_type` 只能取四类：`单选题` / `多选题` / `填空题` / `解答题`。
   卷面印的「口算」「计算」「判断」「拼音」「默写」等细分题型要折叠进来
   （计算题按现行口径归**填空题**）。原始写法可放 `raw_q_type` 备查，它不受枚举限制。
   写旧题型名会在导入前预检时被拒，并提示是第几题、应改成什么。

   **单选与多选不要靠「选项个数」或题干措辞判。** 这两类题的题干问法
   （「下列正确的是」「则（  ）」）和选项个数（4 个）常常完全相同，
   唯一可靠的依据是**这道题所在大题的标题**：
   标题写「有多项符合题目要求」「全部选对」「少选得部分分」→ 多选；
   写「只有一个是符合题目要求的」「单项选择题」→ 单选。
   判不出来时**按单选**：多选标成单选，选项是齐的，人工复核一眼能改；
   单选标成多选，判分方式就错了。
3. **表格要还原成结构，不能只留文字。** 统计题的列联表、临界值表是题目
   的一部分，丢了就没法作答。用 HTML `<table>` 写进 `stem_html`，
   保留行列与它在题干中的**原始位置**（「观察下表……（表）…请回答」）。
   `stem` 里保留纯文字版本供检索与切题判据用。
4. **知识点命名必须与挂靠课本纲里的名字完全一致**（先读纲：
   `select name, knowledge_points from units where book_id = <课本id>`）。
   纲里没有的考点名 → 先判断：属于本年级内容就补进课本纲的 bundle（先拆目录级），
   是有意超前的提优题就给 `scope_status: "extension"` + `scope_reason`。
5. 看图题：能用符号表达的写进 stem；表达不了的就地裁剪题图区域存 PNG
   （放 `data/inbox/images/<册名>/`，bundle 里写相对路径），导入时会自动收进资料库。
6. bundle 里给 `source_textbook_title`（挂靠的课本标题）和每题 `unit_hint`（`{seq: N}`）。

`role` 只有三档：`textbook`（课本，即纲）/ `paper`（试卷）/ `misc`（教辅、讲义等其它）。
旧写法 `paper_set`、`self_made` 会被视同 `paper`，`workbook`、`lecture` 视同 `misc`——
但请直接用三档新值，别依赖兼容映射。

## 校验命令（按环境选一种）

**先确认环境**，两者的解释器路径不同，用错了会直接报「不是内部或外部命令」。

判据只有一条：目录里有 `python/` 子目录就是免安装包，有 `.venv/` 就是源码仓库。

### 免安装包（目录里有 `python/` 子目录）

程序自带解释器，**没有虚拟环境目录**。

Windows：

```bat
python\python.exe scripts\import_bundle.py data\inbox\your-bundle.json
```

macOS / Linux：

```bash
python/bin/python3 scripts/import_bundle.py data/inbox/your-bundle.json
```

### 源码仓库（目录里有 `.venv/`）

Windows：

```bat
.venv\Scripts\python.exe scripts\import_bundle.py data\inbox\your-bundle.json
```

macOS / Linux：

```bash
.venv/bin/python scripts/import_bundle.py data/inbox/your-bundle.json
```

### 只校验不入库

`import_bundle.py` 会顺带入库。只想检查格式时，用对应环境的解释器执行：

```bash
python -c "import json,sys; sys.path.insert(0,'apps/api'); from app.services.bundle_import import validate_bundle; print(validate_bundle(json.load(open('data/inbox/your-bundle.json',encoding='utf-8'))))"
```

（把开头的 `python` 换成上面「免安装包」或「源码仓库」里那个解释器路径。）

## 标准工作流

```
1. 用户说：「拆解 xxx.pdf（一年级数学教辅）」
2. 确认元信息：role(课本/试卷/其它) subject grade semester publisher edition_year title
   ——不确定就问用户或从封面页识别
3. PDF → 页图 → 逐页识别 → 生成 bundle JSON 到 data/inbox/<名字>.json
4. 自我校验：jsonschema 校验 + 抽查 3 道题的答案正确性
5. 投递完成，告诉用户：「已投递到 data/inbox/，打开网页在资料库页点导入，
   或运行 scripts/import_bundle.py data/inbox/<名字>.json（解释器按环境选）」
6. 导入后所有题目处于待审核状态，提示用户在网页「待审核」页确认
```

有 docx 电子原稿时不要走视觉识别：`scripts/docx_to_bundle.py` 直读 OMML，
公式无损，见 `docs/Word拆解指南.md`。

## 常见坑

- **编码**：所有文件读写显式 `encoding="utf-8"`。Windows 默认不是 UTF-8，
  不写这一条会读到乱码，而报错信息看起来像 schema 不匹配。
- **路径**：包所在目录可能含中文与空格，命令行里要加引号。
- **同名知识点**：`比大小（＞＜＝）` ≠ `比大小`。复制纲里的原字符串，不要手打。
- **口算题去重**：同题干不同考点是两道题（哈希含知识点）；完全相同才是重复。
- **一图多题**：大题里的每个小题拆成独立 question，用 `source_page` 标注如 `三、1`。
- **unit_hint 优先**：教辅目录和课本目录不完全对齐时，以你能确认的对应关系给 unit_hint。
- **纲必须先存在**：没有纲时导入的题会全部落到「待对纲」，组卷时抽不出来。
  遇到这种情况先做任务 A。
- **`additionalProperties: false`**：schema 不接受多余字段。拼错的字段名
  （如 `knowledge_pionts`）会让整包被拒，而不是被静默忽略——看到「整包被拒」
  先回去核对字段名拼写。
- **「多项」不等于多选大题**：数学正文里「多项式因式分解」「二项展开」都含
  这两个字。判多选要用完整短语（「有多项符合题目要求」「全部选对」），
  不能看到「多项」就判。
- **表格里的图要单独收**：`stem_html` 里只放 `[图]` 占位是不够的，
  图片路径必须同时进 `images` 数组，否则前端拿不到图。
- **答案区与真题区题号会重复**：一份文档常把「原卷 + 答案 + 解析」拼在一起，
  题号重复好几轮。按题号回填前必须先截断到答案区之前，否则答案残片会覆盖真题。

## 如果你同时要改本项目源码

源码里**不写注释**（`#`、`//`、`/* */`、`<!-- -->`、`rem` 一律不出现），
只保留 docstring、shebang 与 `# noqa` / `# type:` 这类工具指令。
说明写进 `docs/`。详见仓库根 `AGENTS.md` 的「代码注释约定」。

改后端后跑 `pytest apps/api/tests -q`；改前端后跑 `cd apps/web && pnpm build`
（必须 pnpm 9）。测试里有一批**文本契约**测试：它们读源码文件、断言某个写法
存在或不存在，守着「别又把某个坑加回来」。看到它们拦人，先读测试的 docstring。
