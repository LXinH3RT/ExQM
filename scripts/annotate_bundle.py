"""按题号给 docx 拆解产物补知识点与单元提示。

为什么单独一步：docx_to_bundle.py 是机械转换器，它只能还原文档结构，
不可能知道每道题考什么。知识点属于教学判断，必须由人/Agent 判断后写入。
机制上没有标注的题会以 `待标注` 入库并判为 suspect，落到待审核页——
这是有意为之，不是缺陷。

用法：
    python scripts/annotate_bundle.py <bundle.json> <kmap.json>
kmap.json 形如：
    {"3": {"knowledge_points": ["全等三角形的性质"], "unit_hint": {"seq": 14}}}
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "api"))


def annotate(bundle: dict, kmap: dict) -> tuple[dict, list[str]]:
    """把知识点写进对应题号。返回 (bundle, 未匹配的题号列表)。"""
    known = {str(k): v for k, v in kmap.items()}
    used: set[str] = set()
    for q in bundle.get("questions", []):
        no = str(q.get("question_no") or "")
        entry = known.get(no)
        if entry is None:
            continue
        used.add(no)
        kps = entry.get("knowledge_points") or []
        if kps:
            q["knowledge_points"] = kps
        if entry.get("unit_hint"):
            q["unit_hint"] = entry["unit_hint"]
        for opt in ("q_type", "difficulty", "scope_status", "scope_reason"):
            if entry.get(opt) is not None:
                q[opt] = entry[opt]
    return bundle, sorted(set(known) - used, key=lambda s: (len(s), s))


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    bundle_path, kmap_path = Path(argv[1]), Path(argv[2])
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    kmap = json.loads(kmap_path.read_text(encoding="utf-8"))
    bundle, unmatched = annotate(bundle, kmap)
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=1), encoding="utf-8")

    # 用与导入端同一套 schema 校验，避免标完才发现字段写错
    from app.services.bundle_import import validate_bundle

    try:
        kind = validate_bundle(bundle)
    except Exception as e:  # noqa: BLE001  校验失败要原样告诉调用方
        print(f"[FAIL] 标注后校验未通过：{e}")
        return 1
    labeled = sum(1 for q in bundle["questions"] if q.get("knowledge_points") != ["待标注"])
    print(f"[OK] {kind}：{labeled}/{len(bundle['questions'])} 题已标注 -> {bundle_path}")
    if unmatched:
        print(f"[WARN] kmap 中有题号未在 bundle 中出现：{unmatched}")
    pending = [q.get("question_no") for q in bundle["questions"]
               if q.get("knowledge_points") == ["待标注"]]
    if pending:
        print(f"[WARN] 仍待标注的题号：{pending}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
