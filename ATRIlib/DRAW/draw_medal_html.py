import html
import re
from copy import deepcopy

from bs4 import BeautifulSoup, Comment, NavigableString
from jinja2 import Environment, FileSystemLoader, select_autoescape

from ATRIlib.Config import path_config
from ATRIlib.DRAW.html_renderer import render_html_to_png
from ATRIlib.DRAW.html_theme import torus_font_faces

MEDAL_WIDTH = 966
PROJECT_ROOT = path_config.medal_html_template_file_path.resolve().parents[2]
TEMPLATE_DIR = path_config.medal_html_template_file_path.resolve().parent
FONT_PATH = (PROJECT_ROOT / "assets/fonts/ttf/Torus-Regular.ttf").resolve()

STAR_RATING_DOMAIN = (0.1, 1.25, 2.0, 2.5, 3.3, 4.2, 4.9, 5.8, 6.7, 7.7, 9.0)
STAR_RATING_RANGE = (
    (0x42, 0x90, 0xFB),
    (0x4F, 0xC0, 0xFF),
    (0x4F, 0xFF, 0xD5),
    (0x7C, 0xFF, 0x4F),
    (0xF6, 0xF0, 0x5C),
    (0xFF, 0x80, 0x68),
    (0xFF, 0x4E, 0x6F),
    (0xC6, 0x45, 0xB8),
    (0x65, 0x63, 0xDE),
    (0x18, 0x15, 0x8E),
    (0x00, 0x00, 0x00),
)

SVG_ICONS = {
    "star": (
        '<svg class="star-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">'
        '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 '
        '12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>'
    ),
    "book-plus": (
        '<svg class="solution-note-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M12 7v6"/>'
        '<path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H19a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H6.5a1 1 0 0 1 0-5H20"/>'
        '<path d="M9 10h6"/></svg>'
    ),
    "hand-helping": (
        '<svg class="solution-note-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M11 12h2a2 2 0 1 0 0-4h-3c-.6 0-1.1.2-1.4.6L3 14"/>'
        '<path d="m7 18 1.6-1.4c.3-.4.8-.6 1.4-.6h4c1.1 0 2.1-.4 2.8-1.2l4.6-4.4a2 2 0 0 0-2.75-2.91l-4.2 3.9"/>'
        '<path d="m2 13 6 6"/></svg>'
    ),
    "info": (
        '<svg class="solution-note-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/></svg>'
    ),
    "siren": (
        '<svg class="solution-note-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M7 18v-6a5 5 0 1 1 10 0v6"/>'
        '<path d="M5 21a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-1a2 2 0 0 0-2-2H7a2 2 0 0 0-2 2z"/>'
        '<path d="M21 12h1"/><path d="M18.5 4.5 18 5"/><path d="M2 12h1"/>'
        '<path d="M12 2v1"/><path d="m4.929 4.929.707.707"/><path d="M12 12v6"/></svg>'
    ),
    "triangle-alert": (
        '<svg class="solution-note-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/>'
        '<path d="M12 9v4"/><path d="M12 17h.01"/></svg>'
    ),
}

ALLOWED_SOLUTION_TAGS = {
    "a",
    "b",
    "br",
    "code",
    "div",
    "em",
    "i",
    "p",
    "s",
    "span",
    "strong",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "u",
}
REMOVE_SOLUTION_TAGS = {"comments-section", "img", "script", "style"}


env = Environment(
    loader=FileSystemLoader(TEMPLATE_DIR),
    autoescape=select_autoescape(("html", "xml")),
)


def _gamemode_name(gamemode):
    return {
        "osu": "Standard",
        "fruits": "Catch",
        "mania": "Mania",
        "taiko": "Taiko",
    }.get(gamemode, gamemode)


def _plain_text(value):
    if value is None:
        return None
    text = (
        html.unescape(str(value))
        .replace("<br>", "\n")
        .replace("<br/>", "\n")
        .replace("<br />", "\n")
    )
    text = BeautifulSoup(text, "html.parser").get_text("\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() or None


def _icon_src(medal):
    local_icon = (path_config.medal_path / f"{medal['Medal_ID']}.png").resolve()
    if local_icon.exists():
        return local_icon.as_uri()
    raise FileNotFoundError(f"medal {medal['Medal_ID']} 本地图标不存在: {local_icon}")


def _notes(medal):
    notes = []
    mods = _plain_text(medal.get("Mods"))
    packs = _plain_text(medal.get("Packs"))

    if mods:
        notes.append({"kind": "allowed", "text": f"允许的模组: {mods}."})
    if packs:
        notes.append({"kind": "required", "text": f"需要图包: {packs}."})

    gamemode = medal.get("Gamemode")
    if gamemode and gamemode != "all":
        mode_name = _gamemode_name(gamemode)
        notes.append(
            {"kind": "restricted", "text": f"这个奖牌只能在 {mode_name} 模式中获取."}
        )
    # if medal.get("Is_Restricted"):
    #     notes.append({"kind": "restricted", "text": "This medal is restricted."})

    return notes


def _frequency_text(medal):
    frequency = medal.get("Frequency")
    if frequency is None:
        return None
    return f"{float(frequency) * 100:.2f}% achieved"


def _star_rating_rgb(rating: float) -> tuple[int, int, int]:
    if rating < 0.1:
        return (0xAA, 0xAA, 0xAA)
    if rating >= 9.0:
        return (0x00, 0x00, 0x00)
    gamma = 2.2
    for idx in range(len(STAR_RATING_DOMAIN) - 1):
        d0, d1 = STAR_RATING_DOMAIN[idx], STAR_RATING_DOMAIN[idx + 1]
        if d0 <= rating <= d1:
            t = (rating - d0) / (d1 - d0)
            c0, c1 = STAR_RATING_RANGE[idx], STAR_RATING_RANGE[idx + 1]
            rgb = []
            for ch0, ch1 in zip(c0, c1):
                v = ((ch0 / 255.0) ** gamma) * (1.0 - t) + ((ch1 / 255.0) ** gamma) * t
                rgb.append(max(0, min(255, round((v ** (1.0 / gamma)) * 255.0))))
            return tuple(rgb)
    return (0x00, 0x00, 0x00)


def _render_solution_html(value) -> str:
    if value is None:
        return "No solution available."

    raw = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", str(value)).strip()
    if not raw:
        return "No solution available."

    soup = BeautifulSoup(raw, "html.parser")

    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()

    for tag in soup.find_all(REMOVE_SOLUTION_TAGS):
        tag.decompose()

    # Transform <star-rating> matching Osekai SolutionElements.js
    for sr in soup.find_all("star-rating"):
        text = sr.get_text(strip=True)
        try:
            rating = float(re.sub(r"[^0-9.]", "", text))
        except ValueError:
            rating = 0.0
        r, g, b = _star_rating_rgb(rating)
        fg = "#FFD976" if rating >= 6.75 else "#f7eef8"
        bg = f"linear-gradient(to bottom, rgba({r}, {g}, {b}, 0.25), rgba({r}, {g}, {b}, 0.72))"
        span = soup.new_tag("span")
        span["class"] = ["star-rating"]
        span["style"] = f"background: {bg}; color: {fg};"
        icon_frag = BeautifulSoup(
            SVG_ICONS["star"].replace("currentColor", fg), "html.parser"
        )
        span.append(icon_frag)
        span.append(NavigableString(text))
        sr.replace_with(span)

    # Transform <solution-note> and <stable-difference> matching Osekai SolutionElements.js
    for note_tag in soup.find_all(["solution-note", "stable-difference"]):
        is_stable = note_tag.name == "stable-difference"
        note_classes = ["solution-note"]
        icon_name = "book-plus"
        icon_color = "#e6dce8"

        if is_stable:
            note_classes.append("stable-difference")
            icon_name = "triangle-alert"
            icon_color = "#dd4a68"
        if note_tag.has_attr("advice"):
            note_classes.append("advice")
            icon_name = "hand-helping"
            icon_color = "#39FFA0"
        if note_tag.has_attr("extra"):
            note_classes.append("extra")
            icon_name = "info"
            icon_color = "#66b3ff"
        if note_tag.has_attr("important"):
            note_classes.append("important")
            icon_name = "siren"
            icon_color = "#dd4a68"

        wrapper = soup.new_tag("div")
        wrapper["class"] = note_classes
        wrapper.append(
            BeautifulSoup(
                SVG_ICONS[icon_name].replace("currentColor", icon_color), "html.parser"
            )
        )

        body = soup.new_tag("div")
        body["class"] = ["solution-note-body"]
        for child in list(note_tag.contents):
            body.append(child.extract())
        wrapper.append(body)
        note_tag.replace_with(wrapper)

    # Sanitize remaining tags and strip unsafe inline styles
    for tag in list(soup.find_all(True)):
        if tag.name in ("svg", "path", "polygon", "circle"):
            continue
        if tag.name not in ALLOWED_SOLUTION_TAGS:
            tag.unwrap()
            continue

        classes = tag.get("class")
        if isinstance(classes, str):
            classes = classes.split()
        style = tag.get("style") if classes and "star-rating" in classes else None
        href = tag.get("href") if tag.name == "a" else None
        tag.attrs = {}
        if classes:
            kept = [
                c
                for c in classes
                if c
                in (
                    "solution-note",
                    "solution-note-body",
                    "advice",
                    "extra",
                    "important",
                    "stable-difference",
                    "star-rating",
                    "ict",
                )
            ]
            if kept:
                tag["class"] = kept
        if style:
            tag["style"] = style
        if href:
            tag["href"] = href

    # Convert literal newlines in text nodes to <br>, avoiding extra gaps around block notes
    for text_node in list(soup.find_all(string=True)):
        if not isinstance(text_node, NavigableString):
            continue
        if text_node.parent and text_node.parent.name in ("table", "thead", "tbody", "tr"):
            continue
        text = str(text_node).replace("\r\n", "\n").replace("\r", "\n")
        if "\n" not in text:
            continue

        prev_el = text_node.previous_sibling
        next_el = text_node.next_sibling
        prev_is_block = getattr(prev_el, "name", None) in ("div", "table", "p")
        next_is_block = getattr(next_el, "name", None) in ("div", "table", "p")

        if prev_is_block:
            text = text.lstrip("\n")
        if next_is_block:
            text = text.rstrip("\n")
        text = re.sub(r"\n{3,}", "\n\n", text)

        if not text:
            text_node.extract()
            continue

        parts = text.split("\n")
        new_nodes = []
        for idx, part in enumerate(parts):
            if part:
                new_nodes.append(NavigableString(part))
            if idx < len(parts) - 1:
                new_nodes.append(soup.new_tag("br"))

        for node in new_nodes:
            text_node.insert_before(node)
        text_node.extract()

    rendered = str(soup).strip()
    return rendered or "No solution available."


def draw_medal_html(medal, output_path=None):
    medal = deepcopy(medal)
    medal.pop("_id", None)
    raw_solution = medal.get("Solution")
    for key in (
        "Name",
        "Description",
        "Instructions",
        "Grouping",
        "Gamemode",
    ):
        medal[key] = _plain_text(medal.get(key))

    medal["solution_html"] = _render_solution_html(raw_solution)
    medal["icon_src"] = _icon_src(medal)
    medal["notes"] = _notes(medal)
    medal["frequency_text"] = _frequency_text(medal)
    medal["gamemode_text"] = _gamemode_name(medal.get("Gamemode"))

    template = env.get_template(path_config.medal_html_template_file_path.name)
    html_content = template.render(
        medal=medal,
        font_src=FONT_PATH.as_uri(),
        font_faces=torus_font_faces(FONT_PATH.parent),
    )

    return render_html_to_png(
        html_content,
        width=MEDAL_WIDTH,
        output_path=output_path,
        base_url=PROJECT_ROOT,
    )
