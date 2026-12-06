"""把 PDF 的原卷整页图接进已有的 bundle。

拆解一份卷子时，题目来自 docx/doc 的文字层，而「原卷长什么样」只有 PDF 才有
（docx 无法在本机可靠地渲染成图，见 AgentsReadMe 的实测结论）。
所以这里做成一独立的收尾步骤：把分页图写进 bundle 的 `pages` 字段，
再由导入端复制进资料库并登记到 `page_assets`。

用法：
    python scripts/attach_pages.py bundle.json 原卷.pdf [--dpi 150] [--out-dir DIR]

产物：
    bundle.json.pages/         p001.png … + pages.json
    bundle.json                就地补上 "pages": [...]

设计取舍：
- **默认就地改 bundle**，因为下游 `import_bundle.py` 只吃这一个文件；
- 图片放在 `<bundle>.pages/`，与题图 `<bundle>_assets/` 分开命名，
  避免两套资源混在一个目录里无从区分；
- 重复执行会先清空旧目录，否则换了一份 PDF 会残留上次的页面。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import pdf_split_pages as splitter  # noqa: E402


def attach(bundle_path: Path, pdf_path: Path, dpi: int = 150,
           out_dir: Path | None = None) -> dict:
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    pages_dir = out_dir or bundle_path.with_suffix(bundle_path.suffix + ".pages")
    if pages_dir.exists():
        shutil.rmtree(pages_dir)

    records = splitter.export_pages(pdf_path, pages_dir, dpi=dpi)

    bundle.setdefault("book", {})
    bundle["book"]["pages"] = [
        {
            "path": f"{pages_dir.name}/{r['path']}",
            "page_no": r["page_no"],
            "kind": "exam",
            "note": f"原卷 PDF 第 {r['source_pdf_page']} 页",
        }
        for r in records
    ]
    bundle_path.write_text(
        json.dumps(bundle, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"pages": len(records), "dir": str(pages_dir)}


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    bundle_path = Path(argv[1])
    pdf_path = Path(argv[2])
    dpi = splitter.DEFAULT_DPI
    if "--dpi" in argv:
        dpi = int(argv[argv.index("--dpi") + 1])
    out_dir = None
    if "--out-dir" in argv:
        out_dir = Path(argv[argv.index("--out-dir") + 1])

    if not bundle_path.is_file():
        print(f"bundle 不存在：{bundle_path}")
        return 1
    if not pdf_path.is_file():
        print(f"PDF 不存在：{pdf_path}")
        return 1

    info = attach(bundle_path, pdf_path, dpi=dpi, out_dir=out_dir)
    print(f"已附上 {info['pages']} 页整页图 -> {info['dir']}")
    print(f"bundle 已更新：{bundle_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
