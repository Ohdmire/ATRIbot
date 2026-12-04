import asyncio
import logging
from datetime import datetime, timedelta, timezone

from ATRIlib.API.PPYapiv2 import get_beatmap_info
from ATRIlib.Config import path_config
from ATRIlib.DB.pipeline_yearly import (
    get_group_user_ids,
    get_group_yearly_pass_stats,
    get_user_yearly_pass_stats,
    get_usernames,
)
from ATRIlib.DRAW.draw_yearly_html import draw_yearly_html
from ATRIlib.TOOLS.Download import download_avatar_async, download_cover

BEIJING_TZ = timezone(timedelta(hours=8))
RANK_ORDER = ["XH", "X", "SH", "S", "A", "B", "C", "D"]

# 谱面信息缓存，避免重复请求官网
_beatmap_info_cache = {}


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

    beatmap_ids = [s["beatmap_id"] for s in raw["top_pp"]]
    beatmap_ids += [m["_id"] for m in raw["most_played_maps"]]
    infos = await _fetch_beatmap_infos(beatmap_ids)

    top_pp = []
    for score in raw["top_pp"]:
        info = infos.get(score["beatmap_id"])
        top_pp.append(
            {
                **score,
                "accuracy": (score.get("accuracy") or 0) * 100,
                "mods": [m for m in score.get("mods") or [] if m and m != "CL"],
                "info": info,
                "name": format_beatmap_name(info, score["beatmap_id"]),
                "cover_src": await _ensure_cover(info),
                "date": _iso_to_date(score.get("ended_at")),
            }
        )

    most_played_maps = []
    for item in raw["most_played_maps"]:
        info = infos.get(item["_id"])
        most_played_maps.append(
            {
                "beatmap_id": item["_id"],
                "count": item["count"],
                "best_pp": item.get("best_pp") or 0,
                "info": info,
                "name": format_beatmap_name(info, item["_id"]),
                "cover_src": await _ensure_cover(info),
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


async def calculate_group_yearly(group_id, year=None):

    year = _check_year(year)

    user_ids = get_group_user_ids(group_id)
    if not user_ids:
        raise ValueError("本群还没有绑定的玩家哦")

    raw = get_group_yearly_pass_stats(user_ids, year)
    summary = _first(raw["summary"]) if raw else None

    if not summary or summary["count"] == 0:
        return f"本群在{year}年还没有pass成绩哦"

    unique_maps = _first(raw["unique_maps"], {}).get("count", 0)
    top_players = raw["top_players"]

    beatmap_ids = [m["_id"] for m in raw["hot_maps"]]
    beatmap_ids += [s["beatmap_id"] for s in raw["top_pp"]]
    infos = await _fetch_beatmap_infos(beatmap_ids)

    name_user_ids = {p["_id"] for p in top_players[:5]}
    name_user_ids |= {s["user_id"] for s in raw["top_pp"]}
    names = get_usernames(name_user_ids)

    months = _month_list(raw["months"])
    max_month_count = max(months)
    busiest_month = months.index(max_month_count) + 1

    lines = [f"本群{year}年度pass总结"]
    lines.append(f"共有{len(top_players)}/{len(user_ids)}位绑定玩家留下了pass成绩")
    lines.append(f"pass成绩总数: {summary['count']}")
    lines.append(f"pass过的不同谱面: {unique_maps}张")
    lines.append(
        f"SS数: {summary.get('ss_count') or 0}  零miss: {summary.get('zero_miss') or 0}"
    )
    lines.append(f"平均准确率: {(summary.get('avg_acc') or 0) * 100:.2f}%")
    lines.append(f"总击打数: {summary.get('total_hits') or 0:,}")
    lines.append(f"最活跃的月份: {busiest_month}月 ({max_month_count}次pass)")

    hot_maps = raw["hot_maps"]
    if hot_maps:
        hottest = hot_maps[0]
        lines.append("")
        lines.append(
            f"群内pass最热门的图是: {format_beatmap_name(infos.get(hottest['_id']), hottest['_id'])}"
        )
        lines.append(
            f"(b{hottest['_id']}) 共{hottest['player_count']}人pass了{hottest['count']}次"
        )
        if len(hot_maps) > 1:
            lines.append("其他热门谱面:")
            for i, item in enumerate(hot_maps[1:], start=2):
                lines.append(
                    f"{i}. {format_beatmap_name(infos.get(item['_id']), item['_id'])}"
                    f" ({item['player_count']}人/{item['count']}次)"
                )

    if top_players:
        lines.append("")
        lines.append("年度最勤奋玩家:")
        for i, player in enumerate(top_players[:5], start=1):
            username = names.get(player["_id"], player["_id"])
            lines.append(f"{i}. {username} --> {player['count']}次pass")

    if raw["top_pp"]:
        lines.append("")
        lines.append("本群年度最高pp成绩:")
        for i, score in enumerate(raw["top_pp"], start=1):
            username = names.get(score["user_id"], score["user_id"])
            mods = [m for m in score.get("mods") or [] if m and m != "CL"]
            mods_text = f" +{''.join(mods)}" if mods else ""
            lines.append(
                f"{i}. {username} {score['pp']:.0f}pp --> "
                f"{format_beatmap_name(infos.get(score['beatmap_id']), score['beatmap_id'])}{mods_text}"
            )

    if raw["mods"]:
        mods_text = " ".join(f"{m['_id']}({m['count']})" for m in raw["mods"])
        lines.append("")
        lines.append(f"最受欢迎的mod: {mods_text}")

    lines.append("")
    lines.append("(仅统计bot记录的本群绑定玩家成绩)")

    return "\n".join(lines)
