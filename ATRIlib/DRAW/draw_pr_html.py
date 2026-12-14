import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ATRIlib.Config import path_config
from ATRIlib.DRAW.html_renderer import render_html_to_jpeg
from ATRIlib.DRAW.html_theme import accent_from_cover, torus_font_faces
from ATRIlib.PP.Rosu import is_lazer_score
from ATRIlib.TOOLS import Download
from ATRIlib.TOOLS.CommonTools import calc_diff_color


PR_WIDTH = 1000
PROJECT_ROOT = path_config.pr_html_template_file_path.resolve().parents[2]
TEMPLATE_DIR = path_config.pr_html_template_file_path.resolve().parent
FONT_PATH = (PROJECT_ROOT / "assets/fonts/ttf/Torus-Regular.ttf").resolve()

RANK_STATUS = {
    -2: ("GRAVEYARD", "#1f1f1f", "#9e9e9e"),
    -1: ("WIP", "#ff9966", "#394642"),
    0: ("PENDING", "#ffd966", "#394642"),
    1: ("RANKED", "#b3ff66", "#394642"),
    2: ("APPROVED", "#b3ff66", "#394642"),
    3: ("QUALIFIED", "#66ccff", "#394642"),
    4: ("LOVED", "#ff66ab", "#394642"),
}

JUDGEMENTS = [
    ("great", "300", "#5cc8ff", "rgba(92, 200, 255, 0.10)", "rgba(92, 200, 255, 0.30)"),
    ("ok", "100", "#7ee868", "rgba(126, 232, 104, 0.10)", "rgba(126, 232, 104, 0.30)"),
    ("meh", "50", "#ffd24c", "rgba(255, 210, 76, 0.10)", "rgba(255, 210, 76, 0.30)"),
    ("miss", "Miss", "#ff5566", "rgba(255, 85, 102, 0.12)", "rgba(255, 85, 102, 0.35)"),
]


env = Environment(
    loader=FileSystemLoader(TEMPLATE_DIR),
    autoescape=select_autoescape(("html", "xml")),
)


def _asset_uri(path):
    path = Path(path).resolve()
    return path.as_uri() if path.exists() else None


def _ratio(value, total):
    try:
        return max(0.0, min(1.0, value / total)) if total else 0.0
    except (TypeError, ZeroDivisionError):
        return 0.0


def _is_dark_hex(hex_color):
    hex_color = hex_color.lstrip("#")
    r, g, b = int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255
    return luminance < 0.45


def _fmt_num(value, digits=2):
    rounded = round(float(value), digits)
    if abs(rounded) < 10 ** (-digits):
        rounded = 0.0
    text = f"{rounded:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _fmt_duration(seconds):
    minutes, secs = divmod(max(0, int(round(seconds))), 60)
    return f"{minutes}:{secs:02d}"


def _build_attr_item(label, base_val, mod_val, digits=2):
    base_r = round(float(base_val), digits)
    mod_r = round(float(mod_val), digits)
    diff = round(mod_r - base_r, digits)
    delta = None
    direction = None
    if abs(diff) >= 10 ** (-digits):
        sign = "+" if diff > 0 else "-"
        delta = f"{sign}{_fmt_num(abs(diff), digits)}"
        direction = "up" if diff > 0 else "down"
    return {
        "label": label,
        "value": _fmt_num(mod_r, digits),
        "delta": delta,
        "direction": direction,
    }


def _build_length_item(base_seconds, clock_rate):
    base_sec = int(round(base_seconds or 0))
    mod_sec = int(round(base_sec / clock_rate)) if clock_rate else base_sec
    diff = mod_sec - base_sec
    delta = None
    direction = None
    if diff != 0:
        sign = "+" if diff > 0 else "-"
        delta = f"{sign}{_fmt_duration(abs(diff))}"
        direction = "up" if diff > 0 else "down"
    return {
        "label": "Length",
        "value": _fmt_duration(mod_sec),
        "delta": delta,
        "direction": direction,
    }


def _play_time(ended_at):
    try:
        played = datetime.datetime.strptime(ended_at, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return ended_at or ""
    return (played + datetime.timedelta(hours=8)).strftime("%Y/%m/%d %H:%M:%S")


async def _ensure_avatar(user):
    avatar_file = path_config.avatar_path / f"{user['id']}.jpeg"
    if not avatar_file.exists() and user.get("avatar_url"):
        await Download.download_avatar_async([user["avatar_url"]], [user["id"]])
    return _asset_uri(avatar_file)


async def _ensure_cover(beatmapset_id):
    cover_file = path_config.cover_path / f"{beatmapset_id}.jpg"
    if not cover_file.exists():
        await Download.download_cover(
            f"https://assets.ppy.sh/beatmaps/{beatmapset_id}/covers/fullsize.jpg",
            beatmapset_id,
        )
    return _asset_uri(cover_file)


async def draw_pr_html(data, ppresult, output_path=None):

    beatmap = data["beatmap"]
    beatmapset = data["beatmapset"]
    user = data["user"]
    statistics = data["statistics"]

    # pp: 官方给出pp时使用官方pp，否则使用本地计算结果
    has_official_pp = data.get("pp") is not None
    pp = data["pp"] if has_official_pp else ppresult["pp"]

    if data["max_combo"] == ppresult["maxcombo"] and has_official_pp:
        fcpp = data["pp"]
    else:
        fcpp = ppresult["fcpp"]

    total_hits = sum(statistics.get(key, 0) for key, _, _, _, _ in JUDGEMENTS)
    judgements = [
        {
            "label": label,
            "color": color,
            "bg": bg,
            "border": border,
            "count": statistics.get(key, 0),
            "percent": _ratio(statistics.get(key, 0), total_hits) * 100,
        }
        for key, label, color, bg, border in JUDGEMENTS
    ]

    pp_parts = [
        {
            "label": label,
            "value": ppresult[key] or 0,
            "full": ppresult[f"full{key}"] or 0,
            "percent": _ratio(ppresult[key], ppresult[f"full{key}"]) * 100,
        }
        for label, key in (("Aim", "aimpp"), ("Speed", "speedpp"), ("Acc", "accpp"))
    ]

    # If FC 柱状图：固定档位 + 当前准确率 FC，按 pp 排序
    current_acc = data["accuracy"] * 100
    if_fc = [
        {"label": f"{acc}%", "pp": ppresult[f"{acc}fcpp"] or 0, "now": False}
        for acc in (95, 97, 98, 99, 100)
    ]
    if_fc.append({"label": f"{current_acc:.2f}%", "pp": fcpp or 0, "now": True})
    if_fc.sort(key=lambda item: item["pp"])
    fc_max = max(item["pp"] for item in if_fc) or 1
    fc_floor = min(item["pp"] for item in if_fc) * 0.9
    for item in if_fc:
        span = (fc_max - fc_floor) or 1
        item["h"] = 24 + 52 * max(0.0, (item["pp"] - fc_floor) / span)

    mods = []
    for mod in data.get("mods") or []:
        acronym = mod["acronym"] if isinstance(mod, dict) else mod
        if str(acronym).upper() == "CL":
            continue
        speed = (mod.get("settings") or {}).get("speed_change") if isinstance(mod, dict) else None
        mods.append(
            {
                "acronym": acronym,
                "src": _asset_uri(path_config.mods_path / f"{acronym}.svg"),
                "speed": speed,
            }
        )

    status_text, status_color, status_text_color = RANK_STATUS.get(
        beatmap.get("ranked"), ("UNKNOWN", "#394642", "#d0d0d0")
    )
    diff_hex = calc_diff_color(ppresult["difficulty"])
    diff_is_dark = _is_dark_hex(diff_hex)

    base_attrs = ppresult.get("base_attrs") or {
        "cs": beatmap.get("cs") or 0,
        "ar": beatmap.get("ar") or 0,
        "od": beatmap.get("accuracy") or 0,
        "hp": beatmap.get("drain") or 0,
        "clock_rate": 1.0,
    }
    mod_attrs = ppresult.get("mod_attrs") or base_attrs
    clock_rate = mod_attrs.get("clock_rate") or 1.0
    base_bpm = float(beatmap.get("bpm") or 0)
    mod_bpm = base_bpm * clock_rate

    attributes = [
        {"label": "BID", "value": str(beatmap["id"]), "delta": None, "direction": None},
        _build_attr_item("BPM", base_bpm, mod_bpm, digits=1),
        _build_length_item(beatmap.get("total_length") or 0, clock_rate),
        _build_attr_item("CS", base_attrs["cs"], mod_attrs["cs"], digits=2),
        _build_attr_item("AR", base_attrs["ar"], mod_attrs["ar"], digits=2),
        _build_attr_item("OD", base_attrs["od"], mod_attrs["od"], digits=2),
        _build_attr_item("HP", base_attrs["hp"], mod_attrs["hp"], digits=2),
    ]

    is_failed = data.get("passed") is False or data.get("rank") == "F"
    display_rank = "F" if is_failed else data["rank"]
    total_objects = (
        (beatmap.get("count_circles") or 0)
        + (beatmap.get("count_sliders") or 0)
        + (beatmap.get("count_spinners") or 0)
    )
    completion_percent = _ratio(total_hits, total_objects) * 100 if total_objects else 0.0

    cover_file = path_config.cover_path / f"{beatmapset['id']}.jpg"
    cover_src = await _ensure_cover(beatmapset["id"])
    accent, accent_light = accent_from_cover(cover_file)
    pp_value = float(pp or 0)
    pp_text = f"{pp_value:.2f}"
    is_lazer = is_lazer_score(data)

    view = {
        "accent": accent,
        "accent_light": accent_light,
        "is_lazer": is_lazer,
        "client_name": "Lazer" if is_lazer else "Stable",
        "pp_int": pp_text.split(".")[0],
        "pp_dec": pp_text.split(".")[1],
        "miss": statistics.get("miss", 0),
        "title": beatmapset.get("title_unicode") or beatmapset.get("title"),
        "artist": beatmapset.get("artist_unicode") or beatmapset.get("artist"),
        "creator": beatmapset.get("creator"),
        "version": beatmap.get("version"),
        "stars": ppresult["difficulty"],
        "diff_color": f"#{diff_hex}",
        "diff_text_color": "#ffd966" if diff_is_dark else "#160714",
        "diff_border_color": "rgba(255, 217, 102, 0.45)" if diff_is_dark else "transparent",
        "version_color": "#ffd966" if diff_is_dark else f"#{diff_hex}",
        "status_text": status_text,
        "status_color": status_color,
        "status_text_color": status_text_color,
        "cover_src": cover_src,
        "username": user["username"],
        "country_code": user.get("country_code"),
        "avatar_src": await _ensure_avatar(user),
        "play_time": _play_time(data.get("ended_at")),
        "grade_src": _asset_uri(path_config.garde_path / f"{display_rank}.png"),
        "rank": display_rank,
        "is_failed": is_failed,
        "completion_percent": completion_percent,
        "is_fc": (not is_failed)
        and statistics.get("miss", 0) == 0
        and data["max_combo"] >= ppresult["maxcombo"] * 0.98,
        "mods": mods,
        "pp": pp_value,
        "has_official_pp": has_official_pp,
        "fcpp": fcpp,
        "fc_percent": _ratio(pp_value, fcpp) * 100,
        "accuracy": data["accuracy"] * 100,
        "total_hits": total_hits,
        "max_combo": data["max_combo"],
        "beatmap_max_combo": ppresult["maxcombo"],
        "combo_percent": _ratio(data["max_combo"], ppresult["maxcombo"]) * 100,
        "total_score": data.get("total_score") or 0,
        "judgements": judgements,
        "pp_parts": pp_parts,
        "if_fc": if_fc,
        "attributes": attributes,
    }

    template = env.get_template(path_config.pr_html_template_file_path.name)
    html_content = template.render(
        s=view,
        font_src=FONT_PATH.as_uri(),
        font_faces=torus_font_faces(FONT_PATH.parent),
    )

    if output_path is None:
        output_path = path_config.score_result_path / f"{user['id']}-pr.jpg"

    return render_html_to_jpeg(
        html_content,
        width=PR_WIDTH,
        output_path=output_path,
        base_url=PROJECT_ROOT,
    )
