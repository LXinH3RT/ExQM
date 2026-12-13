# 从 Word 文档（docx）拆解题目

适用于**有电子原稿**的试卷/教辅。docx 里的公式是 OMML（Word 公式对象），
可以无损转成 LaTeX，质量远好于截图识别。扫描 PDF 请走视觉识别路线
（见 [Agent拆解指南](Agent拆解指南.md)）。

## 为什么直接用 docx，而不是转 PDF 再识别

| 路线 | 公式质量 | 图片 | 结论 |
|---|---|---|---|
| docx → 直读 `word/document.xml` 的 OMML | 结构精确，实测一次映射 124/124 全对 | 原图可直接取出 | **首选** |
| docx → docx-preview → MathML → LaTeX | 两次有损转换 | 需另取 | 不采用 |
| docx → PDF → 文字层抽取 | 公式全部丢失，只剩字符 | 需裁剪 | 仅在无 docx 时用 |
| 扫描件 → 视觉识别 | 结果不确定，重导必须转人工 | 整页图 | 兜底 |

关键结论：**不要走 docx-preview → MathML → LaTeX**。`docx-preview` 确实把
`m:oMath` 解析成 MathML，但那是两次有损转换；直接读 `m:oMath` 做一次映射即可。

## 三步流程

```bash
# 1) 机械转换：docx -> bundle（题干、公式、选项、题图、表格）
.venv/Scripts/python scripts/docx_to_bundle.py 卷子.docx data/inbox/bundle.json meta.json

# 1') 同样的一步，输入是 .doc（Word 97-2003）
.venv/Scripts/python scripts/doc_to_bundle.py 卷子.doc data/inbox/bundle.json meta.json

# 1'') 可选：若手上有同一份卷子的 PDF，附上原卷整页图（审核时可对照原卷）
.venv/Scripts/python scripts/attach_pages.py data/inbox/bundle.json 卷子.pdf

# 2) 教学标注：按题号补知识点与单元（这一步必须由人/Agent 判断）
.venv/Scripts/python scripts/annotate_bundle.py data/inbox/bundle.json data/inbox/kmap.json

# 3) 校验并入库
.venv/Scripts/python scripts/import_bundle.py data/inbox/bundle.json
```

第 1 步会**自动检测本机有没有 RevSheaf**：装了就先把 `.doc` 转成 `.docx`、
把 MathType 公式换成原生公式、并转出一份 PDF（顺手把原卷整页图也附上），
然后再拆；没装就完全按原来的方式做，不需要额外参数。
详见下面的「用 RevSheaf 做前处理」。装了它，第 1'' 步就不用手动跑了。

macOS / Linux 上把 `.venv/Scripts/python` 换成 `.venv/bin/python`。
免安装包里换成 `python\python.exe`（Windows）或 `python/bin/python3`（macOS）——
判据是目录里有没有 `python/` 子目录。

`meta.json` 只需给册元信息：

```json
{ "title": "某校八年级上学期期中数学试卷", "subject": "数学", "grade": 8,
  "semester": "上册", "publisher": "示例版", "edition_year": 2025, "role": "paper" }
```

`role` 只有三档：`textbook`（课本，即「纲」）/ `paper`（试卷）/ `misc`（其它）。
旧写法 `paper_set`、`self_made` 会被视同 `paper`，`workbook`、`lecture` 视同 `misc`。

`kmap.json` 按题号给知识点，键是卷面题号字符串：

```json
{ "3": { "knowledge_points": ["全等三角形的性质"], "unit_hint": { "seq": 14 } } }
```

## 第 1 步做了什么

- 解析 `word/document.xml`，按文档顺序抽取文字、公式、内嵌图片；
- **公式有三种形态，都支持**：
  - Word 自带公式（`m:oMath`）→ 转 `$...$` 内联 LaTeX；
  - 老版 MathType（OLE 对象）→ 从 Word 预存的预览图渲染成 PNG，
    以 `[图]` 占位（详见下节）；
  - 纯图片（题干截图）→ 同样 `[图]` 占位；
- 图片落到 `<bundle名>_assets/`；
- 按题号切题（题号后必须跟 `．、` 等分隔符，否则标题里的年份会被误认成题号）；
- 把 `A．… B．…` 拆进 `options` 数组（支持 `A．3B．5` 这类短选项）；
- 判定 `content_format`：有公式为 `omml`，否则 `text`。**带插图不等于 OCR**——
  文字来自文字层时标成 `ocr` 会让每次重导都被强制转人工。

## MathType（OLE）公式怎么处理

这类文档很常见：实测一个试卷库里 537 个含公式的 docx，公式对象上万，
ProgID 为 `Equation.DSMT4` / `Equation.KSEE3` / `Equation.3`。它们不是 OMML，
早先的转换器会**静默丢掉全部公式**——一份 187 个公式的试卷产出 0 个公式，
`content_format` 还标着 `text`，没有任何报错。

现在的做法：**读公式本体（MTEF），转 LaTeX。**

公式以 OLE 复合文档存在，里面有个 `Equation Native` 流，内容是
MTEF（MathType 的公式格式）。它是纯字节，任何平台都能读，解出来是
语义（一个分数、一个上标），交给 KaTeX 排版。

实测 193236 个真实公式：**产出 LaTeX 97%**（v3 99%、v5 97%），单条 0.93 ms。

### MTEF 有几种结构会「静默丢内容」

这类缺陷的共同点是**不报错、不占位**，导出的公式看起来完整，但少了一截。
只有拿真实文档逐条比对才能发现。1.1.7 修掉三处：

| 现象 | 实测 | 根因 |
|---|---|---|
| 分式分母丢失 | `\frac{\sqrt{15}}{3}` 解成 `\frac{\sqrt{15}3}` | v3 分式只有一个槽时，分母藏在同一槽内的末尾兄弟 `line` 里 |
| 上标变下标 | `cos^{2}x` 解成 `cos_{2}` | v3 的 `variation` 是 **0=上标、1=下标**，原映射写反 |
| 根号吞掉后续内容 | `f(x)=\sqrt{3}\sin x+2\sin^{2}\frac{x}{2}` 只剩 `f(x)=\sqrt{3}` | 模板把槽位之后的兄弟记录也收进子树，渲染时只取槽位 |

修法是统一的：**模板只应渲染自己的槽位，槽位之外的子节点原样接回输出末尾**
（`mtef._script_tail()`）。分式、根号、上下标三处都要接。

另有一处独立缺陷：`\infty` 曾被拆成 `\in fty`、`\int` 变成 `\in t`。
原因是用「长度倒序 + 前瞻」一条正则补空格，完整命令匹配完没有后续字母，
前瞻失败后回退到更短命令。现在改成逐个命令前缀匹配，完整命令优先。

这三类都有回归测试钉住（`apps/api/tests/test_mtef_templates.py`），
用的是手写 MTEF 字节，不依赖任何试卷原文。

### 与 RevSheaf 的 MTEF 实现对比

参考实现 `D:\revsheaf` 是另一套独立写的 MTEF 解析器。用同一份 164 个公式的
文档对照，两边覆盖率相同（都 164 条），修完上述三处后内容也一致，
只剩排版风格差异（`\mathrm{sin}` 与 `sin`、`\left|` 与 `|`），
两种写法 KaTeX 都能正确渲染。

判断「谁的输出对」时，**不要以其中一方为准**：两份实现都可能错。
可靠的判据是流里的原始字符——`strings` 能读出的符号必须出现在 LaTeX 里。

### 为什么不用 Word 存的那张预览图

每个公式旁边，Word 会存一张 WMF 矢量预览图。渲染它最省事，但**只有 Windows
能正确渲染**：

| 方案 | 结果 |
|---|---|
| Windows GDI（ctypes） | 正确，2646/2646 |
| Pillow | 部分字符重叠，617/2209 样本错乱 |
| libwmf（macOS 可装） | **静默丢可伸缩括号** |

libwmf 那条最危险：它把 `sin(π/6−2α)` 画成 `sin π/6−2α`，括号没了，
数学意义完全变了，而且不报任何错。原因是 MathType 用 Symbol 字体的私有码位
`0xE6-0xE8` / `0xF6-0xF8` 绘制大括号，libwmf 不认这些码位。

所以 WMF 渲染只作为兜底，只在 Windows 上生效。

### 平台差异（实测）

| | Windows | macOS / Linux |
|---|---|---|
| 题目结构、题号、选项、普通题图 | 完全一致 | 完全一致 |
| MTEF 能解出的公式（98%） | LaTeX | LaTeX（**完全相同**） |
| MTEF 解不出的公式（2%） | 渲染 WMF 成图 | 标注 `〔公式待补〕` |

实测同一批试卷：题数完全一致；题干差异只剩那 2% 的公式。
**macOS 可以独立完成整套流程。**

### 判不可信时的处理

MTEF 解析不出来的，一律写 `〔公式待补〕` 并让题目进待审核页，
**不放行可疑结果**。

理由：对考试题来说，错公式比缺公式危险得多。用户扫一眼看到有内容就过了，
组卷印出来才发现错。实测有公式记录流偏移一个字节，能解出结构完整、
毫无报错的结果，含义却完全不同（`P(√3/2, 1/2)` 解成
`P(\frac{\sqrt{3}2}{}())`）。守卫判据见 `scripts/mtef.py` 的 `_looks_valid`。

`.doc`（Word 97-2003）现在走同一条链路，只是读取层不同：正文来自 FIB +
Piece Table，题号来自 PAPX 的 `ilfo` 分组，公式来自多个 `Equation Native` 流，
题图来自 `sprmCPicLocation` → CHPX → PICF → Blip。读出来之后的切题、拆选项、
判题型、图片落盘与 `.docx` **共用 `scripts/word_common.py`**，行为一致。

```bash
.venv/Scripts/python scripts/doc_to_bundle.py 卷子.doc data/inbox/bundle.json meta.json
```

`.doc` 有一处与 `.docx` 不同，值得记住：**题号不在文件里**。
667 份实测文档中 0 份带字面题号，`PlfLst` 的 `lvlText` 数组恒为空
（题号是 Word 显示时按列表定义生成的），所以 `.docx` 那套「渲染编号模板」
在这里无解。真正可用的是 `ilfo` 分组——同一 `ilfo` 的段落属于同一列表，
组内出现顺序就是序号，且这些组恰好对应卷面结构（大题标题组 / 题目组 /
选项组）。实测 667/667 可读，合计切出 17,375 题。

两条共存读法的判据写在 [.doc 正文解析](doc正文解析方案.md)，实测数据同见该文。

**公式配对有一条硬守卫**：域数与流数相等才按顺序对应，不等则**整份文档的公式
全部写占位符**。实测 628/667 份对齐、35 份降级。不这么做就会错位——多出的流
散在中间（实测一份 478 域 / 484 流，多出的 6 个分布在第 12、22、31… 位），
错位一处后面全部右移，解出的 LaTeX 结构合法但含义完全不对且不报错。

第 1 步产出的知识点是占位值 `待标注`，这是有意为之：题型和考点属于教学判断，
机械转换器不猜。未标注的题入库后判为 `suspect`，落到待审核页，不会静默混进组卷池。

## 第 2 步为什么单独存在

知识点必须与教材纲里的名字**逐字一致**，否则对纲校验会判为「疑似超纲」。
把这一步拆成独立脚本，是为了让标注结果可复核、可重跑、可 diff，
而不是埋在转换器里靠启发式猜测。

## 第 3 步之前可以先只校验

只想确认格式对不对、先不入库：

```bash
.venv/Scripts/python -c "import json,sys; sys.path.insert(0,'apps/api'); \
from app.services.bundle_import import validate_bundle; \
print(validate_bundle(json.load(open('data/inbox/bundle.json',encoding='utf-8'))))"
```

## 常见坑

- **题图全丢**：`document.xml.rels` 的 `Target` 是相对 `word/` 的，必须补前缀成
  `word/media/image1.png`，否则 `zipfile.read()` 抛 KeyError 后静默跳过。
- **题号错乱**：`2026-2027学年…` 这类标题行不能当题号；判据是数字后必须跟分隔符。
- **选项粘连**：`A．3B．5C．9D．15` 的字母前面紧贴数字，不能用「前一字符不是字母数字」界定，
  要先收集全部候选字母位置，再要求 A→B→C→D 严格递增有序。
- **公式打印不出**：见 [本地部署](本地部署.md) 中关于打印视图内联 KaTeX 的说明。
- **向量箭头丢失**：Word 把向量存成 `m:acc`（重音元素），其 `m:chr` 用的是
  **`U+20D7`**（组合用右箭头）而不是 `→`（`U+2192`，普通箭头符号）。转换器
  原先只映射后者，于是所有向量公式都抛「不支持」，纯文字链路上表现为公式
  消失、开了视觉识别的环境则退化成识别。1.1.8 起 `U+20D7` 与变体 `U+20D1`
  都能转成 `\vec`。**判断依据**：若某份卷子只有带箭头的公式转不出来，
  其余公式都正常，就是这个原因，不必怀疑文件损坏。
- **RevSheaf 前处理不产生 PDF**：`pdf_export` 偶尔会「静默空转」——
  返回 `done=0`、目录为空、耗时一两百米秒，引擎侧没有任何错误信息。
  现在会自动重试一次（实测第二次就正常产出）。若两次都没产出，
  日志里会写「转 PDF 两次都没有产出（原卷图会缺失）」，此时原卷图缺失
  是预期结果，不影响题目拆解。
- **MathType 公式**：老版 MathType 是 OLE 对象而非 OMML，现在已支持（见上文）。
  若在 macOS 上处理并看到 `〔公式待补〕`，是平台限制，不是文件坏了——
  换到 Windows 上重跑，或在待审核页手工补。
- **`._` 开头的文件**：那是 macOS 的 AppleDouble 元数据文件（文件头 `00 05 16 07`），
  不是 Word 文档。批量处理前要排除，否则会报错或产出空文档。
- **Windows 编码**：所有文件读写显式 `encoding="utf-8"`。控制台打印
  中文可能因 GBK 报 `UnicodeEncodeError`，把结果写文件而不是打屏。
- **表格看着有、其实没有**：1.1.6 之前的版本只遍历段落，`w:tbl` 整块跳过，
  带表格的解答题（列联表、临界值表）会只剩题干文字。现在表格按行列还原成
  HTML 并留在原位置，格内公式与图片都在。若遇到旧版本拆出的库，
  需要重新拆解——表格数据本来就没进库，补不回来。

## 对照原卷

审核题目时想核对「原卷上这题长什么样」，可以在待审核页点「对照原卷」，
按题号翻到对应页面。这需要拆解时附上 PDF：

```bash
.venv/Scripts/python scripts/attach_pages.py data/inbox/bundle.json 卷子.pdf
```

它把 PDF 逐页渲染成图，写进 `bundle.json` 同级的 `<bundle>.pages/` 目录，
并在 `bundle` 的 `book.pages` 里登记页码。导入时会复制进题库的
`library/pages/`，删书时一并清理。

几点须知：

- **先拆题、后附图都能用**。顺序无关，只要 `attach_pages.py` 跑在导入之前。
- **不是一页 PDF 就一定等于一页卷面**。有些试卷把 3 页卷面并排印在一张纸上，
  脚本会按版面切开；分不清时**不切**，给出一张整页大图。
  宁可图大一点，也不给拼错的碎片——切错了你会以为自己在看一页，其实是一页半。
- **本仓库自己不做 docx → PDF**。若机器上装了 RevSheaf（见下节），
  可以用它转出 PDF，再走上面同一条附加流程。没装就只能 PDF 来源才有原卷图。
- 体积约每页 170 KB（150dpi）。整份卷子按 6 页算约 1 MB。
  觉得大可以加 `--dpi 120`，实测单页降到约 125 KB。

## 用 RevSheaf 做前处理（可选）

RevSheaf 是另一套桌面工具，自带完整的 LibreOffice 引擎与 Python 运行时，
可以命令行调用，不需要开它的界面。

**装了就自动用，没装就完全不动。** `docx_to_bundle.py` 与 `doc_to_bundle.py`
在开拆之前会检测一次，检测到就先把文档处理干净再拆；检测不到就走原来的路，
行为与以前一模一样。不需要任何参数或开关。

### 它替我们做三件事

| 步骤 | 什么时候做 | 为什么有益 |
|---|---|---|
| `.doc` → `.docx` | 输入不是 docx 时 | 之后走成熟的 docx 链路，切题与公式都比自写 CFB 解析稳 |
| OLE 公式 → OMML | 输入是 docx 且含 MathType 公式时 | 由 `omml2latex` 转 LaTeX，比反推 MTEF 稳 |
| `.docx` → PDF | 总是尝试 | **这是本仓库自己做不到的**：有了 PDF 就能出原卷整页图 |

第三步还带来一个实际好处：`.docx` 来源的卷子从此也有「对照原卷」了，
此前只有 PDF 来源才有。整页图会自动写进 bundle 的 `pages`。

### 怎么确认本机有没有被检测到

```bash
.venv/Scripts/python scripts/revsheaf_prep.py
```

有输出「检测到 RevSheaf（路径）」就是会被用上；输出「未检测到」就走原流程。

也可以实跑一份文件看效果：

```bash
.venv/Scripts/python scripts/revsheaf_prep.py 卷子.doc
```

### 想临时关掉

设环境变量 `REVSHEAF_HOME` 指向一个空目录即可。**它一旦设置就只认它**，
不会再去扫别处——否则你以为关掉了、实际仍被别处的安装命中。

### 一条不能省的检查：转坏的公式要逐条标出来

RevSheaf 的 OLE→OMML 在个别公式结构上会转坏。同一份 164 个公式的文档里，
162 条正常，2 条产出了这种东西：

```
正常：|\frac{BC}{AC}|                                    ← 本项目 MTEF 路径（丢箭头但结构对）
损坏：|\frac{\overset{}{}}{}\right.rrow\}BC\}\overset{\to}{AC}|   ← RevSheaf 转出
```

`\rightarrow` 被截成字面 `rrow`、`\overset` 变空、花括号失衡——读不出原意。

> **两类问题已经修好，实测一份 1088 条公式的试卷从 39 条待补降到 0 条。**
>
> 1. **向量箭头**。MathType 的 `\overrightarrow{AB}` 会被转成两段纯文本
>    （后者带 `m:nor` 标记），两段的顺序并不固定，所以残缺形态有两种：
>
>    ```
>    aoverrightarrow            ← 操作数在前
>    overrightarrowa            ← 命令名在前（多见于 |…| 里）
>    ```
>
>    两种现在都会还原成 `\overrightarrow{a}`。若只有一种能修，题面里就会
>    留下 `$\left|overrightarrowa\right|$` 这种读不出原意的东西。
> 2. **`\left\{` 与 `\right\}` 数量不等**。Word 的定界符对象会输出
>    `\left\{...\right.` 这种形态（右侧不显示），方程组几乎都是这个形状。
>    早期判据要求两者数量相等，把这 7 条合法公式全判成损坏。
>
> 若你在旧版本拆出的库里见到 `aoverrightarrow` 这类字面文字，重新拆一次即可。

**处理方式是「逐条标记」，不是「整份放弃」。** 坏掉的那几条就地写成
`〔公式待补〕`，其余公式照常转换。理由很直接：一份卷子坏 2 条就把另外
162 条的好处一起丢掉，是拿大头换小头；用户真正的诉求只是「别让我拿到错公式」。

开到「待审核 → 公式待补」就能看到这些题，每处点「编辑」替换掉即可。
同一道题里其他公式都是好的，只补那一处，不必整题重拆。

实测第 12 题就是这样：

```
$\overset{\to }{OA}-3\overset{\to }{OB}+2\overset{\to }{OC}=0$   ← 正常转换，保留
则〔公式待补〕等于                                                ← 只有这一处坏了
```

### 前处理不会改动你的原始文件

`formula_convert` 是**就地写回**输入文件的，且 `target="omml"` 分支
不创建任何备份。所以 ExQM 会先把文件复制到工作目录再交给 RevSheaf，
原件的哈希在整条链路跑完后完全不变——实测 1087 个 OLE 公式的试卷，
处理前后原件都是 `35e86d04…`、OLE 对象数都是 1087。

工作目录里留下的 `*-work.docx` 是转换产物，可以随时删除。

判据在 `revsheaf_prep._is_damaged()`，落在最终 LaTeX 上，共三类：

| 判据 | 抓什么 |
|---|---|
| `rrow` | `\rightarrow` 被截断后的残缺品 |
| 空 `\overset{}{}` | 向量箭头丢失后留下的空壳 |
| 花括号不配对 | 该配的没配上（见下） |

**第三条曾经写错。** 最早用的是裸 `\}` 正则，但 `\left\{...\right\}` 的
收尾本身就含 `\}`，合法公式会被判成损坏——用户照原卷去补一个本来就
正确的公式，白做一遍。

现在改成「配对检查」：`\left\{` 与 `\right\}` 数量要相等，剩下的裸
花括号也要配对。注意 `\left\{` 里的 `\{` 会被数量统计算进去，
所以要先减掉再比。

这条不是假想的输入：Word 的定界符对象（`m:d`，括号字符为花括号）
会被转换器输出成 `\left\{\right}x\right\}` 这种形态，实测可复现。
而手写 `\{x|x>0\}` 通常被 Word 存成普通字符，不生成该结构——
所以扫 12 份真实文档一条都没碰到，这类误判只在用了定界符对象的卷子上发作。

替换只改损坏的那几块字节，不整包重写 XML——往返序列化会把
`mc:Ignorable` 之类的扩展前缀改掉，Word 可能报「文件已损坏」。

### 调用细节

**入口**（Windows）：

```bat
D:\revsheaf\runtime\python.exe D:\revsheaf\runtime\backend\main.py <命令> <JSON参数>
```

macOS 是同一个后端，路径换成
`/Applications/RevSheaf.app/Contents/Resources/runtime/bin/python3`
与 `.../runtime/backend/main.py`。

**三条命令与实测耗时**：

| 命令 | 用途 | Windows | macOS |
|---|---|---|---|
| `document_convert` | doc → docx | 1.1 s | 1.5 s |
| `formula_convert` | ole → omml（164 条） | 0.5 s | 0.4 s |
| `pdf_export` | docx → PDF（8 页） | 2.2 s | 0.7 s |

**两端跑完整拆解链路，结果一致**（同一份试卷）：

| 项目 | Windows | macOS |
|---|---|---|
| 拆出题目 | 24 道 | 24 道 |
| OLE → OMML | 164 处，2 处标记待补 | 164 处，2 处标记待补 |
| 原卷图 | 15 页 | 15 页 |
| 损坏残留 | 0 | 0 |

两个平台的 LibreOffice 引擎排版略有差异（字体与行距），公式结构与题目内容相同。

几个坑（都踩过）：

- **`.doc` 出 PDF 要用 `pdf_export`**，`document_convert` 的目标格式表里没有
  `pdf`，会返回 `bad_target`。
- **`formula_convert` 遇到 `.doc` 会直接报错**，提示先转格式。这是有意的：
  二进制 `.doc` 没有 zip 层可改。
- **别用 `sips` 判断 PDF 有没有内容**。macOS 的 `sips` 转这份 PDF 会输出全白图，
  看着像转换失败，实际 `qlmanage`/`pdfium` 读都正常。
- **别用 `file` 数页数**。它报 7 页而实际 8 页。准确读页数用 `pdfium`。
- **RevSheaf 会在工作目录里建临时目录**（`revsheaf-layout-*`）。本机系统临时
  目录不可写时它会退到当前目录，所以调用时把工作目录设到素材旁边，
  别让中间产物落进代码库。

## 自检

```bash
.venv/Scripts/python -m pytest apps/api/tests -q
node scripts/omml2latex_selftest.mjs
```

`tests/test_docx_to_bundle.py` 覆盖上面每一个坑：它自己生成最小 docx，
不依赖任何版权素材，因此可以在公开仓库里长期作为护栏。

`scripts/omml2latex_selftest.mjs` 是 OMML → LaTeX 转换器的纯 Node 自检
（57 项，不需要浏览器与 Python）：畸形 XML、缺子元素、上下标、根式、
带注释与 CDATA 的片段、同名元素冲突、两次结果一致性等。改转换规则后先跑它。
