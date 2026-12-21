import asyncio
import logging
import time

from ATRIlib.API.PPYapiv2 import (
    PRIORITY_LOW,
    UserNotFound,
    get_rate_limiter,
    get_user_best_all_info,
    get_user_info_fromid,
    get_user_passrecent_info,
    get_user_scores_info,
    priority_context,
)
from ATRIlib.DB.Mongodb import add_banned_user, db_user
from ATRIlib.Manager.ScoreManager import upate_unrank_score, update_score_many
from ATRIlib.Manager.UserManager import update_bp, update_user

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


async def _run_batch(items, worker_fn, concurrency=None) -> list:
    if not items:
        return []

    queue: asyncio.Queue = asyncio.Queue()
    for idx, item in enumerate(items):
        queue.put_nowait((idx, item))

    results = [None] * len(items)
    if concurrency is None:
        concurrency = get_rate_limiter().low_max_concurrency
    worker_count = max(1, min(concurrency, len(items)))

    async def worker():
        while True:
            try:
                idx, item = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                results[idx] = await worker_fn(item)
            except Exception as exc:
                logger.error("Batch item %s failed: %s", item, exc)
                results[idx] = None
            finally:
                queue.task_done()

    with priority_context(PRIORITY_LOW):
        workers = [asyncio.create_task(worker()) for _ in range(worker_count)]
        await asyncio.gather(*workers)

    return results


async def single_update_user(osuid, record_daily=False):
    try:
        userdata = await get_user_info_fromid(osuid)
    except UserNotFound:
        user = db_user.find_one({"id": osuid}) or {}
        add_banned_user(osuid, user.get("username"))
        logger.warning(f"用户 {osuid} 已被封禁，已记录到 banned_user")
        return None
    except Exception as exc:
        logger.error("更新用户 %s info 失败: %s", osuid, exc)
        return None
    update_user(userdata, record_daily=record_daily)
    return userdata["id"]


async def single_update_user_bps(osuid):
    try:
        bpdata = await get_user_best_all_info(osuid)
    except UserNotFound:
        user = db_user.find_one({"id": osuid}) or {}
        add_banned_user(osuid, user.get("username"))
        logger.warning(f"用户 {osuid} 已被封禁，已记录到 banned_user")
        return None
    except Exception as exc:
        logger.error("更新用户 %s bp 失败: %s", osuid, exc)
        return None
    update_bp(bpdata)
    return True


async def single_update_score(osuid, beatmap_id):
    try:
        scoredatas = await get_user_scores_info(osuid, beatmap_id)
    except Exception as exc:
        logger.error("更新用户 %s 谱面 %s score 失败: %s", osuid, beatmap_id, exc)
        return None
    update_score_many(beatmap_id, scoredatas)
    return beatmap_id


def _format_batch_summary(label: str, total: int, results: list, elapsed: float) -> str:
    success_count = sum(1 for res in results if res is not None)
    fail_count = total - success_count
    result_text = f"共遍历{total}个用户{label}"
    if fail_count != 0:
        result_text += f"\n失败{fail_count}个"
    else:
        result_text += "\n全部成功"
    result_text += f"\n用时{elapsed}s"
    return result_text


async def multi_update_users_info_async(users_id_lists, record_daily=False):
    start_time = time.time()
    result = await _run_batch(
        list(users_id_lists),
        lambda user_id: single_update_user(user_id, record_daily=record_daily),
    )
    total_time = round(time.time() - start_time, 2)
    return _format_batch_summary("info", len(users_id_lists), result, total_time)


async def multi_update_users_bps_async(users_id_lists):
    start_time = time.time()
    result = await _run_batch(
        list(users_id_lists),
        single_update_user_bps,
    )
    total_time = round(time.time() - start_time, 2)
    return _format_batch_summary("bp", len(users_id_lists), result, total_time)


async def job_update_unrank_score(user_id):
    datas = await get_user_passrecent_info(user_id)
    for data in datas:
        upate_unrank_score(data)


async def multi_update_users_beatmap_score_async(beatmap_id, users_lists):
    start_time = time.time()
    result = await _run_batch(
        list(users_lists),
        lambda user: single_update_score(user, beatmap_id),
    )
    total_time = round(time.time() - start_time, 2)
    return _format_batch_summary("score", len(users_lists), result, total_time)
