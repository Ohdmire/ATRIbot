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
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel
from six import BytesIO

import ATRIproxy
from ATRIlib.Config import config as app_config
from ATRIlib.Config import path_config
from ATRIlib.DB.Mongodb import (
    ensure_render_and_cn1000_indexes,
    latest_beijing_schedule_utc,
    utc_now,
)
from ATRIlib.DB.pipeline_yearly import BEIJING_TZ, precompute_yearly_stats_if_open
from ATRIlib.Manager.OAuthManager import create_osu_oauth_login
from ATRIlib.oauth_public import build_oauth_public_app, render_oauth_callback_html
from ATRIlib.Manager.RenderQueueManager import (
    advance_watermark_date,
    claim_render_task,
    complete_render_task,
    get_render_queue_status,
    get_watermark,
    heartbeat_render_task,
    list_daily_issues,
    lookup_score_for_render,
    reclaim_expired_render_tasks,
    register_wake_url,
    requeue_task,
    rescan_cached_bp1_for_watermark,
    skip_render_task,
    update_watermark,
    verify_and_advance_watermark,
)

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


class RenderClaimBody(BaseModel):
    worker_id: str
    wake_url: Optional[str] = None


class RenderHeartbeatBody(BaseModel):
    score_id: int
    worker_id: str
    progress: Optional[str] = None


class RenderCompleteBody(BaseModel):
    score_id: int
    worker_id: Optional[str] = None
    bvid: Optional[str] = None
    aid: Optional[int] = None
    video_url: Optional[str] = None
    upload_status: Optional[str] = None
    render_duration_sec: Optional[float] = None
    extra: Optional[dict] = None


class RenderSkipBody(BaseModel):
    score_id: int
    skip_reason: str
    error_detail: Optional[str] = ""
    worker_id: Optional[str] = None


class RenderRequeueBody(BaseModel):
    score_id: int


class WatermarkPatchBody(BaseModel):
    watermark_date: Optional[str] = None
    max_rendering: Optional[int] = None
    lease_seconds: Optional[int] = None
    max_attempts: Optional[int] = None


def _verify_render_token(request: Request):
    expected = app_config.render_api_token
    if not expected:
        return
    header_token = request.headers.get("X-Render-Token", "")
    auth = request.headers.get("Authorization", "")
    bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if header_token != expected and bearer != expected:
        raise HTTPException(status_code=401, detail="Invalid render API token")


async def job_sync_cn1000_scheduled():
    try:
        result = await ATRIproxy.format_job_sync_cn1000(full_refresh=True)
        logging.info(f"定时同步 CN#1000 完成: {result}")
    except Exception as e:
        logging.error(f"定时同步 CN#1000 失败: {type(e)} {e}")


async def job_catchup_eligible_bp_scheduled():
    try:
        result = await ATRIproxy.format_job_catchup_eligible_bp()
        logging.info(f"定时补漏 CN#1000+高PP认证玩家 BP 完成: {result}")
    except Exception as e:
        logging.error(f"定时补漏 CN#1000+高PP认证玩家 BP 失败: {type(e)} {e}")
    try:
        wm_res = verify_and_advance_watermark(
            latest_beijing_schedule_utc(4, 2),
            force_advance_on_issue=True,
        )
        if wm_res.get("recorded_issue"):
            logging.error(
                f"06:00 补漏后仍存在未更新项，已记录当天问题并推进水位线: {wm_res.get('issue')}"
            )
        else:
            logging.info(
                f"06:00 补漏校验全部通过，日期水位线: {wm_res['watermark'].get('watermark_date')}"
            )
    except Exception as e:
        logging.warning(f"06:00 校验/推进水位线失败: {type(e)} {e}")


def build_yearly_precompute_trigger():
    return OrTrigger(
        [
            CronTrigger(
                month=12,
                day="24-31",
                hour=8,
                minute=30,
                timezone=BEIJING_TZ,
            ),
            CronTrigger(
                month=1,
                day=1,
                hour=8,
                minute=30,
                timezone=BEIJING_TZ,
            ),
        ]
    )


def job_precompute_yearly_stats_scheduled(workers=2):
    return precompute_yearly_stats_if_open(workers=workers)


async def job_reclaim_expired_render_tasks():
    try:
        result = reclaim_expired_render_tasks()
        if result.get("requeued") or result.get("skipped"):
            logging.info(f"渲染租约看门狗回收: {result}")
    except Exception as e:
        logging.error(f"渲染租约看门狗异常: {type(e)} {e}")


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

    try:
        ensure_render_and_cn1000_indexes()
    except Exception as e:
        logging.warning(f"建立 cn1000/render 索引失败: {type(e)} {e}")

    try:
        await ATRIproxy.format_token_async()
        logging.info("osu! API v2 token 预热成功")
    except Exception as e:
        logging.warning(f"启动时预热 osu! API token 失败（将在首次请求时重试）: {type(e)} {e}")

    scheduler.add_job(
        job_fetch_token,
        trigger="interval",
        seconds=3600,
        max_instances=1,
        coalesce=True,
    )  # 定时获取token
    scheduler.add_job(
        job_sync_cn1000_scheduled,
        trigger="cron",
        hour=3,
        minute=50,
        max_instances=1,
        coalesce=True,
    )  # 定时滚页校准 CN#1000 榜单与水位线
    scheduler.add_job(
        job_shift_database,
        trigger="cron",
        hour=4,
        max_instances=1,
        coalesce=True,
    )  # 定时转移数据库
    scheduler.add_job(
        job_update_bind_all,
        trigger="cron",
        hour=4,
        minute=2,
        max_instances=1,
        coalesce=True,
    )  # 定时更新绑定用户所有（优先 bind，再增量补刷剩余 CN#1000）
    scheduler.add_job(
        job_update_medals,
        trigger="cron",
        hour=4,
        minute=10,
        max_instances=1,
        coalesce=True,
    )  # 每天定时更新medal数据
    scheduler.add_job(
        job_catchup_eligible_bp_scheduled,
        trigger="cron",
        hour=6,
        minute=0,
        max_instances=1,
        coalesce=True,
    )  # 每天 06:00 补漏 CN#1000 + (verify 且 pp > cn1000) 在 04:02 主更新中因网络异常漏掉的玩家
    scheduler.add_job(
        job_reclaim_expired_render_tasks,
        trigger="interval",
        minutes=5,
        max_instances=1,
        coalesce=True,
    )  # 5分钟看门狗回收超时渲染租约
    scheduler.add_job(
        ATRIproxy.cleanup_brk_cache,
        trigger="interval",
        hours=1,
        max_instances=1,
        coalesce=True,
    )  # 定时清理brk缓存
    scheduler.add_job(
        job_precompute_yearly_stats_scheduled,
        trigger=build_yearly_precompute_trigger(),
        kwargs={"workers": 2},
        max_instances=1,
        coalesce=True,
    )  # 仅在每年12月24日-次年1月1日每天08:30预计算绑定用户的年度统计，1月1日完成最终汇总后不再执行
    scheduler.start()

    oauth_server = None
    oauth_task = None
    if app_config.oauth_public_port > 0:
        oauth_app = build_oauth_public_app()
        oauth_server = uvicorn.Server(
            uvicorn.Config(
                oauth_app,
                host=app_config.oauth_public_host,
                port=app_config.oauth_public_port,
                log_level="info",
            )
        )
        oauth_server.install_signal_handlers = lambda: None
        oauth_task = asyncio.create_task(oauth_server.serve())
        logging.info(
            f"OAuth 隔离回调服务已启动: http://{app_config.oauth_public_host}:{app_config.oauth_public_port}"
        )

    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
        from ATRIlib.API import PPYapiv2

        try:
            await PPYapiv2.close_client()
        except Exception as e:
            logging.warning(f"关闭 osu! API 客户端异常: {type(e)} {e}")
        if oauth_server is not None and oauth_task is not None:
            oauth_server.should_exit = True
            try:
                await oauth_task
            except Exception as e:
                logging.warning(f"关闭 OAuth 隔离回调服务异常: {type(e)} {e}")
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
async def job_fetch_token():
    result = await ATRIproxy.format_token_async()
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
    run_started_utc = utc_now().replace(microsecond=0)
    task0 = await ATRIproxy.format_job_update_verified_non_cn1000_info()
    task1 = await ATRIproxy.format_job_update_all_bind_users_bp(cutoff_utc=run_started_utc)
    # 延迟30s 后增量补刷剩余 CN#1000 玩家 BP（自动跳过本次更新启动后已更新用户）
    await asyncio.sleep(30)
    task2 = await ATRIproxy.format_job_update_cn1000_remaining_bp(cutoff_utc=run_started_utc)
    try:
        wm_res = verify_and_advance_watermark(run_started_utc, force_advance_on_issue=False)
        if wm_res.get("advanced"):
            logging.info(
                f"主更新全部完成，日期水位线已推进至: {wm_res['watermark'].get('watermark_date')}"
            )
        else:
            logging.warning(
                f"主更新存在未完成项({wm_res['status'].get('reasons')})，暂缓推进水位线，等待 06:00 补漏"
            )
    except Exception as e:
        logging.warning(f"校验/推进日期水位线失败: {type(e)} {e}")
    # 延迟1min 后再刷新全量绑定用户 info（自动跳过本次更新启动后已更新用户，避免拖慢 BP1 入队）
    await asyncio.sleep(60)
    task3 = await ATRIproxy.format_job_update_all_bind_users_info(cutoff_utc=run_started_utc)
    return "\n".join([str(task0), str(task1), str(task2), str(task3)])


@app.post("/job/sync_cn1000", dependencies=[Depends(_verify_render_token)])
async def trigger_sync_cn1000(full: bool = False):
    try:
        result = await ATRIproxy.format_job_sync_cn1000(full_refresh=full)
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return JSONResponse(result)


@app.post("/job/update_cn1000_bp", dependencies=[Depends(_verify_render_token)])
async def trigger_update_cn1000_bp(force: bool = False):
    result = await ATRIproxy.format_job_update_cn1000_remaining_bp(force=force)
    return JSONResponse({"result": result})


@app.post("/job/catchup_eligible_bp", dependencies=[Depends(_verify_render_token)])
async def trigger_catchup_eligible_bp(force: bool = False):
    result = await ATRIproxy.format_job_catchup_eligible_bp(force=force)
    wm_res = verify_and_advance_watermark(
        latest_beijing_schedule_utc(4, 2),
        force_advance_on_issue=False,
    )
    return JSONResponse({"result": result, "watermark_check": wm_res})


@app.get("/oauth/osu/login")
async def oauth_osu_login(qq_id: int, redirect: bool = False):
    try:
        res = create_osu_oauth_login(qq_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if redirect:
        return RedirectResponse(url=res["auth_url"])
    return JSONResponse(res)


@app.get("/oauth/osu/callback", response_class=HTMLResponse)
async def oauth_osu_callback(code: str = "", state: str = ""):
    return await render_oauth_callback_html(code=code, state=state)


@app.api_route("/qq/verify", methods=["GET", "POST"])
async def qq_verify(item: IName):
    result = await ATRIproxy.format_qq_verify(item.qq_id)
    return str(result)


@app.api_route("/qq/bp1/check", methods=["GET", "POST"])
async def qq_bp1_check(item: IName):
    result = await ATRIproxy.format_check_my_bp1(item.qq_id, item.osuname)
    return str(result)


@app.post("/render/claim", dependencies=[Depends(_verify_render_token)])
async def render_claim(body: RenderClaimBody):
    if body.wake_url:
        register_wake_url(body.wake_url)
    task, reason = claim_render_task(body.worker_id)
    if task is None:
        return JSONResponse({"task": None, "reason": reason})
    if "_id" in task:
        task = {**task, "id": task.pop("_id")}
    return JSONResponse({"task": task, "reason": reason})


@app.post("/render/heartbeat", dependencies=[Depends(_verify_render_token)])
async def render_heartbeat(body: RenderHeartbeatBody):
    doc = heartbeat_render_task(body.score_id, body.worker_id, body.progress)
    if doc is None:
        raise HTTPException(status_code=404, detail="Rendering task not found for worker")
    return JSONResponse({"ok": True, "score_id": body.score_id, "lease_until": doc.get("lease_until")})


@app.post("/render/complete", dependencies=[Depends(_verify_render_token)])
async def render_complete(body: RenderCompleteBody):
    doc = complete_render_task(body.score_id, body.model_dump())
    if doc is None:
        raise HTTPException(status_code=404, detail="Task not found in render_rendering or render_done")
    return JSONResponse({"ok": True, "score_id": body.score_id, "bvid": doc.get("bvid")})


@app.post("/render/skip", dependencies=[Depends(_verify_render_token)])
async def render_skip(body: RenderSkipBody):
    doc = skip_render_task(
        body.score_id,
        skip_reason=body.skip_reason,
        error_detail=body.error_detail or "",
        worker_id=body.worker_id,
    )
    if doc is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return JSONResponse({"ok": True, "score_id": body.score_id, "skip_reason": doc.get("skip_reason")})


@app.post("/render/requeue", dependencies=[Depends(_verify_render_token)])
async def render_requeue(body: RenderRequeueBody):
    doc = requeue_task(body.score_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Task not found in render_skip")
    return JSONResponse({"ok": True, "score_id": body.score_id})


@app.post("/render/reclaim", dependencies=[Depends(_verify_render_token)])
async def render_reclaim():
    return JSONResponse(reclaim_expired_render_tasks())


@app.get("/render/status", dependencies=[Depends(_verify_render_token)])
async def render_status(limit: int = 20):
    return JSONResponse(get_render_queue_status(limit=max(1, min(limit, 100))))


@app.get("/render/daily-issues", dependencies=[Depends(_verify_render_token)])
async def render_daily_issues(unresolved_only: bool = False, limit: int = 20):
    return JSONResponse(
        {"issues": list_daily_issues(limit=max(1, min(limit, 100)), unresolved_only=unresolved_only)}
    )


@app.get("/render/watermark", dependencies=[Depends(_verify_render_token)])
async def render_watermark_get():
    wm = get_watermark()
    wm.pop("_id", None)
    return JSONResponse(wm)


@app.post("/render/watermark", dependencies=[Depends(_verify_render_token)])
async def render_watermark_update(body: WatermarkPatchBody):
    patch = body.model_dump(exclude_none=True)
    try:
        wm = update_watermark(patch)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid watermark value: {e}")
    wm.pop("_id", None)
    if "watermark_date" in patch:
        try:
            wm["scan"] = await rescan_cached_bp1_for_watermark(wm.get("watermark_date"))
        except Exception as e:
            logging.warning(f"更新水位线后补扫缓存 BP1 失败: {type(e)} {e}")
            wm["scan_error"] = str(e)
    return JSONResponse(wm)


@app.post("/render/rescan-watermark", dependencies=[Depends(_verify_render_token)])
async def render_rescan_watermark():
    try:
        res = await rescan_cached_bp1_for_watermark()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    return JSONResponse(res)


@app.get("/render/score/{score_id}", dependencies=[Depends(_verify_render_token)])
async def render_score_lookup(score_id: int):
    try:
        task, source = await lookup_score_for_render(score_id)
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))
    if task is None:
        raise HTTPException(status_code=404, detail=f"score {score_id} not found")
    return JSONResponse({"source": source, "task": task})


@app.get("/render/replay/{score_id}", dependencies=[Depends(_verify_render_token)])
async def render_replay_download(score_id: int):
    replay_path = path_config.replay_path / f"{score_id}.osr"
    if replay_path.exists() and replay_path.stat().st_size > 0:
        return FileResponse(
            replay_path,
            media_type="application/octet-stream",
            filename=f"{score_id}.osr",
        )
    try:
        from ATRIlib.API import PPYapiv2
        from ATRIlib.TOOLS.Download import download_replay_file

        await download_replay_file(
            score_id,
            replay_path,
            app_config.osu_token,
            bearer_token=PPYapiv2.token,
        )
    except Exception as e:
        err_msg = str(e)
        if "没有可下载 replay" in err_msg or "404" in err_msg:
            raise HTTPException(status_code=404, detail=err_msg)
        raise HTTPException(status_code=502, detail=err_msg)
    return FileResponse(
        replay_path,
        media_type="application/octet-stream",
        filename=f"{score_id}.osr",
    )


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
