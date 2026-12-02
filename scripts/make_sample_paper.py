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
    # 系统 TEMP 可能不可写，统一放到仓库内的 .pytest-tmp（已 gitignore）
    tmp_root = ROOT / ".pytest-tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="exqm-sample-", dir=tmp_root))
    (work / "data").mkdir(parents=True, exist_ok=True)
    (work / "tmp").mkdir(parents=True, exist_ok=True)
    os.environ["TIKU_DATA_DIR"] = str(work / "data")
    os.environ["TIKU_DB_PATH"] = str(work / "data" / "sample.db")
    # Playwright 在系统 TEMP 不可写时无法启动，这里一并兜底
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
        # 只导入用户自己放进 data/inbox 的纲。
        # 早先这里会自动导入仓库自带的 seed/ 纲，那批文件已因版权原因移除，
        # 现在没有「内置纲」这回事了——纲必须由用户用自己的课本建。
        for p in sorted((ROOT / "data" / "inbox").glob("*.json")):
            try:
                import_bundle_file(db, p)
            except Exception as e:  # noqa: BLE001 单个产物失败不应阻断样例生成
                print(f"[WARN] 跳过 {p.name}: {e}")
        db.commit()

        if args.textbook_id is not None:
            tb = db.get(Book, args.textbook_id)
        else:
            # 不再假设「八年级数学」存在：用户库里可能是任何学段任何学科。
            # 取库里第一本纲，并把它打印出来——静默选一本会让样例卷
            # 抽到完全不是用户预期的书。
            tb = db.scalar(select(Book).where(Book.role == "textbook")
                           .order_by(Book.grade, Book.id))
        if tb is None:
            print("库里还没有任何教材纲，无法生成样例卷。\n"
                  "    先把课本 PDF 拆成 catalog bundle 放进 data/inbox/ 再重跑，\n"
                  "    或用 --textbook-id 指定一本已导入的纲。\n"
                  "    拆纲的方法见 docs/Agent拆解指南.md。")
            return 1
        print(f"使用纲：{tb.title}（id={tb.id}）")

        # 无答案题默认就在组卷池里（`compose.allow_missing_answer` 缺省放行），
        # 答案区印「略」。这里只把它们确认入池，**不伪造占位答案**：
        # 早先版本会写入「（样例占位）」，结果样例卷看起来每道题都有答案，
        # 掩盖了「答案区排版到底长什么样」这个真正想看的东西。
        qs = db.scalars(select(Question).where(
            Question.grade == tb.grade, Question.subject == tb.subject)).all()
        for q in qs:
            q.status = "confirmed"
        db.flush()

        lo, _, hi = args.units.partition("-")
        unit_from, unit_to = int(lo), int(hi or lo)
        paper = paper_builder.generate_paper(db, PaperGenerate(
            textbook_id=tb.id, unit_from=unit_from, unit_to=unit_to,
            # 配额必须用四类题型名。`计算题` 已折叠为 `解答题`，
            # 写旧名会被 generate_paper 拒绝（见那里的注释）。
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
        # 必须先释放连接池：SQLite 文件被引擎持有时 rmtree 会静默失败，
        # 残留目录会越积越多。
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
