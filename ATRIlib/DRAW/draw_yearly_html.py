from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ATRIlib.Config import path_config
from ATRIlib.DRAW.html_renderer import render_html_to_jpeg
from ATRIlib.DRAW.html_theme import torus_font_faces


YEARLY_WIDTH = 1000
PROJECT_ROOT = path_config.yearly_html_template_file_path.resolve().parents[2]
TEMPLATE_DIR = path_config.yearly_html_template_file_path.resolve().parent
FONT_PATH = (PROJECT_ROOT / "assets/fonts/ttf/Torus-Regular.ttf").resolve()

# 每个月柱状图的最大高度(px)
MONTH_BAR_HEIGHT = 150


env = Environment(
    loader=FileSystemLoader(TEMPLATE_DIR),
    autoescape=select_autoescape(("html", "xml")),
)


def _asset_uri(path):
    path = path.resolve()
    return path.as_uri() if path.exists() else None


def _grade_src(rank):
    return _asset_uri(path_config.garde_path / f"{rank}.png")


def _mod_src(mod):
    return _asset_uri(path_config.mods_path / f"{mod}.svg")


def format_tth(hits):
    hits = int(hits or 0)
    if hits >= 10000:
        val = hits / 10000
        text = f"{val:,.2f}".rstrip("0").rstrip(".")
        return {"value": f"{text}W", "unit": "tth"}
    if hits >= 1000:
        val = hits / 1000
        text = f"{val:.2f}".rstrip("0").rstrip(".")
        return {"value": f"{text}K", "unit": "tth"}
    return {"value": f"{hits}", "unit": "tth"}


def _prepare_common(data):
    max_month = data["max_month_count"] or 1
    months = [
        {
            "month": index + 1,
            "count": count,
            "height": max(4, round(count / max_month * MONTH_BAR_HEIGHT)) if count else 0,
            "is_peak": count == data["max_month_count"] and count > 0,
        }
        for index, count in enumerate(data["months"])
    ]

    total = data["count"] or 1
    ranks = [
        {
            **rank,
            "src": _grade_src(rank["rank"]),
            "percent": rank["count"] / total * 100,
        }
        for rank in data["ranks"]
    ]

    mods = [{**mod, "src": _mod_src(mod["mod"])} for mod in data["mods"]]

    top_pp = [
        {
            **score,
            "grade_src": _grade_src(score.get("rank")),
            "mods": [{"mod": m, "src": _mod_src(m)} for m in score["mods"]],
        }
        for score in data["top_pp"]
    ]

    tth = format_tth(data.get("total_hits", 0))
    return months, ranks, mods, top_pp, tth


def draw_yearly_html(data, output_path=None):
    months, ranks, mods, top_pp, tth = _prepare_common(data)

    template = env.get_template(path_config.yearly_html_template_file_path.name)
    html_content = template.render(
        data=data,
        tth=tth,
        months=months,
        month_bar_height=MONTH_BAR_HEIGHT,
        ranks=ranks,
        mods=mods,
        top_pp=top_pp,
        font_src=FONT_PATH.as_uri(),
        font_faces=torus_font_faces(FONT_PATH.parent),
    )

    return render_html_to_jpeg(
        html_content,
        width=YEARLY_WIDTH,
        output_path=Path(output_path) if output_path else None,
        base_url=PROJECT_ROOT,
    )


def draw_yearly_group_html(data, output_path=None):
    months, ranks, mods, top_pp, tth = _prepare_common(data)

    max_player_count = max(
        (p["count"] for p in data["top_players"]), default=1
    ) or 1
    top_players = [
        {
            **player,
            "percent": max(4.0, player["count"] / max_player_count * 100),
        }
        for player in data["top_players"]
    ]

    template = env.get_template(path_config.yearly_group_html_template_file_path.name)
    html_content = template.render(
        data=data,
        tth=tth,
        months=months,
        month_bar_height=MONTH_BAR_HEIGHT,
        ranks=ranks,
        mods=mods,
        top_pp=top_pp,
        top_players=top_players,
        font_src=FONT_PATH.as_uri(),
        font_faces=torus_font_faces(FONT_PATH.parent),
    )

    return render_html_to_jpeg(
        html_content,
        width=YEARLY_WIDTH,
        output_path=Path(output_path) if output_path else None,
        base_url=PROJECT_ROOT,
    )
