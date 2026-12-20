import asyncio
import logging
import os
import time
from typing import Awaitable, Callable, Optional

from pymongo import UpdateOne

from ATRIlib.DB.Mongodb import (
    add_banned_user,
    beijing_day_start_utc,
    db_bp,
    db_cn1000,
    db_render_watermark,
    db_user,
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
    """返回今日(UTC+8)尚未更新 BP 的 CN#1000 活跃玩家 ID（统一以 bp.updated_at 判断）。"""
    docs = list(
        db_cn1000.collection.find(
            {"active": True},
            {"user_id": 1, "country_rank": 1},
        ).sort("country_rank", 1)
    )
    all_ids = [int(d["user_id"]) for d in docs if d.get("user_id")]
    if force or not all_ids:
        return all_ids

    cutoff_utc = beijing_day_start_utc(today_str)
    already_updated_cursor = db_bp.collection.find(
        {"id": {"$in": all_ids}},
        {"id": 1, "updated_at": 1},
    )
    already_updated = set()
    for d in already_updated_cursor:
        uid = d.get("id")
        upd_dt = parse_api_utc(d.get("updated_at"))
        if uid and upd_dt is not None and upd_dt >= cutoff_utc:
            already_updated.add(int(uid))
    return [uid for uid in all_ids if uid not in already_updated]


def _parse_retry_after(value: Optional[str]) -> float:
    if not value:
        return 10.0
    try:
        sec = float(str(value).strip())
    except (TypeError, ValueError):
        return 10.0
    return max(5.0, min(sec, 60.0))


async def update_cn1000_remaining_bps(
    force: bool = False,
    min_interval_sec: Optional[float] = None,
    max_retries: int = 4,
) -> str:
    """
    CN#1000 专用串行 BP 增量更新：
    - 仅作用于本任务，不改动全局 PPYapiv2 / Jobs 并发与限速配置；
    - 严格逐个串行请求，单次间隔默认 0.35s（可用 CN1000_BP_INTERVAL_SEC 覆盖）；
    - 遇到 429 按 Retry-After 退避重试，遇到 401 刷新 token 后重试，遇到 404 记入封禁表并跳过。
    """
    import aiohttp
    from ATRIlib.API import PPYapiv2
    from ATRIlib.Manager.UserManager import update_bp

    remaining_ids = get_remaining_cn1000_user_ids_for_bp(force=force)
    if not remaining_ids:
        return "CN#1000 剩余待更新用户为 0 个"

    if min_interval_sec is None:
        raw_interval = os.getenv("CN1000_BP_INTERVAL_SEC", "").strip()
        try:
            interval = max(0.0, float(raw_interval)) if raw_interval else 0.35
        except ValueError:
            interval = 0.35
    else:
        interval = max(0.0, float(min_interval_sec))

    total_users = len(remaining_ids)
    success_users = 0
    start_time = time.time()
    timeout = aiohttp.ClientTimeout(total=20)
    last_req_at = 0.0

    async with aiohttp.ClientSession(timeout=timeout) as session:
        for uid in remaining_ids:
            url = f"https://osu.ppy.sh/api/v2/users/{uid}/scores/best?mode=osu&limit=100"
            backoff = 2.0
            succeeded = False
            for attempt in range(max_retries):
                if interval > 0 and last_req_at > 0:
                    elapsed_since_last = time.monotonic() - last_req_at
                    if elapsed_since_last < interval:
                        await asyncio.sleep(interval - elapsed_since_last)
                last_req_at = time.monotonic()
                try:
                    async with session.get(url, headers=PPYapiv2.headers) as resp:
                        if resp.status == 404:
                            user_doc = db_user.find_one({"id": uid}) or {}
                            add_banned_user(uid, user_doc.get("username"))
                            logger.warning("CN1000 BP update: 用户 %s 404，已记录到 banned_user", uid)
                            break
                        if resp.status == 429:
                            wait_sec = _parse_retry_after(resp.headers.get("Retry-After"))
                            logger.warning(
                                "CN1000 BP update: 用户 %s 触发 429，等待 %.1fs 后重试 (%d/%d)",
                                uid,
                                wait_sec,
                                attempt + 1,
                                max_retries,
                            )
                            await asyncio.sleep(wait_sec)
                            continue
                        if resp.status == 401:
                            try:
                                PPYapiv2.get_token()
                            except Exception as tok_exc:
                                logger.warning("CN1000 BP update: 刷新 token 失败: %s", tok_exc)
                            await asyncio.sleep(1.0)
                            continue
                        if resp.status != 200:
                            text = await resp.text()
                            raise RuntimeError(f"HTTP {resp.status}: {text[:120]}")
                        bpdata = await resp.json()
                    update_bp(bpdata)
                    succeeded = True
                    break
                except Exception as exc:
                    if attempt == max_retries - 1:
                        logger.error("CN1000 BP update: 用户 %s 最终失败: %s", uid, exc)
                    else:
                        logger.warning(
                            "CN1000 BP update: 用户 %s 异常 (%s)，%.1fs 后重试 (%d/%d)",
                            uid,
                            exc,
                            backoff,
                            attempt + 1,
                            max_retries,
                        )
                        await asyncio.sleep(backoff)
                        backoff *= 2.0
            if succeeded:
                success_users += 1

    total_time = round(time.time() - start_time, 2)
    fail_count = total_users - success_users
    result_text = f"[CN1000增量] 共遍历{total_users}个用户bp"
    if fail_count != 0:
        result_text += f"\n失败{fail_count}个"
    else:
        result_text += "\n全部成功"
    result_text += f"\n用时{total_time}s"
    return result_text
