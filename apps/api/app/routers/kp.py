"""知识点与别名的管理接口。

## 别名是数据，不是代码里的正则表

`match_approximate` 只能「猜」——去修饰词、按包含关系取最长。猜出来的
映射每次都要重新算，且无法收「椭圆方程 ↔ 椭圆的标准方程」这类互不
包含的写法。`kp_alias` 让人工确认一次就永久生效。

## 这个入口解决什么

迁移 v15 建了 `kp_alias` 表，自动流程会在近似命中时写 `source='approx'`。
但如果人无法把某条确认过的写法登记为 `manual`，自动登记就可能盖过人工
判断；而且「审核页看到近似命中 → 登记为别名」这条最关键的操作没有落点
（方案 K 的专门要求）。这里提供最小的一组读写接口：

    GET    /api/kp/{kp_id}/alias        列出该考点的全部别名
    POST   /api/kp/{kp_id}/alias        人工登记一条别名（source='manual'）
    DELETE /api/kp/{kp_id}/alias/{alias} 撤销一条人工登记

`alias` 全局唯一（一个写法只能指向一个考点）：指向别的考点时返回 409
并说明已被哪条占用，而不是悄悄改挂。
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import KPAlias, KPDef
from ..schemas import KPAliasIn

router = APIRouter(prefix="/api/kp", tags=["kp"])


def _alias_out(a: KPAlias) -> dict:
    return {
        "id": a.id,
        "kp_id": a.kp_id,
        "alias": a.alias,
        "source": a.source,
        "created_at": a.created_at,
    }


def _get_kp(db: Session, kp_id: int) -> KPDef:
    kp = db.get(KPDef, kp_id)
    if kp is None:
        raise HTTPException(404, "知识点不存在")
    return kp


@router.get("/{kp_id}/alias")
def list_aliases(kp_id: int, db: Session = Depends(get_db)):
    _get_kp(db, kp_id)
    rows = db.scalars(
        select(KPAlias).where(KPAlias.kp_id == kp_id).order_by(KPAlias.id)
    ).all()
    return {"kp_id": kp_id, "aliases": [_alias_out(a) for a in rows]}


@router.post("/{kp_id}/alias")
def add_alias(kp_id: int, body: KPAliasIn, db: Session = Depends(get_db)):
    """登记一条人工别名。同义词重复登记是幂等的；占用别的考点则 409。"""
    kp = _get_kp(db, kp_id)
    alias = body.alias.strip()
    if not alias:
        raise HTTPException(400, "别名不能为空")
    if alias == kp.name:
        raise HTTPException(400, "别名不能与知识点正名相同")

    existing = db.scalar(select(KPAlias).where(KPAlias.alias == alias))
    if existing is not None:
        if existing.kp_id == kp_id:
            if existing.source != "manual":
                existing.source = "manual"
                db.commit()
                db.refresh(existing)
            return _alias_out(existing)
        other = db.get(KPDef, existing.kp_id)
        raise HTTPException(
            409,
            f"写法「{alias}」已登记为知识点「{other.name if other else existing.kp_id}」"
            f"的别名（来源 {existing.source}）。一个写法只能指向一个知识点，"
            f"请先撤销那条再登记。")

    row = KPAlias(kp_id=kp_id, alias=alias, source="manual",
                  created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    db.add(row)
    db.commit()
    db.refresh(row)
    return _alias_out(row)


@router.delete("/{kp_id}/alias/{alias}")
def delete_alias(kp_id: int, alias: str, db: Session = Depends(get_db)):
    _get_kp(db, kp_id)
    row = db.scalar(select(KPAlias).where(
        KPAlias.kp_id == kp_id, KPAlias.alias == alias))
    if row is None:
        raise HTTPException(404, "该知识点没有这条别名")
    if row.source != "manual":
        raise HTTPException(400, "只能在界面上撤销人工登记的别名")
    db.delete(row)
    db.commit()
    return {"ok": True}
