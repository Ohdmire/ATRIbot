import logging

from ATRIlib.DB.Mongodb import (
    bulk_update_db_score,
    update_db_bind,
    update_db_bp,
    update_db_user,
    update_db_user_daily,
)
from ATRIlib.DB.Mongodb import db_score, db_bp

logger = logging.getLogger(__name__)
# 更新用户信息
def update_user(userdata, record_daily=False):

    update_db_user(userdata)
    if record_daily:
        update_db_user_daily(userdata)

# 更新绑定信息
def update_bind(qq_id, userdata):

    update_db_bind(qq_id, userdata)


# 更新用户bp
def update_bp(bpdatas, run_bp1_hook: bool = True):
    if not bpdatas:
        return None
    user_id = bpdatas[0]['user']['id']
    # 使用列表推导式构建数据
    processed_bps = [{
        'id': user_id,
        'beatmap_id': bp['beatmap']['id'],
        'pp': bp['pp'],
        'ended_at': bp['ended_at'],
        'statistics': bp['statistics'],
        'max_combo': bp['max_combo'],
        'accuracy': bp['accuracy'],
        'mods': bp['mods'],
        **{k: v for k, v in bp.items() if k not in ['beatmap', 'user', 'beatmapset', 'weight']}
    } for bp in bpdatas]

    # 构建最终的 BP 数据
    final_bp_data = {
        'bps': [bp['id'] for bp in bpdatas],
        'bps_pp': [bp['pp'] for bp in bpdatas],
        'bps_beatmapid': [bp['beatmap']['id'] for bp in bpdatas],
        'bps_createdate': [bp['ended_at'] for bp in bpdatas],
        'bps_statistics': [bp['statistics'] for bp in bpdatas],
        'bps_maxcombo': [bp['max_combo'] for bp in bpdatas],
        'bps_acc': [bp['accuracy'] for bp in bpdatas],
        'bps_mods': [bp['mods'] for bp in bpdatas],
        'bps_star': [bp['beatmap']['difficulty_rating'] for bp in bpdatas]
    }

    # 批量更新 score 表
    bulk_update_db_score(processed_bps)

    # 更新 bp 表中的 BP 数据（并写入 updated_at / updated_date，同时回写 cn1000）
    update_db_bp(user_id, final_bp_data)

    # 顺带检查 BP1 是否进入渲染队列（零额外 API 请求，失败不影响主流程）
    if run_bp1_hook:
        try:
            from ATRIlib.Manager.RenderQueueManager import check_and_enqueue_bp1

            enqueue_res = check_and_enqueue_bp1(bpdatas[0])
            if enqueue_res.get("action") in ("enqueued", "skipped", "deferred"):
                logger.info("BP1 render hook user=%s result=%s", user_id, enqueue_res)
        except Exception as exc:
            logger.warning("BP1 render hook failed for user=%s: %s", user_id, exc)

    return final_bp_data

def get_bp_score_struct(user_id,index):
    bpstruct = db_bp.find_one({'id': user_id})
    bps_scoreids = bpstruct['bps']
    score_id = bps_scoreids[index]

    score_struct = db_score.find_one({'id': score_id})

    if "great" not in score_struct["statistics"]:
        score_struct["statistics"]["great"] = 0
    if "ok" not in score_struct["statistics"]:
        score_struct["statistics"]["ok"] = 0
    if "meh" not in score_struct["statistics"]:
        score_struct["statistics"]["meh"] = 0
    if "miss" not in score_struct["statistics"]:
        score_struct["statistics"]["miss"] = 0

    return score_struct