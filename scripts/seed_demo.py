"""显式导入 seed/ 下的初中数学纲（对纲标尺）。

启动钩子不再自动导入任何数据。理由：早先版本在空库首启时把 seed/ 全量导入，
其中含小学自编卷（默认 confirmed、有答案），会直接混进用户的组卷池——用户看到
「库里凭空多出一批一年级题」而不知道来自哪里。

现在 seed/ 只保留初中数学纲（七上 / 七下 / 八上 / 八下 / 九上，章号 1~30 连续）。
纲是系统的必需品：没有它，题目对纲校验一律 pending，组卷也抽不到题。

用法：
    python scripts/seed_demo.py            # 导入 seed/ 全部 catalog
    python scripts/seed_demo.py --dry-run  # 只校验不落库
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))


def main(argv: list[str]) -> int:
    dry_run = "--dry-run" in argv

    from app.config import SEED_DIR
    from app.db import SessionLocal, init_db
    from app.services.bundle_import import import_bundle_file, validate_bundle

    bundles = sorted(SEED_DIR.glob("*.json"))
    if not bundles:
        print(f"seed/ 下没有 bundle：{SEED_DIR}")
        return 1

    # 先整体校验，避免导到一半才发现某个文件坏了
    for p in bundles:
        data = json.loads(p.read_text(encoding="utf-8"))
        kind = validate_bundle(data)
        if kind != "catalog":
            print(f"[SKIP] {p.name}：seed/ 只应放 catalog（纲），题目级 bundle 请投到 data/inbox/")
            return 1
        print(f"[OK] {p.name}：{data['book']['title']}，{len(data['units'])} 个单元")

    if dry_run:
        print("--dry-run：校验通过，未写库。")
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
