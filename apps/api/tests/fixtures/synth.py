"""测试用**合成**夹具：虚构教材纲与虚构题目。

## 这里不得出现任何真实教材 / 教辅 / 试卷内容

早先 `seed/` 与 `tests/fixtures/primary/` 里放的是一整套真实教材纲和自编卷
题目（真实出版社、章节名、页码、知识点，以及九十道真题）。它们随代码分发、
也进过 git 与发布包，等于把受版权保护的教学内容连同用户端的分发渠道
一起带出去了。现在改为**运行时合成**：

- 教材名一律 `示例教材·…`，出版社 `示例版`，单元名 `示例第 N 章`；
- 知识点一律 `示例知识点-N-M` 这样的占位名；
- 题干一律 `示例题干 …`，答案一律数字或 `示例答案`。

合成数据只服务于测试，不承担任何教学语义。它的价值在于**结构**：
章号连续、知识点唯一、题型四类、内容去重可复现。

## 为什么不用硬编码常量而用函数

测试要断言「共 N 条来源、M 道题」这类数量时，如果数量写死在测试里，
一改夹具就要同步改断言，两处迟早不一致。这里由生成器**决定**数量，
测试从生成器读回来比对——数量变化时两边一起变，断言的含义不变。

## 这条约束有自动守卫

CI 的「内容守卫」job 会对本文件全文搜索常见教材出版社名。所以**连注释里
也不要出现那些词**——包括解释历史原因的时候。改成本文件里的任何写法
都要过那条检查。
"""
from __future__ import annotations

import json
from pathlib import Path

# 初中示例教材的册次划分：章号跨学期连续，1~30。
# 这条连续性是对纲校验的前提：断号会让某一学期的题全部落到 pending。
JUNIOR_MATH_VOLUMES: tuple[tuple[int, str, int, int], ...] = (
    (7, "上册", 1, 6),
    (7, "下册", 7, 12),
    (8, "上册", 13, 18),
    (8, "下册", 19, 24),
    (9, "上册", 25, 30),
)

# 每章的知识点条数。刻意取不同值，避免「所有章都一样」掩盖按单元统计的错。
_KP_PER_UNIT = 3

# 数学示例卷的构成。**数量在这里定义，测试从这里读**——
# 测试里不写死数字，夹具增减时两边一起变。
MATH_FILL_COUNT = 10        # 单元 1 的填空题
MATH_SOLVE_UNIT1_COUNT = 4  # 单元 1 的解答题（让按单元组卷能抽到两类）
MATH_SOLVE_UNIT3_COUNT = 3  # 单元 3 的解答题
MATH_EXTENSION_COUNT = 3    # 提优题
MATH_DUP_COUNT = 2          # 同一道题的重复出现次数（用于内容去重）
MATH_SOURCE_TOTAL = (MATH_FILL_COUNT + MATH_DUP_COUNT
                     + MATH_SOLVE_UNIT1_COUNT + MATH_SOLVE_UNIT3_COUNT
                     + MATH_EXTENSION_COUNT)
# 去重后的题目数：重复出现的那 N 条只算一道题
MATH_QUESTION_TOTAL = MATH_SOURCE_TOTAL - (MATH_DUP_COUNT - 1)

CHINESE_MULTI_COUNT = 6     # 语文卷的单选题
CHINESE_FILL_COUNT = 10     # 语文卷的填空题
CHINESE_TOTAL = CHINESE_MULTI_COUNT + CHINESE_FILL_COUNT


def _book(role: str, subject: str, grade: int, semester: str,
          title: str, description: str) -> dict:
    return {
        "role": role,
        "subject": subject,
        "grade": grade,
        "semester": semester,
        "publisher": "示例版",
        "edition_year": 2099,
        "title": title,
        "source_file": f"{title}.pdf",
        "description": description,
    }


def _unit(seq: int, name: str, kps: list[str]) -> dict:
    return {
        "seq": seq,
        "name": name,
        "description": f"示例第 {seq} 章",
        "knowledge_points": kps,
        "lessons": [
            {"seq": i + 1, "name": f"{name}·课时{i + 1}", "pages": f"{seq}{i + 1}"}
            for i in range(2)
        ],
    }


def junior_math_catalogs() -> list[dict]:
    """5 册初中示例教材纲，章号 1~30 跨册连续。"""
    out: list[dict] = []
    for grade, semester, start, end in JUNIOR_MATH_VOLUMES:
        title = f"示例教材·数学{grade}年级{semester}"
        units = []
        for seq in range(start, end + 1):
            kps = [f"示例知识点-{seq}-{i + 1}" for i in range(_KP_PER_UNIT)]
            units.append(_unit(seq, f"示例第{seq}章", kps))
        out.append({
            "schema_version": 1,
            "book": _book("textbook", "数学", grade, semester, title,
                          "合成夹具：章号连续、知识点唯一，仅用于测试。"),
            "units": units,
        })
    return out


# 小学示例纲的单元定义：(seq, 知识点名列表)
# 数学册里刻意让单元 1 与单元 2 共享一个知识点，用来覆盖
# 「同名知识点以先出现的单元为准」这条 setdefault 行为。
PRIMARY_MATH_UNITS: tuple[tuple[int, list[str]], ...] = (
    (1, ["示例知识点-口算", "示例知识点-数物对应", "示例知识点-比大小"]),
    (2, ["示例知识点-数物对应", "示例知识点-分与合"]),
    (3, ["示例知识点-图形识别", "示例知识点-分类整理"]),
    (4, ["示例知识点-十一到二十", "示例知识点-数序比较"]),
    (5, ["示例知识点-进位加法"]),
)

PRIMARY_CHINESE_UNITS: tuple[tuple[int, list[str]], ...] = (
    (1, ["示例知识点-识字一", "示例知识点-笔画"]),
    (2, ["示例知识点-拼音声母", "示例知识点-拼音韵母"]),
    (3, ["示例知识点-课文朗读"]),
    (4, ["示例知识点-古诗背诵"]),
)


def primary_math_catalog() -> dict:
    title = "示例教材·数学一年级上册"
    return {
        "schema_version": 1,
        "book": _book("textbook", "数学", 1, "上册", title,
                      "合成夹具：跨学段共库用，仅用于测试。"),
        "units": [_unit(seq, f"示例第{seq}单元", kps)
                  for seq, kps in PRIMARY_MATH_UNITS],
    }


def primary_chinese_catalog() -> dict:
    title = "示例教材·语文一年级上册"
    return {
        "schema_version": 1,
        "book": _book("textbook", "语文", 1, "上册", title,
                      "合成夹具：跨学科共库用，仅用于测试。"),
        "units": [_unit(seq, f"示例第{seq}单元", kps)
                  for seq, kps in PRIMARY_CHINESE_UNITS],
    }


PRIMARY_MATH_TITLE = "示例教材·数学一年级上册"
PRIMARY_CHINESE_TITLE = "示例教材·语文一年级上册"


def _q(stem: str, answer: str, q_type: str, kps: list[str], **kw) -> dict:
    item = {
        "stem": stem,
        "answer": answer,
        "q_type": q_type,
        "difficulty": 2,
        "knowledge_points": kps,
        "status": "confirmed",
    }
    item.update(kw)
    return item


def primary_math_paper() -> dict:
    """小学数学示例卷。

    刻意安排三件事，用来覆盖三条容易出错的逻辑：

    1. **内容重复**：`示例题干 重复` 出现两次（两次来源），按内容哈希
       合并为一道题、保留两条来源。这正是 `_source_count > _question_count`
       的情形，测试靠它验证「题号属于出现，不属于题目」。
    2. **提优题**：3 道显式 `scope_status=extension`，用来验证分布统计与
       「勾了提优才入池」的分支。
    3. **单元 1 同时有填空题和解答题**：组卷测试按单元 1 下单并要求两类
       都能抽到。早先所有解答题都在单元 3，于是「按单元组卷」那条断言
       只能抽到填空题，看起来像组卷坏了。
    """
    kp_unit1 = PRIMARY_MATH_UNITS[0][1]
    kp_unit2 = PRIMARY_MATH_UNITS[1][1]
    kp_unit3 = PRIMARY_MATH_UNITS[2][1]

    填空: list[dict] = []
    for i in range(1, MATH_FILL_COUNT + 1):
        # 每道题的题干唯一，避免被内容去重合并掉
        填空.append(_q(
            f"示例题干 填空-{i}：（　）",
            str(i),
            "填空题",
            [kp_unit1[0]],
            source_page=f"一、{i}",
            raw_q_type="口算",
        ))

    # 有意重复的一道：同一题干、同一知识点，出现两次 → 合并成一个题两条来源
    dup = _q("示例题干 重复：（　）", "0", "填空题", [kp_unit2[0]],
             source_page="二、1")
    dup_again = dict(dup, source_page="二、2")

    # 单元 1 的解答题：让「按单元组卷」能同时抽到两类
    解答1: list[dict] = []
    for i in range(1, MATH_SOLVE_UNIT1_COUNT + 1):
        解答1.append(_q(
            f"示例题干 解答一-{i}：请写出过程。",
            f"示例答案 一{i}",
            "解答题",
            [kp_unit1[1]],
            difficulty=3,
            source_page=f"三、{i}",
        ))

    # 单元 3 的解答题
    解答3: list[dict] = []
    for i in range(1, MATH_SOLVE_UNIT3_COUNT + 1):
        解答3.append(_q(
            f"示例题干 解答三-{i}：请写出过程。",
            f"示例答案 三{i}",
            "解答题",
            [kp_unit3[0]],
            difficulty=3,
            source_page=f"四、{i}",
        ))

    提优: list[dict] = []
    for i in range(1, MATH_EXTENSION_COUNT + 1):
        提优.append(_q(
            f"示例题干 提优-{i}：超出本册范围的一点拓展。",
            f"示例答案 提优{i}",
            "解答题",
            [kp_unit3[-1]],
            difficulty=4,
            scope_status="extension",
            scope_reason="示例提优，仅用于测试",
            source_page=f"五、{i}",
        ))

    questions = 填空 + [dup, dup_again] + 解答1 + 解答3 + 提优
    return {
        "schema_version": 1,
        "book": _book("self_made", "数学", 1, "上册", "示例卷·数学一年级上",
                      "合成夹具：仅用于测试。"),
        "source_textbook_title": PRIMARY_MATH_TITLE,
        "questions": questions,
    }


def primary_chinese_paper() -> dict:
    """小学语文示例卷：单选 + 填空。"""
    kp1 = PRIMARY_CHINESE_UNITS[0][1]
    kp2 = PRIMARY_CHINESE_UNITS[1][1]

    singles = [
        _q(f"示例题干 选择-{i}：请选一个。", "A", "单选题",
           [kp1[0]], options=["A、示例选项一", "B、示例选项二", "C、示例选项三"],
           source_page=f"一、{i}")
        for i in range(1, CHINESE_MULTI_COUNT + 1)
    ]
    fills = [
        _q(f"示例题干 填写-{i}：（　）", f"示例答案 {i}", "填空题",
           [kp2[0]], source_page=f"二、{i}")
        for i in range(1, CHINESE_FILL_COUNT + 1)
    ]
    return {
        "schema_version": 1,
        "book": _book("self_made", "语文", 1, "上册", "示例卷·语文一年级上",
                      "合成夹具：仅用于测试。"),
        "source_textbook_title": PRIMARY_CHINESE_TITLE,
        "questions": singles + fills,
    }


def all_catalogs() -> list[dict]:
    return junior_math_catalogs() + [primary_math_catalog(),
                                     primary_chinese_catalog()]


def all_papers() -> list[dict]:
    return [primary_math_paper(), primary_chinese_paper()]


def all_bundles() -> list[dict]:
    return all_catalogs() + all_papers()


def write_all(dest: Path) -> list[Path]:
    """把全部合成 bundle 写成文件，返回路径列表。

    写成文件而不是只在内存里传 dict，是因为被测代码里有「按 bundle 所在
    目录解析题图相对路径」的分支（`import_bundle_file`）。留在内存里那条
    分支就永远走不到。
    """
    dest.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for i, bundle in enumerate(all_bundles(), start=1):
        p = dest / f"synth-{i:02d}.json"
        p.write_text(json.dumps(bundle, ensure_ascii=False, indent=1),
                     encoding="utf-8")
        paths.append(p)
    return paths
