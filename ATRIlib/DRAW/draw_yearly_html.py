from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ATRIlib.Config import path_config
from ATRIlib.DRAW.html_renderer import render_html_to_jpeg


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


def draw_yearly_html(data, output_path=None):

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

    template = env.get_template(path_config.yearly_html_template_file_path.name)
    html_content = template.render(
        data=data,
        months=months,
        month_bar_height=MONTH_BAR_HEIGHT,
        ranks=ranks,
        mods=mods,
        top_pp=top_pp,
        font_src=FONT_PATH.as_uri(),
    )

    return render_html_to_jpeg(
        html_content,
        width=YEARLY_WIDTH,
        output_path=Path(output_path) if output_path else None,
        base_url=PROJECT_ROOT,
    )
