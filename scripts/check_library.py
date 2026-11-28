"""资料库一致性检查：题目引用的图是否都在盘上、盘上是否有没人引用的孤儿图。

为什么需要它：题图重裁、补拍、换图后重导，旧图会留在 `data/library` 里再没人引用。
图片按内容哈希命名，所以重导不会覆盖旧图，孤儿文件只会越积越多。
`--prune` 才真的删，默认只报告。

用法：
    .venv/Scripts/python scripts/check_library.py
    .venv/Scripts/python scripts/check_library.py --prune
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "tiku.db"
DEFAULT_LIB = ROOT / "data" / "library"


def _collect_refs(db_path: Path) -> tuple[set[str], int]:
    """返回 (被引用的相对路径集合, 引用条数)。"""
    conn = sqlite3.connect(db_path)
    refs: set[str] = set()
    total = 0
    try:
        rows = conn.execute("select images from questions where images is not null")
        for (raw,) in rows:
            items = raw if isinstance(raw, list) else json.loads(raw or "[]")
            for item in items or []:
                path = (item or {}).get("path")
                if not path:
                    continue
                total += 1
                refs.add(path.replace("\\", "/"))
    finally:
        conn.close()
    return refs, total


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--library", type=Path, default=DEFAULT_LIB)
    ap.add_argument("--prune", action="store_true", help="删除孤儿图（默认只报告）")
    args = ap.parse_args(argv)

    if not args.db.exists():
        print(f"数据库不存在：{args.db}")
        return 1
    if not (args.library / "images").is_dir():
        print(f"资料库没有 images 目录：{args.library}")
        return 1

    refs, total = _collect_refs(args.db)
    missing = sorted(p for p in refs if not (args.library / p).exists())
    on_disk = {p.relative_to(args.library).as_posix()
               for p in (args.library / "images").rglob("*") if p.is_file()}
    orphans = sorted(on_disk - refs)

    print(f"被引用 {len(refs)} 张（引用条数 {total}）／盘上 {len(on_disk)} 张")
    print(f"引用但缺文件：{len(missing)}")
    for p in missing:
        print(f"  MISSING  {p}")
    print(f"无人引用的孤儿图：{len(orphans)}")
    for p in orphans:
        print(f"  ORPHAN   {p}")

    if args.prune and orphans:
        freed = 0
        for rel in orphans:
            target = args.library / rel
            freed += target.stat().st_size
            target.unlink()
        print(f"已删除 {len(orphans)} 个孤儿图，释放 {freed / 1024:.0f} KB")
    elif orphans:
        print("未删除。确认无误后加 --prune 清理。")

    # 缺文件是硬错误：卷面上会出现碎图标，必须补
    return 2 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
