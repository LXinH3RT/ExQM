"""在独立临时库中生成一张试卷 PDF，用于验证排版，不触碰开发库。

为什么需要独立库：开发库里的题目应当保持真实状态（是否确认、答案有没有），
而这个脚本为了检查排版效果会把题目确认入池并补占位答案。若直接改开发库，
就会留下把未审核题目当成可用题的误导性数据。

`data/samples/` 里的那份固定样例卷已于 2026-11-29 按用户要求删除。
本脚本保留：它是**随时重新生成一份排版基线**的手段，产物请写到
gitignored 的 `data/tmp/` 下，不要再往仓库里沉淀静态 PDF。

用法：
    python scripts/make_sample_paper.py --textbook-id 1 --units 13-18 \
        --out data/tmp/sample.pdf

未指定 --textbook-id 时，取库里第一本教材纲（按年级排序）并打印出来。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _prepare_env() -> Path:
    """把数据目录/临时目录指到独立位置，随后再导入 app.*。"""
    tmp_root = ROOT / ".pytest-tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="exqm-sample-", dir=tmp_root))
    (work / "data").mkdir(parents=True, exist_ok=True)
    (work / "tmp").mkdir(parents=True, exist_ok=True)
    os.environ["TIKU_DATA_DIR"] = str(work / "data")
    os.environ["TIKU_DB_PATH"] = str(work / "data" / "sample.db")
    os.environ["TEMP"] = os.environ["TMP"] = str(work / "tmp")
    return work


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--textbook-id", type=int, default=None)
    ap.add_argument("--units", default="13-18", help="章号范围，如 13-18")
    ap.add_argument("--out", default="sample.pdf")
    ap.add_argument("--title", default=None)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--keep-db", action="store_true", help="保留临时库便于排查")
    args = ap.parse_args(argv[1:])

    work = _prepare_env()
    sys.path.insert(0, str(ROOT / "apps" / "api"))

    from sqlalchemy import select  # noqa: E402

    from app.db import SessionLocal, init_db  # noqa: E402
    from app.models import Book, Question  # noqa: E402
    from app.schemas import PaperGenerate  # noqa: E402
    from app.services import paper_builder, pdf_render  # noqa: E402
    from app.services.bundle_import import import_bundle_file  # noqa: E402

    init_db()
    with SessionLocal() as db:
        for p in sorted((ROOT / "data" / "inbox").glob("*.json")):
            try:
                import_bundle_file(db, p)
            except Exception as e:  # noqa: BLE001
                print(f"[WARN] 跳过 {p.name}: {e}")
        db.commit()

        if args.textbook_id is not None:
            tb = db.get(Book, args.textbook_id)
        else:
            tb = db.scalar(select(Book).where(Book.role == "textbook")
                           .order_by(Book.grade, Book.id))
        if tb is None:
            print("库里还没有任何教材纲，无法生成样例卷。\n"
                  "    先把课本 PDF 拆成 catalog bundle 放进 data/inbox/ 再重跑，\n"
                  "    或用 --textbook-id 指定一本已导入的纲。\n"
                  "    拆纲的方法见 docs/Agent拆解指南.md。")
            return 1
        print(f"使用纲：{tb.title}（id={tb.id}）")

        qs = db.scalars(select(Question).where(
            Question.grade == tb.grade, Question.subject == tb.subject)).all()
        for q in qs:
            q.status = "confirmed"
        db.flush()

        lo, _, hi = args.units.partition("-")
        unit_from, unit_to = int(lo), int(hi or lo)
        paper = paper_builder.generate_paper(db, PaperGenerate(
            textbook_id=tb.id, unit_from=unit_from, unit_to=unit_to,
            counts={"单选题": 8, "填空题": 3, "解答题": 5},
            total_score=120, duration_minutes=120, seed=args.seed,
            title=args.title,
        ))
        db.commit()
        print(f"paper {paper.id}: {len(paper.items)} 题 / "
              f"{sum(i.score for i in paper.items):g} 分 / {paper.title}")

        pdf = pdf_render.export_pdf(db, paper)
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(pdf)
        print(f"PDF -> {out} ({len(pdf)} bytes)")

    if not args.keep_db:
        from app.db import engine

        engine.dispose()
        shutil.rmtree(work, ignore_errors=True)
        if work.exists():
            print(f"[WARN] 临时目录未能删除：{work}")
    else:
        print(f"临时库保留在 {work}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
