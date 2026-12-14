import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ATRIlib.Config import path_config
from ATRIlib.DRAW.draw_pr_html import RANK_STATUS, _is_dark_hex, _fmt_num
from ATRIlib.DRAW.html_renderer import render_html_to_jpeg
from ATRIlib.DRAW.html_theme import accent_from_cover, torus_font_faces
from ATRIlib.TOOLS import Download
from ATRIlib.TOOLS.CommonTools import calc_diff_color
from ATRIlib.TOOLS.osu_mod_multiplier import mod_multiplier


BRK_WIDTH = 1000
MAX_ROWS = 30  # 最多显示多少位玩家（自己的成绩若在之外，仍会在顶部卡片中显示）
TEMPLATE_PATH = path_config.brk_html_template_file_path.resolve()
PROJECT_ROOT = TEMPLATE_PATH.parents[2]
FONT_PATH = (PROJECT_ROOT / "assets/fonts/ttf/Torus-Regular.ttf").resolve()

env = Environment(
    loader=FileSystemLoader(TEMPLATE_PATH.parent),
    autoescape=select_autoescape(("html", "xml")),
)


def _asset_uri(path):
    path = Path(path).resolve()
    return path.as_uri() if path.exists() else None


def _mods_to_acronyms(mods):
    if not mods:
        return []

    acronyms = []
    for mod in mods:
        if isinstance(mod, str):
            acronyms.append(mod)
        elif isinstance(mod, dict):
            acronym = mod.get("acronym")
            if acronym:
                acronyms.append(acronym)
    return acronyms


def _display_score(score_data, mods_list, is_old):
    if is_old:
        return int(score_data.get("legacy_total_score", 0))

    if "display_score" in score_data:
        return int(score_data["display_score"])

    base_score = score_data.get("total_score_without_mods", score_data.get("total_score", 0))
    try:
        multiplier = mod_multiplier(_mods_to_acronyms(mods_list or score_data.get("mods", [])))
    except Exception:
        multiplier = 1.0
    return int(round(base_score * multiplier))


def _mod_items(mods, is_old=False):
    items = []
    for acronym in _mods_to_acronyms(mods):
        if is_old and acronym == "CL":
            continue
        items.append({"acronym": acronym, "src": _asset_uri(path_config.mods_path / f"{acronym}.svg")})
    return items


def _parse_time(text):
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ") + datetime.timedelta(hours=8)
    except (TypeError, ValueError):
        return None


def _time_ago(ended_at):
    played = _parse_time(ended_at)
    if played is None:
        return ""
    delta = datetime.datetime.now() - played
    days = delta.days
    if days >= 365:
        return f"{days // 365} 年前"
    if days >= 30:
        return f"{days // 30} 个月前"
    if days >= 1:
        return f"{days} 天前"
    if delta.seconds >= 3600:
        return f"{delta.seconds // 3600} 小时前"
    if delta.seconds >= 60:
        return f"{delta.seconds // 60} 分钟前"
    return "刚刚"


def _avatar_uri(user_id):
    return _asset_uri(path_config.avatar_path / f"{user_id}.jpeg")


async def _prefetch_avatars(records):
    ids, urls = [], []
    for record in records:
        user_id = record["top_score"]["user_id"]
        url = (record.get("user_info") or {}).get("avatar_url")
        if url and not (path_config.avatar_path / f"{user_id}.jpeg").exists():
            ids.append(user_id)
            urls.append(url)
    if ids:
        await Download.download_avatar_async(urls, ids)


def _row(record, index, mods_list, is_old, top_score_value, my_user_id):
    score = record["top_score"]
    stats = score.get("statistics") or {}
    value = _display_score(score, mods_list, is_old)
    return {
        "index": index,
        "user_id": score["user_id"],
        "mine": score["user_id"] == my_user_id,
        "username": (record.get("user_info") or {}).get("username", str(score["user_id"])),
        "avatar_src": _avatar_uri(score["user_id"]),
        # 没有 legacy 分数的成绩只存在于 lazer（旧版用蓝色背景标记）
        "lazer": (not is_old) and score.get("legacy_total_score", 0) == 0,
        "great": stats.get("great", 0),
        "ok": stats.get("ok", 0),
        "meh": stats.get("meh", 0),
        "miss": stats.get("miss", 0),
        "ago": _time_ago(score.get("ended_at")),
        "grade_src": _asset_uri(path_config.garde_path / f"{score.get('rank', 'F')}.png"),
        "mods": _mod_items(score.get("mods"), is_old),
        "accuracy": (score.get("accuracy") or 0) * 100,
        "max_combo": score.get("max_combo", 0),
        "pp": score.get("pp"),
        "score": value,
        "gap": max(0, top_score_value - value) if index > 1 else 0,
    }


async def draw_beatmap_rank_screen(player, other_players, beatmap_info, mods_list, is_old):
    beatmapset = beatmap_info["beatmapset"]
    my_user_id = player["top_score"]["user_id"]

    # ---------- 封面 & 主题色 ----------
    cover_file = path_config.cover_path / f"{beatmapset['id']}.jpg"
    if not cover_file.exists():
        await Download.download_cover(
            f"https://assets.ppy.sh/beatmaps/{beatmapset['id']}/covers/fullsize.jpg", beatmapset["id"]
        )
    accent, accent_light = accent_from_cover(cover_file)

    stars = beatmap_info.get("difficulty_rating") or 0
    diff_hex = calc_diff_color(stars)
    diff_is_dark = _is_dark_hex(diff_hex)
    status_text, status_color, status_text_color = RANK_STATUS.get(
        beatmap_info.get("ranked"), ("UNKNOWN", "#394642", "#d0d0d0")
    )

    ranked_time = _parse_time(beatmapset.get("ranked_date")) or _parse_time(beatmapset.get("last_updated"))
    length_m, length_s = divmod(int(beatmap_info.get("total_length") or 0), 60)

    beatmap_view = {
        "accent": accent,
        "accent_light": accent_light,
        "cover_src": _asset_uri(cover_file),
        "title": beatmapset.get("title_unicode") or beatmapset.get("title"),
        "artist": beatmapset.get("artist_unicode") or beatmapset.get("artist"),
        "creator": beatmapset.get("creator"),
        "version": beatmap_info.get("version"),
        "stars": stars,
        "diff_color": f"#{diff_hex}",
        "diff_text_color": "#ffd966" if diff_is_dark else "#160714",
        "version_color": "#ffd966" if diff_is_dark else f"#{diff_hex}",
        "status_text": status_text,
        "status_color": status_color,
        "status_text_color": status_text_color,
        "is_old": is_old,
        "filter_mods": _mod_items(mods_list),
        "ranked_time": ranked_time.strftime("%Y/%m/%d %H:%M") if ranked_time else "",
        "attributes": [
            {"label": "BID", "value": str(beatmap_info.get("id", ""))},
            {"label": "BPM", "value": _fmt_num(beatmap_info.get("bpm") or 0, 1)},
            {"label": "Length", "value": f"{length_m}:{length_s:02d}"},
            {"label": "CS", "value": _fmt_num(beatmap_info.get("cs") or 0)},
            {"label": "AR", "value": _fmt_num(beatmap_info.get("ar") or 0)},
            {"label": "OD", "value": _fmt_num(beatmap_info.get("accuracy") or 0)},
            {"label": "HP", "value": _fmt_num(beatmap_info.get("drain") or 0)},
            {"label": "Max Combo", "value": f"{beatmap_info.get('max_combo') or 0}x"},
        ],
    }

    # ---------- 排行榜 ----------
    await _prefetch_avatars(other_players)

    top_value = _display_score(other_players[0]["top_score"], mods_list, is_old) if other_players else 0
    all_rows = [
        _row(record, i + 1, mods_list, is_old, top_value, my_user_id)
        for i, record in enumerate(other_players)
    ]
    rows = all_rows[:MAX_ROWS]
    me = next((row for row in all_rows if row["user_id"] == my_user_id), None)

    html_content = env.get_template(TEMPLATE_PATH.name).render(
        b=beatmap_view,
        me=me,
        rows=rows,
        total=len(all_rows),
        hidden=max(0, len(all_rows) - len(rows)),
        font_src=FONT_PATH.as_uri(),
        font_faces=torus_font_faces(FONT_PATH.parent),
    )

    return render_html_to_jpeg(
        html_content,
        width=BRK_WIDTH,
        output_path=None,
        base_url=PROJECT_ROOT,
    )
