import asyncio
import logging
from typing import Awaitable, Callable, Optional

from pymongo import UpdateOne

from ATRIlib.DB.Mongodb import (
    beijing_day_start_utc,
    db_bp,
    db_cn1000,
    db_render_watermark,
    parse_api_utc,
    utc_now_iso,
)

logger = logging.getLogger(__name__)


def parse_ranking_page(page_data: dict, page_num: int) -> list[dict]:
    """解析 osu! 国家排行榜单页结果。"""
    entries = []
    rankings = (page_data or {}).get("ranking") or []
    base_rank = (page_num - 1) * 50
    for idx, row in enumerate(rankings):
        user = row.get("user") or {}
        user_id = user.get("id")
        if not user_id:
            continue
        entries.append(
            {
                "user_id": int(user_id),
                "username": user.get("username") or "",
                "country_rank": base_rank + idx + 1,
                "global_rank": row.get("global_rank"),
                "pp": float(row.get("pp") or 0.0),
                "avatar_url": user.get("avatar_url") or "",
                "country_code": user.get("country_code") or "CN",
            }
        )
    return entries


async def sync_cn1000(
    full_refresh: bool = False,
    boundary_pages: tuple[int, ...] = (18, 19, 20, 21),
    fetch_page_fn: Optional[Callable[..., Awaitable[dict]]] = None,
) -> dict:
    """
    同步 CN#1000 榜单集合。
    - 默认滚页模式仅拉取 boundary_pages (18..21) 校准 #1000 边界与水位线；
    - 当库内活跃人数异常 (<900 或 >1050) 或指定 full_refresh=True 时执行全量 1..20 页同步。
    """
    if fetch_page_fn is None:
        from ATRIlib.API.PPYapiv2 import get_country_rankings

        async def _default_fetch(page: int) -> dict:
            return await get_country_rankings(country="CN", page=page)

        fetch_page_fn = _default_fetch

    now_iso = utc_now_iso()
    active_before = db_cn1000.collection.count_documents({"active": True})

    effective_full = full_refresh or active_before < 900 or active_before > 1050
    mode = "full" if effective_full else "boundary"
    pages = tuple(range(1, 21)) if effective_full else tuple(boundary_pages)

    upserted_ids: set[int] = set()
    dropped_ids: set[int] = set()
    ops: list[UpdateOne] = []
    cn1000_pp: Optional[float] = None
    cn1000_user_id: Optional[int] = None

    for i, page in enumerate(pages):
        if i > 0:
            await asyncio.sleep(0.15)
        page_data = await fetch_page_fn(page)
        entries = parse_ranking_page(page_data, page)

        for entry in entries:
            uid = entry["user_id"]
            if entry["country_rank"] <= 1000:
                upserted_ids.add(uid)
                ops.append(
                    UpdateOne(
                        {"user_id": uid},
                        {
                            "$set": {
                                **entry,
                                "active": True,
                                "dropped_at": None,
                                "rank_updated_at": now_iso,
                                "updated_at": now_iso,
                            }
                        },
                        upsert=True,
                    )
                )
                if entry["country_rank"] == 1000:
                    cn1000_pp = entry["pp"]
                    cn1000_user_id = uid
            else:
                dropped_ids.add(uid)
                ops.append(
                    UpdateOne(
                        {"user_id": uid, "active": True},
                        {
                            "$set": {
                                "country_rank": entry["country_rank"],
                                "pp": entry["pp"],
                                "active": False,
                                "dropped_at": now_iso,
                                "rank_updated_at": now_iso,
                                "updated_at": now_iso,
                            }
                        },
                        upsert=False,
                    )
                )

        if page == 20 and entries and cn1000_pp is None:
            last_entry = entries[-1]
            cn1000_pp = last_entry["pp"]
            cn1000_user_id = last_entry["user_id"]

    if cn1000_pp is None or float(cn1000_pp) <= 0:
        raise RuntimeError("同步失败：CN 第 1000 名 PP 为空")

    if ops:
        db_cn1000.collection.bulk_write(ops)

    dropped_count = len(dropped_ids)
    if effective_full and upserted_ids:
        res = db_cn1000.collection.update_many(
            {"active": True, "user_id": {"$nin": list(upserted_ids)}},
            {
                "$set": {
                    "active": False,
                    "dropped_at": now_iso,
                    "updated_at": now_iso,
                }
            },
        )
        dropped_count = getattr(res, "modified_count", 0)

    db_render_watermark.collection.update_one(
        {"_id": "global"},
        {
            "$set": {
                "cn1000_pp": float(cn1000_pp),
                "cn1000_user_id": cn1000_user_id,
                "cn1000_rank_updated_at": now_iso,
                "updated_at": now_iso,
            }
        },
        upsert=True,
    )

    active_total = db_cn1000.collection.count_documents({"active": True})
    summary = {
        "mode": mode,
        "pages_fetched": list(pages),
        "upserted": len(upserted_ids),
        "dropped": dropped_count,
        "cn1000_pp": cn1000_pp,
        "cn1000_user_id": cn1000_user_id,
        "active_total": active_total,
        "updated_at": now_iso,
    }
    logger.info("CN1000 sync finished: %s", summary)
    return summary


def get_remaining_cn1000_user_ids_for_bp(
    today_str: Optional[str] = None, force: bool = False
) -> list[int]:
    """返回今日(UTC+8)尚未更新 BP 的 CN#1000 活跃玩家 ID（基于库内 UTC updated_at 换算判断）。"""
    cutoff_utc = beijing_day_start_utc(today_str)

    docs = list(
        db_cn1000.collection.find(
            {"active": True},
            {"user_id": 1, "bp_updated_at": 1, "country_rank": 1},
        ).sort("country_rank", 1)
    )

    if force:
        return [int(d["user_id"]) for d in docs if d.get("user_id")]

    candidates = []
    for d in docs:
        uid = d.get("user_id")
        if not uid:
            continue
        bp_dt = parse_api_utc(d.get("bp_updated_at"))
        if bp_dt is not None and bp_dt >= cutoff_utc:
            continue
        candidates.append(int(uid))

    if not candidates:
        return []

    already_updated_cursor = db_bp.collection.find(
        {"id": {"$in": candidates}},
        {"id": 1, "updated_at": 1},
    )
    already_updated = set()
    for d in already_updated_cursor:
        uid = d.get("id")
        upd_dt = parse_api_utc(d.get("updated_at"))
        if uid and upd_dt is not None and upd_dt >= cutoff_utc:
            already_updated.add(int(uid))
    return [uid for uid in candidates if uid not in already_updated]
