from .Mongodb import db_bind, db_group, db_score, db_user

# 年度统计按北京时间(UTC+8)划分自然年
YEAR_TIMEZONE = "+08:00"
_indexes_ensured = False


def ensure_yearly_indexes():
    global _indexes_ensured
    if _indexes_ensured:
        return
    try:
        db_score.collection.create_index(
            [("user_id", 1), ("ended_at", 1)],
            name="idx_user_ended_at",
            background=True,
        )
        _indexes_ensured = True
    except Exception:
        pass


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
                # 兼容新版 [{acronym: HD}] 与旧版 ["HD"] 两种mods格式
                "y_mods": {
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
        {"$group": {"_id": "$rank", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}},
    ]


def _top_pp_facet(limit):
    return [
        {"$match": {"y_pp": {"$gt": 0}, "beatmap_id": {"$ne": None}}},
        {"$sort": {"y_pp": -1}},
        {"$limit": limit},
        {
            "$project": {
                "_id": 0,
                "user_id": 1,
                "beatmap_id": 1,
                "pp": "$y_pp",
                "rank": 1,
                "accuracy": 1,
                "max_combo": 1,
                "mods": "$y_mods",
                "miss": "$y_miss",
                "ended_at": {"$ifNull": ["$ended_at", "$created_at"]},
            }
        },
    ]


def get_user_yearly_pass_stats(user_id, year):
    ensure_yearly_indexes()

    pipeline = _base_stages([user_id], year) + [
        {
            "$facet": {
                "summary": [
                    {
                        "$group": {
                            "_id": None,
                            "count": {"$sum": 1},
                            "avg_acc": {"$avg": "$accuracy"},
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
                            "first_at": {"$min": {"$ifNull": ["$ended_at", "$created_at"]}},
                            "last_at": {"$max": {"$ifNull": ["$ended_at", "$created_at"]}},
                        }
                    }
                ],
                "unique_maps": [
                    {"$group": {"_id": "$beatmap_id"}},
                    {"$count": "count"},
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
                ],
                "top_pp": _top_pp_facet(5),
                "most_played_maps": [
                    {
                        "$group": {
                            "_id": "$beatmap_id",
                            "count": {"$sum": 1},
                            "best_pp": {"$max": "$y_pp"},
                        }
                    },
                    {"$sort": {"count": -1, "best_pp": -1}},
                    {"$limit": 5},
                ],
                "mods": [
                    {"$unwind": "$y_mods"},
                    # CL 是lazer转换stable成绩自带的mod，没有统计意义
                    {"$match": {"y_mods": {"$nin": ["CL", None]}}},
                    {"$group": {"_id": "$y_mods", "count": {"$sum": 1}}},
                    {"$sort": {"count": -1}},
                    {"$limit": 8},
                ],
            }
        },
    ]

    result = list(db_score.collection.aggregate(pipeline, allowDiskUse=True))
    return result[0] if result else None


def get_group_user_ids(group_id):

    group_info = db_group.find_one({"id": group_id})
    if not group_info:
        return []

    group_member_list = group_info.get("qq_id_list") or []

    bind_list = db_bind.find({"id": {"$in": group_member_list}})
    return list({bind["user_id"] for bind in bind_list if bind.get("user_id")})


def get_group_yearly_pass_stats(user_ids, year):
    ensure_yearly_indexes()

    pipeline = _base_stages(user_ids, year) + [
        {
            "$facet": {
                "summary": [
                    {
                        "$group": {
                            "_id": None,
                            "count": {"$sum": 1},
                            "avg_acc": {"$avg": "$accuracy"},
                            "total_hits": {"$sum": "$y_hits"},
                            "zero_miss": {
                                "$sum": {"$cond": [{"$eq": ["$y_miss", 0]}, 1, 0]}
                            },
                            "ss_count": {
                                "$sum": {"$cond": [{"$in": ["$rank", ["X", "XH"]]}, 1, 0]}
                            },
                        }
                    }
                ],
                "unique_maps": [
                    {"$group": {"_id": "$beatmap_id"}},
                    {"$count": "count"},
                ],
                "ranks": _rank_facet(),
                "months": _month_facet(),
                "hot_maps": [
                    {"$match": {"beatmap_id": {"$ne": None}}},
                    {
                        "$group": {
                            "_id": "$beatmap_id",
                            "players": {"$addToSet": "$user_id"},
                            "count": {"$sum": 1},
                        }
                    },
                    {
                        "$project": {
                            "count": 1,
                            "player_count": {"$size": "$players"},
                        }
                    },
                    # 按pass过的人数排序，人数相同时按pass次数排序
                    {"$sort": {"player_count": -1, "count": -1, "_id": 1}},
                    {"$limit": 5},
                ],
                "top_players": [
                    {
                        "$group": {
                            "_id": "$user_id",
                            "count": {"$sum": 1},
                            "ss_count": {
                                "$sum": {"$cond": [{"$in": ["$rank", ["X", "XH"]]}, 1, 0]}
                            },
                        }
                    },
                    {"$sort": {"count": -1, "_id": 1}},
                ],
                "top_pp": _top_pp_facet(3),
                "mods": [
                    {"$unwind": "$y_mods"},
                    {"$match": {"y_mods": {"$nin": ["CL", None]}}},
                    {"$group": {"_id": "$y_mods", "count": {"$sum": 1}}},
                    {"$sort": {"count": -1}},
                    {"$limit": 8},
                ],
            }
        },
    ]

    result = list(db_score.collection.aggregate(pipeline, allowDiskUse=True))
    return result[0] if result else None


def get_usernames(user_ids):

    users = db_user.find({"id": {"$in": list(user_ids)}})
    return {user["id"]: user.get("username", str(user["id"])) for user in users}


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
