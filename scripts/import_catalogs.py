"""把指定目录下的 catalog bundle（纲）导入题库。

## 这个脚本不再是「演示数据」导入器

早先它叫 `seed_demo.py`，作用是把仓库自带的 `seed/` 一整批教材纲导入。
那批纲是受版权保护的课本内容，现已从仓库移除（见 `seed/README.md`），
所以「导入 seed/」这个默认行为已经没有意义了。

现在它只做一件事：**把用户自己给出的 bundle 文件导入**。来源可以是
Agent 拆解产物，也可以是任何符合 `packages/schema/catalog-bundle.schema.json`
的文件。

## 为什么需要它

网页的「资料库」页也能导入，但批量导入（例如一次 5 册）时逐个点太麻烦，
而且出问题时看不到具体是哪一册的哪个单元坏了。这个脚本先整体校验一遍
再写库，任何一份不合格就整批中止，不留半套纲。

用法：
    python scripts/import_catalogs.py data/inbox          # 导入目录下全部 catalog
    python scripts/import_catalogs.py a.json b.json       # 指定文件
    python scripts/import_catalogs.py data/inbox --dry-run  # 只校验不落库
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))


def _collect(targets: list[str]) -> list[Path]:
    """把命令行参数展开成文件列表。目录只取里面的 *.json。"""
    out: list[Path] = []
    for t in targets:
        p = Path(t)
        if p.is_dir():
            out.extend(sorted(p.glob("*.json")))
        elif p.is_file():
            out.append(p)
        else:
            print(f"[跳过] 路径不存在：{t}")
    return out


def main(argv: list[str]) -> int:
    dry_run = "--dry-run" in argv
    targets = [a for a in argv if not a.startswith("-")]
    if not targets:
        print(__doc__)
        print("请给出要导入的 bundle 文件或目录。")
        return 2

    from app.db import SessionLocal, init_db
    from app.services.bundle_import import import_bundle_file, validate_bundle

    bundles = _collect(targets)
    if not bundles:
        print("没有找到任何 .json 文件。")
        return 1

    # 先整体校验，避免导到一半才发现某份坏了。
    # 题目级 bundle 走这里会被明确拒绝并说明该去哪——混着导会让
    # 「我明明导了纲」变成「库里多了一堆题」，很难反向排查。
    for p in bundles:
        data = json.loads(p.read_text(encoding="utf-8"))
        kind = validate_bundle(data)
        if kind != "catalog":
            print(f"[拒绝] {p.name}：这是题目级 bundle。"
                  f"它的题目需要已存在的纲来做对纲校验，请先导入对应的纲，"
                  f"再用网页「资料库」页或 import_bundle.py 导入题目。")
            return 1
        print(f"[OK] {p.name}：{data['book']['title']}，{len(data['units'])} 个单元")

    if dry_run:
        print(f"--dry-run：{len(bundles)} 份全部校验通过，未写库。")
        return 0

    init_db()
    with SessionLocal() as db:
        for p in bundles:
            result = import_bundle_file(db, p)
            print(f"[导入] {p.name} -> {result}")
        db.commit()
    print(f"完成：{len(bundles)} 册纲。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
