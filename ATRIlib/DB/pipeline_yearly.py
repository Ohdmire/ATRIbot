import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from .Mongodb import db_bind, db_group, db_score, db_user, db_yearly_stats

# 年度统计按北京时间(UTC+8)划分自然年
YEAR_TIMEZONE = "+08:00"
# 年度榜单统一长度（个人最高PP/反复Pass、群最高PP/最勤奋玩家）
TOP_LIMIT = 10
VALID_RANKS = ["XH", "X", "SH", "S", "A", "B", "C", "D"]

BEIJING_TZ = timezone(timedelta(hours=8))
# 年度总结开放窗口：北京时间每年 12 月 24 日至次年 1 月 7 日（含首尾）
YEARLY_OPEN_START = (12, 24)
YEARLY_OPEN_END = (1, 7)
# 定时预计算窗口：12 月 24 日至次年 1 月 1 日（1 月 1 日 08:30 为上一年度最终全量汇总，之后不再定时执行）
YEARLY_PRECOMPUTE_END = (1, 1)
YEARLY_CLOSED_MESSAGE = "年度总结仅在每年12月24日至次年1月7日开放哦"


def _to_beijing_time(now=None):
    if now is None:
        return datetime.now(BEIJING_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=BEIJING_TZ)
    return now.astimezone(BEIJING_TZ)


def is_yearly_open(now=None) -> bool:
    dt = _to_beijing_time(now)
    md = (dt.month, dt.day)
    return md >= YEARLY_OPEN_START or md <= YEARLY_OPEN_END


def is_yearly_precompute_open(now=None) -> bool:
    dt = _to_beijing_time(now)
    md = (dt.month, dt.day)
    return md >= YEARLY_OPEN_START or md <= YEARLY_PRECOMPUTE_END


def ensure_yearly_open(now=None) -> datetime:
    dt = _to_beijing_time(now)
    if not is_yearly_open(dt):
        raise ValueError(YEARLY_CLOSED_MESSAGE)
    return dt


def get_yearly_target_year(now=None) -> int:
    dt = _to_beijing_time(now)
    if (dt.month, dt.day) <= YEARLY_OPEN_END:
        return dt.year - 1
    return dt.year


def _current_year(now=None):
    return get_yearly_target_year(now)


def _year_range(year):
    # score 表中 ended_at 为 UTC 的 ISO 字符串 (例如 2026-01-01T00:00:00Z)
    # 北京时间的 year-01-01 00:00 等于 UTC 的 (year-1)-12-31 16:00
    start = f"{year - 1}-12-31T16:00:00"
    end = f"{year}-12-31T16:00:00"
    return start, end


def _base_stages(user_ids, year):
    start, end = _year_range(year)
    date_range = {"$gte": start, "$lt": end}

    match_stage = {
        "user_id": {"$in": user_ids},
        # 只统计pass成绩
        "passed": {"$ne": False},
        "rank": {"$ne": "F"},
    }
    if year >= 2024:
        # 2024年起成绩统一带 ended_at，直接命中 (user_id, ended_at) 复合索引
        match_stage["ended_at"] = date_range
    else:
        match_stage["$or"] = [
            {"ended_at": date_range},
            {"ended_at": {"$exists": False}, "created_at": date_range},
        ]

    return [
        {"$match": match_stage},
        # 提前裁剪无关大字段(beatmap/beatmapset等)，大幅降低后续$facet内存与传输开销
        {
            "$project": {
                "_id": 0,
                "user_id": 1,
                "beatmap_id": 1,
                "pp": 1,
                "rank": 1,
                "accuracy": 1,
                "max_combo": 1,
                "mods": 1,
                "statistics": 1,
                "ended_at": 1,
                "created_at": 1,
                "build_id": 1,
                "legacy_score_id": 1,
                "legacy_total_score": 1,
            }
        },
        {
            "$addFields": {
                "y_date": {
                    "$dateFromString": {
                        "dateString": {"$ifNull": ["$ended_at", "$created_at"]},
                        "onError": None,
                        "onNull": None,
                    }
                },
                # 兼容新版 [{acronym: HD}] 与旧版 ["HD"] 两种mods格式，并提前剔除无意义的 CL 与 None
                "y_mods": {
                    "$filter": {
                        "input": {
                            "$map": {
                                "input": {"$ifNull": ["$mods", []]},
                                "as": "m",
                                "in": {
                                    "$cond": [
                                        {"$eq": [{"$type": "$$m"}, "object"]},
                                        "$$m.acronym",
                                        "$$m",
                                    ]
                                },
                            }
                        },
                        "as": "m",
                        "cond": {
                            "$and": [
                                {"$ne": ["$$m", None]},
                                {"$ne": ["$$m", ""]},
                                {"$ne": ["$$m", "CL"]},
                            ]
                        },
                    }
                },
                "y_pp": {"$ifNull": ["$pp", 0]},
                "y_miss": {
                    "$ifNull": [
                        "$statistics.miss",
                        {"$ifNull": ["$statistics.count_miss", 0]},
                    ]
                },
                "y_hits": {
                    "$add": [
                        {"$ifNull": ["$statistics.great", {"$ifNull": ["$statistics.count_300", 0]}]},
                        {"$ifNull": ["$statistics.ok", {"$ifNull": ["$statistics.count_100", 0]}]},
                        {"$ifNull": ["$statistics.meh", {"$ifNull": ["$statistics.count_50", 0]}]},
                    ]
                },
                "y_is_lazer": {
                    "$or": [
                        {"$gt": ["$build_id", 0]},
                        {
                            "$and": [
                                {"$eq": ["$legacy_total_score", 0]},
                                {"$eq": [{"$ifNull": ["$legacy_score_id", None]}, None]},
                            ]
                        },
                    ]
                },
            }
        },
    ]


def _month_facet():
    return [
        {"$match": {"y_date": {"$ne": None}}},
        {
            "$group": {
                "_id": {"$month": {"date": "$y_date", "timezone": YEAR_TIMEZONE}},
                "count": {"$sum": 1},
            }
        },
        {"$sort": {"_id": 1}},
    ]


def _rank_facet():
    return [
        {"$match": {"rank": {"$in": VALID_RANKS}}},
        {"$group": {"_id": "$rank", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}},
    ]


def _top_pp_facet(limit):
    # 管道内先按 (谱面, 排序后的 mods 组合) 去重取最高 pp，再取前 N
    return [
        {"$match": {"y_pp": {"$gt": 0}, "beatmap_id": {"$ne": None}}},
        {
            "$addFields": {
                "y_combo_mods": {
                    "$sortArray": {"input": "$y_mods", "sortBy": 1}
                }
            }
        },
        {
            "$group": {
                "_id": {"beatmap_id": "$beatmap_id", "mods": "$y_combo_mods"},
                "doc": {
                    "$top": {
                        "sortBy": {"y_pp": -1},
                        "output": {
                            "user_id": "$user_id",
                            "beatmap_id": "$beatmap_id",
                            "pp": "$y_pp",
                            "rank": "$rank",
                            "accuracy": "$accuracy",
                            "max_combo": "$max_combo",
                            "mods": "$y_mods",
                            "miss": "$y_miss",
                            "ended_at": {"$ifNull": ["$ended_at", "$created_at"]},
                        },
                    }
                },
            }
        },
        {"$sort": {"doc.pp": -1}},
        {"$limit": limit},
        {"$replaceRoot": {"newRoot": "$doc"}},
    ]


def _stats_id(user_id, year):
    return f"{user_id}_{year}"


def _user_facet():
    return {
        "summary": [
            {
                "$group": {
                    "_id": None,
                    "count": {"$sum": 1},
                    "avg_acc": {"$avg": "$accuracy"},
                    "acc_sum": {"$sum": "$accuracy"},
                    "acc_n": {"$sum": {"$cond": [{"$isNumber": "$accuracy"}, 1, 0]}},
                    "min_acc": {"$min": "$accuracy"},
                    "max_acc": {"$max": "$accuracy"},
                    "max_combo": {"$max": "$max_combo"},
                    "total_hits": {"$sum": "$y_hits"},
                    "total_miss": {"$sum": "$y_miss"},
                    "zero_miss": {
                        "$sum": {"$cond": [{"$eq": ["$y_miss", 0]}, 1, 0]}
                    },
                    "ss_count": {
                        "$sum": {"$cond": [{"$in": ["$rank", ["X", "XH"]]}, 1, 0]}
                    },
                    "lazer_count": {
                        "$sum": {"$cond": ["$y_is_lazer", 1, 0]}
                    },
                    "stable_count": {
                        "$sum": {"$cond": ["$y_is_lazer", 0, 1]}
                    },
                    "first_at": {"$min": {"$ifNull": ["$ended_at", "$created_at"]}},
                    "last_at": {"$max": {"$ifNull": ["$ended_at", "$created_at"]}},
                }
            }
        ],
        "ranks": _rank_facet(),
        "months": _month_facet(),
        "active_days": [
            {"$match": {"y_date": {"$ne": None}}},
            {
                "$group": {
                    "_id": {
                        "$dateToString": {
                            "format": "%Y-%m-%d",
                            "date": "$y_date",
                            "timezone": YEAR_TIMEZONE,
                        }
                    },
                    "count": {"$sum": 1},
                }
            },
            {"$sort": {"count": -1, "_id": 1}},
            {
                "$group": {
                    "_id": None,
                    "day_count": {"$sum": 1},
                    "most_active_day": {"$first": "$$ROOT"},
                }
            },
        ],
        "top_pp": _top_pp_facet(TOP_LIMIT),
        "most_played_maps": [
            {"$match": {"beatmap_id": {"$ne": None}}},
            {
                "$group": {
                    "_id": "$beatmap_id",
                    "count": {"$sum": 1},
                    "best_pp": {"$max": "$y_pp"},
                }
            },
            {"$sort": {"count": -1, "best_pp": -1}},
            {"$limit": TOP_LIMIT},
        ],
        "mods": [
            {"$unwind": {"path": "$y_mods", "preserveNullAndEmptyArrays": True}},
            # 排除 CL 后未开启任何 mod 的成绩统计为 NM (NoMod)
            {"$group": {"_id": {"$ifNull": ["$y_mods", "NM"]}, "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
        ],
        # 群年度要按谱面跨用户合并，这里存全量 (谱面, 次数)
        "map_counts": [
            {"$match": {"beatmap_id": {"$ne": None}}},
            {"$group": {"_id": "$beatmap_id", "count": {"$sum": 1}}},
        ],
    }


def _compute_user_yearly_pass_stats(user_id, year):
    pipeline = _base_stages([user_id], year) + [{"$facet": _user_facet()}]
    result = list(db_score.collection.aggregate(pipeline, allowDiskUse=True))
    return result[0] if result else None


def _save_user_stats(user_id, year, raw):
    maps = [
        [item["_id"], item.get("count", 0)]
        for item in raw.get("map_counts") or []
    ]
    active_info = (raw.get("active_days") or [{}])[0]
    doc = {
        "_id": _stats_id(user_id, year),
        "user_id": user_id,
        "year": year,
        "updated_at": datetime.now(BEIJING_TZ).isoformat(),
        "summary": raw.get("summary") or [],
        "unique_maps": [{"count": len(maps)}],
        "ranks": raw.get("ranks") or [],
        "months": raw.get("months") or [],
        "active_day_count": active_info.get("day_count", 0),
        "most_active_day": active_info.get("most_active_day"),
        "top_pp": raw.get("top_pp") or [],
        "most_played_maps": raw.get("most_played_maps") or [],
        "mods": raw.get("mods") or [],
        "maps": maps,
    }
    db_yearly_stats.update({"_id": doc["_id"]}, {"$set": doc})
    return doc


def refresh_user_yearly_stats(user_id, year=None):
    """重新计算某个用户指定（默认目标）年份的统计并写回，接口手动触发用。"""
    if year is None:
        year = get_yearly_target_year()
    raw = _compute_user_yearly_pass_stats(user_id, year)
    if raw is None:
        return None
    return _save_user_stats(user_id, year, raw)


def get_user_yearly_pass_stats(user_id, year=None):
    """个人年度统计：优先读预计算表，没有就现算并写回。"""
    if year is None:
        year = get_yearly_target_year()
    # maps 只有群年度合并才用得到，mods 用 $slice 在数据库侧截断前 8 条
    doc = db_yearly_stats.collection.find_one(
        {"_id": _stats_id(user_id, year)},
        {"maps": 0, "mods": {"$slice": 8}},
    )
    if doc:
        summary = doc.get("summary") or []
        if not summary or "lazer_count" in summary[0]:
            return doc
    doc = refresh_user_yearly_stats(user_id, year=year)
    if doc:
        doc = {**doc, "mods": (doc.get("mods") or [])[:8]}
    return doc


def precompute_yearly_stats(user_ids=None, workers=4, year=None):
    """预计算所有绑定用户指定（默认目标）年份的年度统计，供个人/群年度直接读取。"""
    if year is None:
        year = get_yearly_target_year()
    if user_ids is None:
        user_ids = [
            item["user_id"]
            for item in db_bind.collection.find({}, {"user_id": 1})
            if item.get("user_id")
        ]
    user_ids = list(dict.fromkeys(user_ids))
    if not user_ids:
        return 0

    logging.info(f"开始预计算 {year} 年年度统计，共 {len(user_ids)} 人")
    done = 0
    failed = 0

    def work(user_id):
        # 单个用户失败不影响整批，下次跑会自动补齐
        try:
            raw = _compute_user_yearly_pass_stats(user_id, year)
            if raw is not None:
                _save_user_stats(user_id, year, raw)
        except Exception as e:
            logging.warning(f"预计算用户 {user_id} 的 {year} 年年度统计失败: {e!r}")
            return None
        return user_id

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for result in pool.map(work, user_ids):
            done += 1
            if result is None:
                failed += 1
            if done % 200 == 0:
                logging.info(
                    f"年度统计预计算进度 {done}/{len(user_ids)}，失败 {failed}"
                )

    logging.info(f"{year} 年年度统计预计算完成，共 {done} 人，失败 {failed}")
    return done - failed


def precompute_yearly_stats_if_open(user_ids=None, workers=4, now=None):
    """仅在年度统计预计算窗口（12月24日-次年1月1日）内执行预计算。"""
    dt = _to_beijing_time(now)
    if not is_yearly_precompute_open(dt):
        logging.info("当前不在年度统计预计算时间（12月24日-次年1月1日），跳过年度统计预计算")
        return 0
    return precompute_yearly_stats(
        user_ids=user_ids,
        workers=workers,
        year=get_yearly_target_year(dt),
    )


def get_group_user_ids(group_id):

    group_info = db_group.find_one({"id": group_id})
    if not group_info:
        return []

    group_member_list = group_info.get("qq_id_list") or []

    bind_list = db_bind.find({"id": {"$in": group_member_list}})
    return list({bind["user_id"] for bind in bind_list if bind.get("user_id")})


def _load_stats(user_ids, year):
    ids = [_stats_id(uid, year) for uid in user_ids]
    # 只取合并需要的字段；群最高PP每人只需最高1条，用 $slice: 1 减少传输
    projection = {
        "_id": 1,
        "user_id": 1,
        "summary": 1,
        "months": 1,
        "ranks": 1,
        "mods": 1,
        "top_pp": {"$slice": 1},
        "maps": 1,
    }
    return {
        doc["user_id"]: doc
        for doc in db_yearly_stats.collection.find(
            {"_id": {"$in": ids}}, projection
        )
    }


def _merge_user_stats(docs):
    count = acc_sum = acc_n = total_hits = zero_miss = ss_count = 0
    lazer_count = stable_count = lazer_players = stable_players = 0
    months, ranks, mods, hot = {}, {}, {}, {}
    top_pp, top_players = [], []

    for doc in docs:
        summary = (doc.get("summary") or [{}])[0]
        user_count = summary.get("count", 0)
        user_lazer = summary.get("lazer_count") or 0
        user_stable = (
            summary["stable_count"]
            if "stable_count" in summary
            else max(0, user_count - user_lazer)
        )
        count += user_count
        acc_sum += summary.get("acc_sum") or 0
        acc_n += summary.get("acc_n") or 0
        total_hits += summary.get("total_hits") or 0
        zero_miss += summary.get("zero_miss") or 0
        ss_count += summary.get("ss_count") or 0
        lazer_count += user_lazer
        stable_count += user_stable

        for item in doc.get("months") or []:
            if item.get("_id") is not None:
                months[item["_id"]] = months.get(item["_id"], 0) + item["count"]
        for item in doc.get("ranks") or []:
            if item.get("_id") is not None:
                ranks[item["_id"]] = ranks.get(item["_id"], 0) + item["count"]
        for item in doc.get("mods") or []:
            if item.get("_id") is not None:
                mods[item["_id"]] = mods.get(item["_id"], 0) + item["count"]

        # 用户之间不重叠，按谱面累加即可得到全群精确的 pass 数和人数
        for beatmap_id, plays in doc.get("maps") or []:
            if beatmap_id is None:
                continue
            cur = hot.get(beatmap_id)
            if cur is None:
                hot[beatmap_id] = [plays, 1]
            else:
                cur[0] += plays
                cur[1] += 1

        # 每个用户 top_pp 已按 pp 降序，取第 1 条即可保证群榜每人只上榜一次
        user_top = doc.get("top_pp") or []
        if user_top:
            top_pp.append(user_top[0])
        if user_count:
            if user_lazer * 2 > user_count:
                lazer_players += 1
            else:
                stable_players += 1
            top_players.append(
                {
                    "_id": doc["user_id"],
                    "count": user_count,
                    "ss_count": summary.get("ss_count") or 0,
                }
            )

    top_pp.sort(key=lambda x: x.get("pp") or 0, reverse=True)
    top_pp = top_pp[:TOP_LIMIT]

    top_players.sort(key=lambda x: (-x["count"], x["_id"]))
    hot_maps = sorted(
        (
            {"_id": beatmap_id, "count": plays, "player_count": players}
            for beatmap_id, (plays, players) in hot.items()
        ),
        key=lambda x: (-x["player_count"], -x["count"], x["_id"]),
    )[:TOP_LIMIT]

    return {
        "summary": [
            {
                "count": count,
                "avg_acc": (acc_sum / acc_n) if acc_n else 0.0,
                "total_hits": total_hits,
                "zero_miss": zero_miss,
                "ss_count": ss_count,
                "lazer_count": lazer_count,
                "stable_count": stable_count,
                "lazer_players": lazer_players,
                "stable_players": stable_players,
            }
        ],
        "unique_maps": [{"count": len(hot)}],
        "ranks": sorted(
            ({"_id": k, "count": v} for k, v in ranks.items()),
            key=lambda x: -x["count"],
        ),
        "months": [{"_id": k, "count": months[k]} for k in sorted(months)],
        "hot_maps": hot_maps,
        "top_players": top_players,
        "top_pp": top_pp,
        "mods": [
            {"_id": k, "count": v}
            for k, v in sorted(mods.items(), key=lambda kv: -kv[1])[:8]
        ],
    }


def get_group_yearly_pass_stats(user_ids, year=None):
    user_ids = list(dict.fromkeys(user_ids))
    if not user_ids:
        return None

    if year is None:
        year = get_yearly_target_year()
    docs = _load_stats(user_ids, year)

    # 预计算表里没有的，或缺少客户端统计的旧文档，现算并补进去
    missing = [
        uid
        for uid in user_ids
        if uid not in docs
        or (
            (docs[uid].get("summary") or [])
            and "lazer_count" not in docs[uid]["summary"][0]
        )
    ]
    for user_id in missing:
        raw = _compute_user_yearly_pass_stats(user_id, year)
        if raw is not None:
            docs[user_id] = _save_user_stats(user_id, year, raw)

    if not docs:
        return None
    return _merge_user_stats(list(docs.values()))


def get_users_info(user_ids):

    users = db_user.find({"id": {"$in": list(user_ids)}})
    return {
        user["id"]: {
            "id": user["id"],
            "username": user.get("username") or str(user["id"]),
            "avatar_url": user.get("avatar_url"),
        }
        for user in users
    }
