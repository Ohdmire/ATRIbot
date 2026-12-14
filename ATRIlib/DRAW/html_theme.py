import colorsys
from pathlib import Path

from PIL import Image

DEFAULT_ACCENT = ("#7a4fb0", "#c9a6ff")
TORUS_FONT_WEIGHTS = (
    (100, "Torus-Thin.otf"),
    (300, "Torus-Light.otf"),
    (400, "Torus-Regular.otf"),
    (600, "Torus-SemiBold.otf"),
    (700, "Torus-Bold.otf"),
    (800, "Torus-Bold.otf"),
    (900, "Torus-Heavy.otf"),
)


def torus_font_faces(font_dir):
    """返回 Torus 各字重对应的 @font-face 描述列表，缺省回退到 Torus-Regular.ttf。"""
    base = Path(font_dir).resolve()
    faces = []
    for weight, filename in TORUS_FONT_WEIGHTS:
        path = base / filename
        if path.exists():
            faces.append({"weight": weight, "src": path.as_uri()})
    if not faces:
        fallback = base / "Torus-Regular.ttf"
        if fallback.exists():
            faces.append({"weight": 400, "src": fallback.as_uri()})
    return faces


def _to_hex(rgb):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(c * 255)))) for c in rgb)


def accent_from_cover(cover_path):
    """从封面中提取主题色，返回 (深色, 亮色) 两个 hex。

    选取 饱和度 × 像素占比 × 亮度适中 得分最高的颜色，
    再统一调整亮度，保证在深色背景上可读。
    """
    try:
        path = Path(cover_path)
        if not path.exists():
            return DEFAULT_ACCENT
        image = Image.open(path).convert("RGB").resize((90, 25))
        colors = image.quantize(colors=8).convert("RGB").getcolors()
    except Exception:
        return DEFAULT_ACCENT

    if not colors:
        return DEFAULT_ACCENT

    best, best_score = None, -1.0
    for count, (r, g, b) in colors:
        h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        score = count * s * (1 - abs(l - 0.5))
        if score > best_score:
            best, best_score = (h, l, s), score

    h, _, s = best
    if s < 0.12:  # 几乎是灰度封面，使用默认主题色
        return DEFAULT_ACCENT

    base = colorsys.hls_to_rgb(h, 0.35, max(s, 0.5))
    light = colorsys.hls_to_rgb(h, 0.68, max(s, 0.75))
    return _to_hex(base), _to_hex(light)
