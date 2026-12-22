import asyncio
from functools import wraps
import time

# 在文件顶部添加以下代码

def throttle(seconds=300):
    def decorator(func):
        last_run = 0
        running = False
        results = None

        @wraps(func)
        async def wrapper(*args, **kwargs):
            nonlocal last_run, running, results

            current_time = time.time()
            if current_time - last_run < seconds:
                if running:
                    # 如果函数正在运行,等待它完成并返回结果
                    while running:
                        await asyncio.sleep(0.1)
                    return "success"
                elif results is not None:
                    # 如果在冷却时间内且有之前的结果,直接返回"success"
                    return "success"

            if not running:
                running = True
                last_run = current_time
                results = None
                try:
                    results = await func(*args, **kwargs)
                finally:
                    running = False

            return results

        return wrapper
    return decorator

from ATRIlib.API.rate_limiter import PRIORITY_LOW, priority_context
from ATRIlib.TASKS.Jobs import multi_update_users_info_async,multi_update_users_bps_async
from ATRIlib.DB.Mongodb import (
    beijing_day_start_utc,
    db_bind,
    db_bp,
    db_cn1000,
    db_user,
    parse_api_utc,
)
from ATRIlib.DB.pipeline_compress_score import remove_non_max_score_docs
from ATRIlib.DB.pipeline_shiftdatabase import pipeline_shiftdatabase
from ATRIlib.DB.pipeline_getgroupusers import get_group_users_id_list
from ATRIlib.Manager.CN1000Manager import get_remaining_cn1000_user_ids_for_bp, sync_cn1000

import datetime

# 更新所有用户信息
@throttle()
async def job_update_all_user_info():
    all_bind_users = db_user.find('')
    users_id_list = []

    for i in all_bind_users:
        users_id_list.append(i['id'])

    with priority_context(PRIORITY_LOW):
        raw = await multi_update_users_info_async(users_id_list)

    return raw

# 更新所有用户bps
@throttle()
async def job_update_all_user_bp():
    all_bind_users = db_user.find('')
    users_id_list = []

    for i in all_bind_users:
        users_id_list.append(i['id'])

    with priority_context(PRIORITY_LOW):
        raw = await multi_update_users_bps_async(users_id_list)

    return raw

# 优先刷新非 CN#1000 且已认证(verify=True)玩家 info，确保 BP1 入队校验使用最新总 PP
@throttle()
async def job_update_verified_non_cn1000_info(force=False):
    verified_ids = list(
        dict.fromkeys(
            int(d['user_id'])
            for d in db_bind.find({'verify': True})
            if d.get('user_id')
        )
    )
    if not verified_ids:
        return '非CN1000已认证用户info待更新0个'
    cn1000_ids = {
        int(d['user_id'])
        for d in db_cn1000.collection.find({'active': True}, {'user_id': 1})
        if d.get('user_id')
    }
    target_ids = [uid for uid in verified_ids if uid not in cn1000_ids]
    if not target_ids:
        return '非CN1000已认证用户info待更新0个'
    with priority_context(PRIORITY_LOW):
        raw = await multi_update_users_info_async(target_ids)
    return f'[VerifiedInfo] {raw}'


# 更新所有绑定用户信息
@throttle()
async def job_update_all_bind_user_info(force=False):
    all_bind_users = db_bind.find({})
    users_id_list = list(
        dict.fromkeys(i['user_id'] for i in all_bind_users if i.get('user_id'))
    )

    skipped = 0
    if not force and users_id_list:
        cutoff_utc = beijing_day_start_utc()
        updated_ids = set()
        for d in db_user.collection.find(
            {'id': {'$in': users_id_list}},
            {'id': 1, 'updated_at': 1},
        ):
            upd_dt = parse_api_utc(d.get('updated_at'))
            if d.get('id') and upd_dt is not None and upd_dt >= cutoff_utc:
                updated_ids.add(int(d['id']))
        pending_ids = [uid for uid in users_id_list if uid not in updated_ids]
        skipped = len(users_id_list) - len(pending_ids)
        users_id_list = pending_ids

    if not users_id_list:
        return f'共遍历0个用户info\n跳过今日已更新{skipped}个'

    with priority_context(PRIORITY_LOW):
        raw = await multi_update_users_info_async(users_id_list)
    if skipped:
        raw += f'\n跳过今日已更新{skipped}个'
    return raw


# 更新所有绑定用户bps（优先更新 bind 用户，自动跳过今日已更新用户）
@throttle()
async def job_update_all_bind_user_bps(force=False):
    all_bind_users = db_bind.find({})
    users_id_list = list(
        dict.fromkeys(i['user_id'] for i in all_bind_users if i.get('user_id'))
    )

    skipped = 0
    if not force and users_id_list:
        cutoff_utc = beijing_day_start_utc()
        updated_ids = set()
        for d in db_bp.collection.find(
            {'id': {'$in': users_id_list}},
            {'id': 1, 'updated_at': 1},
        ):
            upd_dt = parse_api_utc(d.get('updated_at'))
            if d.get('id') and upd_dt is not None and upd_dt >= cutoff_utc:
                updated_ids.add(int(d['id']))
        pending_ids = [uid for uid in users_id_list if uid not in updated_ids]
        skipped = len(users_id_list) - len(pending_ids)
        users_id_list = pending_ids

    if not users_id_list:
        return f'共遍历0个用户bp\n跳过今日已更新{skipped}个'

    with priority_context(PRIORITY_LOW):
        raw = await multi_update_users_bps_async(users_id_list)
    if skipped:
        raw += f'\n跳过今日已更新{skipped}个'
    return raw


# 增量补刷剩余 CN#1000 玩家 BPs（自动跳过 bind 阶段或今日已更新玩家）
@throttle()
async def job_update_cn1000_remaining_bps(force=False):
    remaining_ids = get_remaining_cn1000_user_ids_for_bp(force=force)
    if not remaining_ids:
        return 'CN#1000 剩余待更新用户为 0 个'
    with priority_context(PRIORITY_LOW):
        raw = await multi_update_users_bps_async(remaining_ids)
    return f'[CN1000增量] {raw}'


# 同步 CN#1000 榜单（默认滚页校准 #1000 边界）
async def job_sync_cn1000(full_refresh=False):
    with priority_context(PRIORITY_LOW):
        return await sync_cn1000(full_refresh=full_refresh)

# 更新群里用户的bps
@throttle()
async def job_update_group_user_bps(group_id):
    
    users_id_list = get_group_users_id_list(group_id)

    with priority_context(PRIORITY_LOW):
        raw = await multi_update_users_bps_async(users_id_list)

    return raw

# 更新群里用户信息
@throttle()
async def job_update_group_user_info(group_id):

    users_id_list = get_group_users_id_list(group_id)

    with priority_context(PRIORITY_LOW):
        raw = await multi_update_users_info_async(users_id_list)

    return raw

# 压缩score数据库
def job_compress_score_database():

    start_time = datetime.datetime.now()

    raw = remove_non_max_score_docs()

    end_time = datetime.datetime.now()

    dict = {}

    diff_time = end_time - start_time

    dict['diff_time'] = diff_time
    dict['count'] = raw

    return dict

# 转移数据库
def job_shift_database():

    raw = pipeline_shiftdatabase()

    return raw