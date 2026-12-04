import asyncio
from io import BytesIO
import logging
from datetime import datetime, timedelta, timezone

from ATRIlib.API.PPYapiv2 import get_beatmap_info
from ATRIlib.Config import path_config
from ATRIlib.DB.pipeline_yearly import (
    get_group_user_ids,
    get_group_yearly_pass_stats,
    get_user_yearly_pass_stats,
    get_users_info,
)
from ATRIlib.DRAW.draw_yearly_html import draw_yearly_group_html, draw_yearly_html
from ATRIlib.TOOLS.Download import download_avatar_async, download_cover

BEIJING_TZ = timezone(timedelta(hours=8))
RANK_ORDER = ["XH", "X", "SH", "S", "A", "B", "C", "D"]

# 谱面信息缓存，避免重复请求官网
_beatmap_info_cache = {}
# 群年度总结单日防并发重复查询锁
_group_yearly_locks = {}


def _get_group_lock(group_id, year):
    key = (group_id, year)
    lock = _group_yearly_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _group_yearly_locks[key] = lock
    return lock


def get_group_yearly_cache_path(group_id, year=None):
    year = _check_year(year)
    today = datetime.now(BEIJING_TZ).strftime("%Y%m%d")
    return path_config.yearly_result_path / f"group_{group_id}_{year}_{today}.jpg"


def _read_cached_image(cache_path):
    img_bytes = BytesIO(cache_path.read_bytes())
    img_bytes.seek(0)
    return img_bytes


def _cleanup_old_group_caches(group_id, year, keep_path):
    pattern = f"group_{group_id}_{year}_*.jpg"
    if not path_config.yearly_result_path.exists():
        return
    for old_file in path_config.yearly_result_path.glob(pattern):
        if old_file.resolve() != keep_path.resolve():
            try:
                old_file.unlink()
            except OSError as e:
                logging.warning(f"清理旧的群年度缓存失败 {old_file}: {e}")


def get_current_year():
    return datetime.now(BEIJING_TZ).year


def _check_year(year):
    current_year = get_current_year()
    if year is None:
        return current_year
    if year < 2007 or year > current_year:
        raise ValueError(f"年份需要在2007~{current_year}之间")
    return year


async def _fetch_beatmap_info(beatmap_id):
    if beatmap_id in _beatmap_info_cache:
        return _beatmap_info_cache[beatmap_id]

    try:
        data = await get_beatmap_info(beatmap_id)
    except Exception as e:
        logging.warning(f"获取谱面{beatmap_id}信息失败: {e}")
        return None

    if not data or "beatmapset" not in data:
        return None

    beatmapset = data["beatmapset"]
    info = {
        "beatmap_id": beatmap_id,
        "beatmapset_id": beatmapset.get("id"),
        "title": beatmapset.get("title_unicode") or beatmapset.get("title"),
        "artist": beatmapset.get("artist_unicode") or beatmapset.get("artist"),
        "creator": beatmapset.get("creator"),
        "version": data.get("version"),
        "star": data.get("difficulty_rating"),
        "cover_url": (beatmapset.get("covers") or {}).get("cover"),
    }
    _beatmap_info_cache[beatmap_id] = info
    return info


async def _fetch_beatmap_infos(beatmap_ids):
    beatmap_ids = list(dict.fromkeys(beatmap_ids))
    infos = await asyncio.gather(*[_fetch_beatmap_info(i) for i in beatmap_ids])
    return {beatmap_id: info for beatmap_id, info in zip(beatmap_ids, infos)}


def format_beatmap_name(info, beatmap_id):
    if not info:
        return f"b{beatmap_id}"
    return f"{info['artist']} - {info['title']} [{info['version']}]"


async def _ensure_cover(info):
    if not info or not info.get("beatmapset_id"):
        return None
    cover_file = path_config.cover_path / f"{info['beatmapset_id']}.jpg"
    if not cover_file.exists() and info.get("cover_url"):
        try:
            await download_cover(info["cover_url"], info["beatmapset_id"])
        except Exception as e:
            logging.warning(f"下载封面{info['beatmapset_id']}失败: {e}")
    return cover_file.resolve().as_uri() if cover_file.exists() else None


async def _ensure_avatar(userstruct):
    avatar_file = path_config.avatar_path / f"{userstruct['id']}.jpeg"
    if not avatar_file.exists() and userstruct.get("avatar_url"):
        try:
            await download_avatar_async([userstruct["avatar_url"]], [userstruct["id"]])
        except Exception as e:
            logging.warning(f"下载头像{userstruct['id']}失败: {e}")
    return avatar_file.resolve().as_uri() if avatar_file.exists() else None


def _month_list(months):
    month_dict = {m["_id"]: m["count"] for m in months if m.get("_id")}
    return [month_dict.get(i, 0) for i in range(1, 13)]


def _rank_list(ranks):
    rank_dict = {r["_id"]: r["count"] for r in ranks if r.get("_id")}
    return [
        {"rank": rank, "count": rank_dict.get(rank, 0)}
        for rank in RANK_ORDER
        if rank_dict.get(rank, 0) > 0
    ]


def _first(facet_list, default=None):
    return facet_list[0] if facet_list else default


def _iso_to_date(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d")
    except ValueError:
        return str(value)[:10]


async def calculate_user_yearly(userstruct, year=None):

    year = _check_year(year)
    user_id = userstruct["id"]

    raw = get_user_yearly_pass_stats(user_id, year)
    summary = _first(raw["summary"]) if raw else None

    if not summary or summary["count"] == 0:
        raise ValueError(f"没有找到{userstruct['username']}在{year}年的pass成绩哦")

    unique_maps = _first(raw["unique_maps"], {}).get("count", 0)
    active_days = raw["active_days"]
    most_active_day = _first(active_days)

    beatmap_ids = [s.get("beatmap_id") for s in raw["top_pp"] if s.get("beatmap_id")]
    beatmap_ids += [m["_id"] for m in raw["most_played_maps"] if m.get("_id")]
    infos = await _fetch_beatmap_infos(beatmap_ids)
    cover_tasks = {
        bid: _ensure_cover(infos.get(bid))
        for bid in set(beatmap_ids)
        if infos.get(bid)
    }
    covers = (
        dict(zip(cover_tasks.keys(), await asyncio.gather(*cover_tasks.values())))
        if cover_tasks
        else {}
    )

    top_pp = []
    for score in raw["top_pp"]:
        bid = score.get("beatmap_id")
        info = infos.get(bid)
        top_pp.append(
            {
                **score,
                "accuracy": (score.get("accuracy") or 0) * 100,
                "mods": [m for m in score.get("mods") or [] if m and m != "CL"],
                "info": info,
                "name": format_beatmap_name(info, bid),
                "cover_src": covers.get(bid),
                "date": _iso_to_date(score.get("ended_at")),
            }
        )

    most_played_maps = []
    for item in raw["most_played_maps"]:
        bid = item["_id"]
        info = infos.get(bid)
        most_played_maps.append(
            {
                "beatmap_id": bid,
                "count": item["count"],
                "best_pp": item.get("best_pp") or 0,
                "info": info,
                "name": format_beatmap_name(info, bid),
                "cover_src": covers.get(bid),
            }
        )

    months = _month_list(raw["months"])
    max_month_count = max(months) if months else 0
    busiest_month = months.index(max_month_count) + 1 if max_month_count else None

    data = {
        "year": year,
        "user_id": user_id,
        "username": userstruct["username"],
        "country_code": userstruct.get("country_code"),
        "avatar_src": await _ensure_avatar(userstruct),
        "hero_cover_src": next(
            (s["cover_src"] for s in top_pp if s["cover_src"]), None
        ),
        "count": summary["count"],
        "unique_maps": unique_maps,
        "avg_acc": (summary.get("avg_acc") or 0) * 100,
        "min_acc": (summary.get("min_acc") or 0) * 100,
        "max_acc": (summary.get("max_acc") or 0) * 100,
        "max_combo": summary.get("max_combo") or 0,
        "total_hits": summary.get("total_hits") or 0,
        "total_miss": summary.get("total_miss") or 0,
        "zero_miss": summary.get("zero_miss") or 0,
        "ss_count": summary.get("ss_count") or 0,
        "active_day_count": len(active_days),
        "most_active_day": most_active_day,
        "first_date": _iso_to_date(summary.get("first_at")),
        "last_date": _iso_to_date(summary.get("last_at")),
        "months": months,
        "max_month_count": max_month_count,
        "busiest_month": busiest_month,
        "ranks": _rank_list(raw["ranks"]),
        "mods": [{"mod": m["_id"], "count": m["count"]} for m in raw["mods"]],
        "top_pp": top_pp,
        "most_played_maps": most_played_maps,
    }

    output_path = path_config.yearly_result_path / f"{user_id}_{year}.jpg"
    return draw_yearly_html(data, output_path)


async def calculate_group_yearly(group_id, year=None, cache=True, before_query=None):

    year = _check_year(year)
    cache_path = get_group_yearly_cache_path(group_id, year)

    if cache and cache_path.exists():
        logging.info(f"命中本群年度总结当日缓存: {cache_path}")
        return _read_cached_image(cache_path)

    async with _get_group_lock(group_id, year):
        if cache and cache_path.exists():
            logging.info(f"命中本群年度总结当日缓存: {cache_path}")
            return _read_cached_image(cache_path)

        if before_query is not None:
            before_query()

        user_ids = get_group_user_ids(group_id)
        if not user_ids:
            raise ValueError("本群还没有绑定的玩家哦")

        raw = get_group_yearly_pass_stats(user_ids, year)
        summary = _first(raw["summary"]) if raw else None

        if not summary or summary["count"] == 0:
            raise ValueError(f"本群在{year}年还没有pass成绩哦")

        unique_maps = _first(raw["unique_maps"], {}).get("count", 0)
        top_players_raw = raw["top_players"]

        beatmap_ids = [m["_id"] for m in raw["hot_maps"] if m.get("_id")]
        beatmap_ids += [s.get("beatmap_id") for s in raw["top_pp"] if s.get("beatmap_id")]
        infos = await _fetch_beatmap_infos(beatmap_ids)

        related_user_ids = {p["_id"] for p in top_players_raw[:5]}
        related_user_ids |= {s["user_id"] for s in raw["top_pp"]}
        users_info = get_users_info(related_user_ids)

        cover_tasks = {
            bid: _ensure_cover(infos.get(bid))
            for bid in set(beatmap_ids)
            if infos.get(bid)
        }
        avatar_tasks = {
            p["_id"]: _ensure_avatar(
                users_info.get(p["_id"])
                or {"id": p["_id"], "username": str(p["_id"]), "avatar_url": None}
            )
            for p in top_players_raw[:5]
        }
        covers = (
            dict(zip(cover_tasks.keys(), await asyncio.gather(*cover_tasks.values())))
            if cover_tasks
            else {}
        )
        avatars = (
            dict(zip(avatar_tasks.keys(), await asyncio.gather(*avatar_tasks.values())))
            if avatar_tasks
            else {}
        )

        hot_maps = []
        for item in raw["hot_maps"]:
            bid = item["_id"]
            info = infos.get(bid)
            hot_maps.append(
                {
                    "beatmap_id": bid,
                    "count": item["count"],
                    "player_count": item["player_count"],
                    "info": info,
                    "name": format_beatmap_name(info, bid),
                    "cover_src": covers.get(bid),
                }
            )

        top_players = []
        for player in top_players_raw[:5]:
            uid = player["_id"]
            uinfo = users_info.get(uid) or {
                "id": uid,
                "username": str(uid),
                "avatar_url": None,
            }
            top_players.append(
                {
                    "user_id": uid,
                    "username": uinfo.get("username") or str(uid),
                    "avatar_src": avatars.get(uid),
                    "count": player["count"],
                    "ss_count": player.get("ss_count") or 0,
                }
            )

        top_pp = []
        for score in raw["top_pp"]:
            bid = score.get("beatmap_id")
            info = infos.get(bid)
            uinfo = users_info.get(score["user_id"])
            top_pp.append(
                {
                    **score,
                    "username": (uinfo.get("username") if uinfo else None) or str(score["user_id"]),
                    "accuracy": (score.get("accuracy") or 0) * 100,
                    "mods": [m for m in score.get("mods") or [] if m and m != "CL"],
                    "info": info,
                    "name": format_beatmap_name(info, bid),
                    "cover_src": covers.get(bid),
                    "date": _iso_to_date(score.get("ended_at")),
                }
            )

        months = _month_list(raw["months"])
        max_month_count = max(months) if months else 0
        busiest_month = months.index(max_month_count) + 1 if max_month_count else None

        hero_cover_src = next(
            (m["cover_src"] for m in hot_maps if m["cover_src"]), None
        ) or next((s["cover_src"] for s in top_pp if s["cover_src"]), None)

        data = {
            "year": year,
            "group_id": group_id,
            "hero_cover_src": hero_cover_src,
            "bound_player_count": len(user_ids),
            "active_player_count": len(top_players_raw),
            "count": summary["count"],
            "unique_maps": unique_maps,
            "avg_acc": (summary.get("avg_acc") or 0) * 100,
            "total_hits": summary.get("total_hits") or 0,
            "zero_miss": summary.get("zero_miss") or 0,
            "ss_count": summary.get("ss_count") or 0,
            "months": months,
            "max_month_count": max_month_count,
            "busiest_month": busiest_month,
            "ranks": _rank_list(raw["ranks"]),
            "mods": [{"mod": m["_id"], "count": m["count"]} for m in raw["mods"]],
            "hot_maps": hot_maps,
            "top_players": top_players,
            "top_pp": top_pp,
        }

        img_bytes = draw_yearly_group_html(data, cache_path)
        _cleanup_old_group_caches(group_id, year, cache_path)
        return img_bytes
