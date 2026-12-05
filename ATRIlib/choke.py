import logging

from ATRIlib.DB.Mongodb import db_user, db_bp
from ATRIlib.TOOLS.Download import fetch_beatmap_file_async_all
from ATRIlib.pp import calculate_bonus_pp, calculate_iffcpp_one_in_bps, is_choke, WEIGHT_LIST
import numpy as np


# 计算choke pp
async def calculate_choke_pp(user_id):
    userstrct = db_user.find_one({'id': user_id})
    mypp = userstrct['statistics']['pp']
    bpstruct = db_bp.find_one({'id': user_id})
    if not bpstruct or not bpstruct.get('bps'):
        return {
            "mypp": mypp,
            "weighted_fixed_result_total_pp": mypp,
            "total_lost_pp": 0.0,
            "total_lost_pp_plus": 0.0,
            "total_lost_count": 0,
            "choke_dict": {},
        }

    bps_list = bpstruct['bps']
    bps_beatmapid_list = bpstruct['bps_beatmapid']
    bps_pp_list = bpstruct['bps_pp']

    # 提前批量下载谱面文件
    await fetch_beatmap_file_async_all(bps_beatmapid_list, Temp=False)

    fixedpp_list = []  # choke后如果fix的pp
    choke_dict = {}  # choke损失的dict
    total_lost_pp_plus = 0.0
    total_lost_count = 0

    for count in range(len(bps_list)):
        bp_pp = bps_pp_list[count] or 0.0
        try:
            calculatedppstruct = await calculate_iffcpp_one_in_bps(
                user_id, count, bpstruct=bpstruct
            )
        except Exception as exc:
            logging.warning(
                "choke 计算跳过 bp#%s (beatmap_id=%s): %s",
                count + 1,
                bps_beatmapid_list[count],
                exc,
            )
            fixedpp_list.append(bp_pp)
            continue

        actual_pp = calculatedppstruct["pp"]
        iffcpp = calculatedppstruct["iffcpp"]
        lost_pp = actual_pp - iffcpp

        if is_choke(
            user_id, count, calculatedppstruct['beatmapmaxcombo'], bpstruct=bpstruct
        ) and lost_pp < -1:
            fixedpp_list.append(bp_pp - lost_pp)
            total_lost_pp_plus += lost_pp
            choke_dict[count] = lost_pp
            total_lost_count += 1
        else:
            fixedpp_list.append(bp_pp)

    # 获取整个fixed后的加权pp（不足100条补0，超过100条截断）
    sorted_fixedpp_list = sorted(fixedpp_list, reverse=True)[:100]
    if len(sorted_fixedpp_list) < 100:
        sorted_fixedpp_list = sorted_fixedpp_list + [0.0] * (100 - len(sorted_fixedpp_list))

    fixed_original_total_pp = np.array(sorted_fixedpp_list, dtype=float)
    list_weight = np.array(WEIGHT_LIST, dtype=float)
    weighted_fixed_original_total_pp = float(np.sum(fixed_original_total_pp * list_weight))
    bonuspp = float(calculate_bonus_pp(user_id, userstruct=userstrct, bpstruct=bpstruct))
    weighted_fixed_result_total_pp = weighted_fixed_original_total_pp + bonuspp

    total_lost_pp = mypp - weighted_fixed_result_total_pp

    return {
        "mypp": mypp,
        "weighted_fixed_result_total_pp": weighted_fixed_result_total_pp,
        "total_lost_pp": total_lost_pp,
        "total_lost_pp_plus": total_lost_pp_plus,
        "total_lost_count": total_lost_count,
        "choke_dict": choke_dict,
    }
