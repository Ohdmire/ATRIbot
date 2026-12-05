import asyncio
import logging
import logging.config
import os
import time
import traceback
from asyncio import Semaphore
from contextlib import asynccontextmanager
from typing import Optional

import uvicorn
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from six import BytesIO

import ATRIproxy
from ATRIlib.DB.pipeline_yearly import precompute_yearly_stats

with open("./log_config.ini", "r", encoding="utf-8") as f:
    logging.config.fileConfig(f)


class IName(BaseModel):
    qq_id: int
    vs_qq_id: Optional[int] = None
    pp_range: Optional[int] = None
    star_min: Optional[float] = 5.00
    star_max: Optional[float] = 5.00
    osuname: Optional[str] = None
    vsname: Optional[str] = None
    pt_range: Optional[int] = None
    tth_range: Optional[int] = None
    pp_lists: Optional[list] = []
    users_id_list: Optional[list] = []
    beatmap_id: Optional[int] = None
    group_id: Optional[int] = None
    mods_list: Optional[list] = []
    group_member_list: Optional[list] = []
    is_yesterday: Optional[bool] = False
    is_old: Optional[bool] = False
    index: Optional[int] = 1
    cache: Optional[bool] = True


class ItemN(BaseModel):
    pp: Optional[int] = None
    rank: Optional[int] = None
    beatmap_id: Optional[int] = None
    group_id: Optional[int] = None
    group_member_list: Optional[list] = []
    medalid: Optional[int] = None
    medal_name: Optional[str] = None
    stream_name: Optional[str] = "lazer"
    news_index: Optional[int] = 0
    index: Optional[int] = 1
    cache: Optional[bool] = True
    is_raw_news: Optional[bool] = False


scheduler = AsyncIOScheduler()


@asynccontextmanager
async def app_lifespan(app: FastAPI):
    logging.info("亚托莉，启动!")

    # 定义需要创建的目录结构
    directories = [
        "data",
        "data/beatmaps",
        "data/beatmaps_tmp",
        "data/replay",
        "data/cover",
        "data/avatar",
        "logs",
        "data/tmp",
        "data/tmp/brk",
        "data/tmp/pr",
        "data/tmp/medal",
        "data/tmp/medal_pr",
        "data/medal",
        "data/tmp/profile",
        "data/tmp/news",
        "data/news",
        "data/changelog",
        "data/tmp/changelog",
        "data/tmp/yearly",
    ]

    # 检查并创建目录
    for directory in directories:
        if not os.path.exists(directory):
            os.makedirs(directory)
            logging.info(f"创建了 {directory} 目录")

    scheduler.add_job(
        job_fetch_token, trigger="interval", seconds=3600
    )  # 定时获取token
    scheduler.add_job(job_shift_database, trigger="cron", hour=4)  # 定时转移数据库
    scheduler.add_job(
        job_update_bind_all, trigger="cron", hour=4, minute=2
    )  # 定时更新绑定用户所有
    scheduler.add_job(
        job_update_medals, trigger="cron", hour=4, minute=10
    )  # 每天定时更新medal数据
    scheduler.add_job(
        ATRIproxy.cleanup_brk_cache, trigger="interval", hours=1
    )  # 定时清理brk缓存
    scheduler.add_job(
        precompute_yearly_stats,
        trigger="cron",
        hour=5,
        minute=30,
        kwargs={"workers": 2},
    )  # 每天预计算绑定用户的年度统计（错开05:00子模块推成绩）
    scheduler.start()
    yield
    logging.info("亚托莉，关闭!")


app = FastAPI(lifespan=app_lifespan)

changelog_draw_route_semaphore = Semaphore(1)
yearly_user_semaphore = Semaphore(1)
yearly_group_semaphore = Semaphore(1)


# 中间件记录请求和响应
@app.middleware("http")
async def log_requests(request: Request, call_next):
    # 记录基本信息（不读取请求体）
    logging.info(f"请求: {request.method} {request.url}")

    start_time = time.time()
    response = await call_next(request)
    process_time = time.time() - start_time

    logging.info(f"响应状态: {response.status_code}")
    logging.info(f"处理时间: {process_time:.3f}s")

    return response


# 专门处理 ValueError
@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    logging.error(f"ValueError: {exc}")
    return JSONResponse(
        status_code=400,
        content={
            "error": "Bad Request",
            "message": str(exc),  # 返回具体的 ValueError 消息
        },
    )


# 处理其他所有异常
@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    logging.error(f"Unexpected error: {exc}\n{traceback.format_exc()}")
    return JSONResponse(
        status_code=500,
        content={
            "error": "Internal Server Error",
            "message": "发生了预期外的错误",  # 返回固定的未知错误文本
        },
    )


@app.api_route("/qq/mostplayed", methods=["GET", "POST"])
async def fetch_test2(item: IName):
    result = await ATRIproxy.format_most_played_beatmap(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/help", methods=["GET", "POST"])
async def fetch_help():
    img_bytes = ATRIproxy.format_help()
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/beatmaptype/all", methods=["GET", "POST"])
async def fetch_beatmaptype_all(item: IName):
    result = await ATRIproxy.format_beatmap_type_ba(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/qq/profile", methods=["GET", "POST"])
async def fetch_profile(item: IName):
    img_bytes = await ATRIproxy.format_profile(
        item.qq_id, item.osuname, item.vs_qq_id, item.is_yesterday
    )
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/news", methods=["GET", "POST"])
async def fetch_news(item: ItemN):
    img_bytes = await ATRIproxy.format_news(item.news_index, item.is_raw_news)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/profile/monitor", methods=["GET", "POST"])
async def fetch_profile_monitor(item: ItemN):
    result = await ATRIproxy.format_monitor_profile(
        item.group_id, item.group_member_list
    )
    return str(result)


@app.api_route("/lazer/update", methods=["GET", "POST"])
async def fetch_lazer_update():
    result = await ATRIproxy.format_lazer_update()
    return str(result)


@app.api_route("/qq/medal", methods=["GET", "POST"])
async def fetch_medal(item: ItemN):
    img_bytes = await ATRIproxy.format_medal(item.medalid, item.cache)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/png")
    else:
        return str(img_bytes)


@app.api_route("/qq/medal/search", methods=["GET", "POST"])
async def fetch_medal_search(item: ItemN):
    img_bytes = await ATRIproxy.format_medal_search(item.medal_name, item.cache)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/png")
    else:
        return str(img_bytes)


@app.api_route("/qq/medal/pr", methods=["GET", "POST"])
async def fetch_medal_pr(item: IName):
    img_bytes = await ATRIproxy.format_medal_pr(item.qq_id, item.osuname, item.index, item.cache)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/png")
    else:
        return str(img_bytes)


@app.api_route("/qq/medal/pr/all", methods=["GET", "POST"])
async def fetch_medal_pr_all(item: IName):
    img_bytes = await ATRIproxy.format_medal_pr_all(item.qq_id, item.osuname)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/png")
    else:
        return str(img_bytes)


@app.api_route("/qq/medal/uu", methods=["GET", "POST"])
async def fetch_uu_medal(item: IName):
    result = await ATRIproxy.format_uu_medal(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/qq/medal/pic", methods=["GET", "POST"])
async def fetch_special_medal(item: IName):
    img_bytes = await ATRIproxy.format_special_medal(item.qq_id, item.osuname)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/png")
    else:
        return str(img_bytes)


@app.api_route("/qq/medal/update", methods=["GET", "POST"])
async def update_medals():
    result = await ATRIproxy.format_download_medal()
    return str(result)


@app.api_route("/job/token", methods=["GET", "POST"])
def job_fetch_token():
    result = ATRIproxy.format_token()
    return str(result)


@app.api_route("/job/shift", methods=["GET", "POST"])
def job_shift_database():
    result = ATRIproxy.format_job_shift_database()
    return str(result)


@app.api_route("/job/updategroup", methods=["GET", "POST"])
async def job_fetch_group_info(item: ItemN):
    result = ATRIproxy.format_job_update_group_list(
        item.group_id, item.group_member_list
    )
    return str(result)


@app.api_route("/job/compress", methods=["GET", "POST"])
def job_compress_score_database():
    result = ATRIproxy.format_job_compress_score_database()
    return str(result)


@app.api_route("/job/update_info_all", methods=["GET", "POST"])
async def job_update_info_all():
    result = await ATRIproxy.format_job_update_all_users_info()
    return str(result)


@app.api_route("/job/update_bp_all", methods=["GET", "POST"])
async def job_update_info_all():
    result = await ATRIproxy.format_job_update_all_users_bp()
    return str(result)


@app.api_route("/job/update_info_bind", methods=["GET", "POST"])
async def job_update_info_all():
    result = await ATRIproxy.format_job_update_all_bind_users_info()
    return str(result)


@app.api_route("/job/update_bp_bind", methods=["GET", "POST"])
async def job_update_bp_all():
    result = await ATRIproxy.format_job_update_all_bind_users_bp()
    return str(result)


@app.api_route("/qq/test1", methods=["GET", "POST"])
async def fetch_test1(item: IName):
    result = await ATRIproxy.format_test1(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/qq/test2", methods=["GET", "POST"])
async def fetch_test2(item: IName):
    result = await ATRIproxy.format_test2(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/qq/rctpp", methods=["GET", "POST"])
async def fetch_rctpp(item: IName):
    img_bytes = await ATRIproxy.format_rctpp(item.qq_id, item.osuname, item.index)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/rctpp2", methods=["GET", "POST"])
async def fetch_rctpp2(item: IName):
    result = await ATRIproxy.format_rctpp2(item.qq_id, item.osuname, item.index)
    return str(result)


@app.api_route("/qq/bind", methods=["GET", "POST"])
async def fetch_bind(item: IName):
    result = await ATRIproxy.format_bind(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/qq/brkup", methods=["GET", "POST"])
async def fetch_brk_up(item: IName):
    # Cache logic and cleanup moved to ATRIproxy.format_brk_up
    result = await ATRIproxy.format_brk_up(
        item.qq_id, item.osuname, item.beatmap_id, item.group_id
    )

    if result["status"] == "cached":
        return f"请求太快啦，请{result['remaining_seconds']}s后再试试"
    elif result["status"] == "success":
        return str(result["result"])
    else:
        # Handle other potential statuses or errors from ATRIproxy
        return str(result)  # Or a more specific error message


@app.api_route("/qq/brk", methods=["GET", "POST"])
async def fetch_brk(item: IName):
    img_bytes = await ATRIproxy.format_brk(
        item.qq_id,
        item.osuname,
        item.beatmap_id,
        item.group_id,
        item.mods_list,
        item.is_old,
    )
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/bd", methods=["GET", "POST"])
async def fetch_bd(item: IName):
    img_bytes = await ATRIproxy.format_bd(
        item.qq_id, item.osuname, item.beatmap_id, item.group_id, item.mods_list
    )
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/update", methods=["GET", "POST"])
async def fetch_update_avatar(item: IName):
    result = await ATRIproxy.format_update_avatar(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/qq/brk/pr", methods=["GET", "POST"])
async def jobs(item: IName):
    img_bytes = await ATRIproxy.format_brkpr(
        item.qq_id, item.osuname, item.group_id, item.index, item.is_old
    )
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/pr", methods=["GET", "POST"])
async def fetch_pr(item: IName):
    img_bytes = await ATRIproxy.format_pr(item.qq_id, item.osuname)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/re", methods=["GET", "POST"])
async def fetch_re(item: IName):
    img_bytes = await ATRIproxy.format_re(item.qq_id, item.osuname)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/tdba", methods=["GET", "POST"])
async def fetch_tdba(item: IName):
    img_bytes = await ATRIproxy.format_tdba(item.qq_id, item.osuname)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/tdbasim", methods=["GET", "POST"])
async def fetch_tdbasim(item: IName):
    result = await ATRIproxy.format_tdba_sim(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/qq/pttpp", methods=["GET", "POST"])
async def fetch_pttpp(item: IName):
    result = await ATRIproxy.format_pttpp(item.qq_id, item.osuname, item.pp_range)
    return str(result)


@app.api_route("/qq/addpp", methods=["GET", "POST"])
async def fetch_addpp(item: IName):
    result = await ATRIproxy.format_addpp(item.qq_id, item.osuname, item.pp_lists)
    return str(result)


@app.api_route("/whatif_backrank", methods=["GET", "POST"])
async def fetch_rank(item: ItemN):
    result = await ATRIproxy.format_calculate_rank(item.pp)
    return str(result)


@app.api_route("/whatif_backpp", methods=["GET", "POST"])
async def fetch_pp(item: ItemN):
    result = await ATRIproxy.format_calculate_pp(item.rank)
    return str(result)


@app.api_route("/qq/choke", methods=["GET", "POST"])
async def fetch_choke(item: IName):
    result = await ATRIproxy.format_choke(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/qq/bpsim", methods=["GET", "POST"])
async def fetch_bpsim(item: IName):
    result = await ATRIproxy.format_bpsim(item.qq_id, item.osuname, item.pp_range)
    return str(result)


@app.api_route("/qq/replay", methods=["GET", "POST"])
async def fetch_replay_similarity(item: IName):
    result = await ATRIproxy.format_replay_similarity(
        item.qq_id, item.vs_qq_id, item.osuname, item.vsname
    )
    return str(result)


@app.api_route("/qq/replaygroup", methods=["GET", "POST"])
async def fetch_group_replay_similarity(item: IName):
    result = await ATRIproxy.format_group_replay_similarity(
        item.qq_id, item.group_id, item.osuname, item.group_member_list
    )
    return str(result)


@app.api_route("/qq/joindate", methods=["GET", "POST"])
async def fetch_joindate(item: IName):
    result = await ATRIproxy.format_joindate(
        item.qq_id, item.group_id, item.osuname, item.pp_range, item.group_member_list
    )
    return str(result)


@app.api_route("/qq/grouppp", methods=["GET", "POST"])
async def fetch_grouppp(item: IName):
    index = item.index if "index" in item.model_fields_set else 0
    result = await ATRIproxy.format_grouppp(
        item.qq_id, item.group_id, item.osuname, item.group_member_list, index
    )
    return str(result)


@app.api_route("/qq/grouppp/draw", methods=["GET", "POST"])
async def fetch_grouppp_draw(item: IName):
    img_bytes = await ATRIproxy.format_grouppp_draw(
        item.qq_id, item.group_id, item.osuname, item.group_member_list
    )
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/png")
    else:
        return str(img_bytes)


@app.api_route("/qq/yearly", methods=["GET", "POST"])
async def fetch_yearly(item: IName):
    async with yearly_user_semaphore:
        img_bytes = await ATRIproxy.format_yearly(item.qq_id, item.osuname)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/yearly/refresh", methods=["GET", "POST"])
async def refresh_yearly(item: IName):
    async with yearly_user_semaphore:
        img_bytes = await ATRIproxy.refresh_yearly(item.qq_id, item.osuname)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/yearly/group", methods=["GET", "POST"])
async def fetch_yearly_group(item: ItemN):
    async with yearly_group_semaphore:
        img_bytes = await ATRIproxy.format_yearly_group(item.group_id)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/avgstar", methods=["GET", "POST"])
async def fetch_avgstar(item: IName):
    img_bytes = await ATRIproxy.format_avgstar(
        item.qq_id, item.osuname, item.pp_range, item.star_min, item.star_max
    )
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/avgpp", methods=["GET", "POST"])
async def fetch_avgpp(item: IName):
    result = await ATRIproxy.format_avgpp(item.qq_id, item.osuname, item.pp_range)
    return str(result)


@app.api_route("/qq/avgpt", methods=["GET", "POST"])
async def fetch_avgpt(item: IName):
    result = await ATRIproxy.format_avgpt(item.qq_id, item.osuname, item.pt_range)
    return str(result)


@app.api_route("/qq/avgtth", methods=["GET", "POST"])
async def fetch_avgtth(item: IName):
    result = await ATRIproxy.format_avgtth(item.qq_id, item.osuname, item.tth_range)
    return str(result)


@app.api_route("/qq/finddiff", methods=["GET", "POST"])
async def fetch_finddiff(item: ItemN):
    result = await ATRIproxy.format_finddiff(item.group_id, item.group_member_list)
    return str(result)


@app.api_route("/qq/finddiff/details", methods=["GET", "POST"])
async def fetch_finddiff_details(item: IName):
    result = await ATRIproxy.format_finddiff_details(item.qq_id, item.osuname)
    return str(result)


@app.api_route("/qq/activity", methods=["GET", "POST"])
async def fetch_activity(item: ItemN):
    img_bytes = await ATRIproxy.format_activity(item.group_id, item.group_member_list)
    if type(img_bytes) is BytesIO:
        return StreamingResponse(img_bytes, media_type="image/jpeg")
    else:
        return str(img_bytes)


@app.api_route("/qq/changelog/draw", methods=["GET", "POST"])
async def fetch_changelog_draw(item: ItemN):
    async with changelog_draw_route_semaphore:
        img_bytes = await ATRIproxy.format_changelog_draw(
            item.stream_name, item.index, item.cache
        )
        if type(img_bytes) is BytesIO:
            return StreamingResponse(img_bytes, media_type="image/jpeg")
        else:
            return str(img_bytes)


@app.api_route("/qq/changelog", methods=["GET", "POST"])
async def fetch_changelog(item: ItemN):
    result = await ATRIproxy.format_changelog_status(item.stream_name)
    return str(result)


@app.api_route("/job/update_bind_all", methods=["GET", "POST"])
async def job_update_bind_all():
    task1 = await ATRIproxy.format_job_update_all_bind_users_bp()
    # 延迟1min
    await asyncio.sleep(60)
    task2 = await ATRIproxy.format_job_update_all_bind_users_info()
    return str(task1 + task2)


async def job_update_medals():
    try:
        result = await ATRIproxy.format_download_medal()
        logging.info(f"定时更新 medal 数据完成: {result}")
    except Exception as e:
        logging.error(f"定时更新 medal 数据失败: {type(e)} {e}")


if __name__ == "__main__":
    uvicorn.run(
        "main:app", host="0.0.0.0", port=8008, reload=True, timeout_keep_alive=120
    )
