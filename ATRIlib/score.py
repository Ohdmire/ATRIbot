from ATRIlib.API.PPYapiv2 import (
    get_user_passrecent_info,
    get_user_recent_info,
    get_user_scores_info,
)
from ATRIlib.PP.Rosu import (
    calculate_pp_if_all,
    fetch_beatmap_file_async_one,
    is_lazer_score,
)
from ATRIlib.DRAW.draw_pr_html import draw_pr_html
from ATRIlib.Manager.ScoreManager import update_score_many


async def _draw_score_data(data):
    if "great" not in data["statistics"]:
        data["statistics"]["great"] = 0
    if "ok" not in data["statistics"]:
        data["statistics"]["ok"] = 0
    if "meh" not in data["statistics"]:
        data["statistics"]["meh"] = 0
    if "miss" not in data["statistics"]:
        data["statistics"]["miss"] = 0

    is_temp = data["beatmap"]["status"] not in ("ranked", "loved")
    await fetch_beatmap_file_async_one(
        data["beatmap"]["id"],
        Temp=is_temp,
        checksum=data["beatmap"].get("checksum"),
    )

    is_failed = data.get("passed") is False or data.get("rank") == "F"
    passed_objects = None
    if is_failed:
        stats = data["statistics"]
        passed_objects = (
            stats["great"] + stats["ok"] + stats["meh"] + stats["miss"]
        )

    ppresult = await calculate_pp_if_all(
        data["beatmap"]["id"],
        data["mods"],
        data["accuracy"] * 100,
        data["max_combo"],
        Temp=is_temp,
        statistics=data["statistics"],
        passed_objects=passed_objects,
        lazer=is_lazer_score(data),
    )

    return await draw_pr_html(data, ppresult)


async def calculate_pr_score(user_id):
    # 计算pr分数（仅pass成绩）
    data = await get_user_passrecent_info(user_id)
    if len(data) == 0:
        raise ValueError("无法找到最近游玩的成绩")
    return await _draw_score_data(data[0])


async def calculate_re_score(user_id):
    # 计算re分数（包含未pass成绩）
    data = await get_user_recent_info(user_id)
    if len(data) == 0:
        raise ValueError("无法找到最近游玩的成绩")
    return await _draw_score_data(data[0])


async def update_scores_to_db(user_id, beatmap_id):


    data = await get_user_scores_info(user_id, beatmap_id)

    update_score_many(beatmap_id,data)


async def calculate_score(user_id, beatmap_id):
    data = await get_user_scores_info(user_id, beatmap_id)
    if len(data) == 0:
        raise ValueError("无法找到该谱面游玩的成绩")
    return await _draw_score_data(data[0])