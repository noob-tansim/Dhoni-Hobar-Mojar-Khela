"""
gui_art.py - the design system and drawing library for "ধনী হবার মজার খেলা".

Everything visual that is not a plain widget lives here, so the whole game is drawn
by one hand (PLAN.md §5.X and §5.Y):

  * THEME / SPACE / radii / strokes  - the only colours and spacings the GUI may use
  * load_fonts()                      - Tiro Bangla (bundled, OFL) + Nirmala UI
  * taka_bn() / num_bn()              - Bangla digits with lakh grouping (৳১,৫০,০০০)
  * draw_motif()                      - one line-art icon set (33 tile motifs + 6 tokens)
  * draw_token / draw_house / draw_hotel / draw_dice / draw_banknote
  * draw_deed_card / draw_card_back / draw_card_face / draw_stamp / nakshi_border

Only Tk canvas primitives are used (no images, no Pillow), so the module is
standard-library only and every drawing is a handful of canvas items. Every draw
function returns the list of canvas item ids it created and puts `tags` on all of
them, so callers can move, raise or delete a drawing as one unit.

Icon geometry is written in a unit square from -1 to +1 (y grows downwards) and scaled
to the requested size. All strokes share one weight (size / 14, at least 1.5 px) with
round caps and joins. Below 30 px the fine interior details are left out, the way a
type designer hints small sizes, so icons stay clean at 18 px.
"""
from __future__ import annotations

import math
import os
import sys

# --------------------------------------------------------------------------- tokens

THEME: dict[str, str] = {
    "ink": "#122c34",         # text and icons on paper
    "paper": "#fcf6e9",       # tiles and cards
    "paper_edge": "#ddd4bc",  # tile borders, card edges, table rules
    "felt": "#043535",        # board centre
    "felt_dark": "#05242b",   # felt shadow and rule lines
    "night": "#07151d",       # app background
    "panel": "#0c222b",       # side panels
    "panel_hi": "#16323c",    # hover and raised panels
    "text_hi": "#f3f5f7",     # text on dark
    "text_lo": "#acc6cb",     # secondary text on dark
    "gold": "#ffc364",        # THE accent: your turn, primary button, focus
    "gold_hi": "#ffda91",     # hover on gold
    "danger": "#d64545",      # debt, errors, bankruptcy, the mortgage stamp
    "gain": "#4bdbac",        # money received
}

SPACE = (4, 8, 12, 16, 24, 32)       # the 4/8 px spacing grid
RADIUS_CARD = 6
RADIUS_DIALOG = 10
STROKE_HAIR = 1.5
STROKE_ICON = 2

DEED_RATIO = 1.45                    # deed card height / width
NOTE_RATIO = 2.2                     # banknote width / height
HOTEL_RATIO = 1.4                    # hotel width / height

# Token colours, as in data/game_data.json "tokens" (index order matters).
TOKEN_COLORS = ("#E53935", "#1E88E5", "#43A047", "#FB8C00", "#8E24AA", "#00ACC1")

# Group colours tuned once for the cream paper (§5.Y). Only yellow needed it: the
# data's lemon #F9D71C has almost no edge against paper, a slightly deeper yellow
# keeps the band crisp while still reading as "yellow".
_GROUP_TUNE = {"yellow": "#F2C618"}
_GROUP_FALLBACK = THEME["ink"]

# Banknote ink per denomination. Every colour is a group or token colour, so the
# palette stays closed. Red and yellow are avoided (red means danger in the UI).
NOTE_COLORS = {
    1: "#8B5A2B",     # brown group
    5: "#00ACC1",     # token cyan
    10: "#E754A0",    # pink group
    20: "#2E9E48",    # green group
    50: "#F7931E",    # orange group
    100: "#1E3A8A",   # navy group
    500: "#8E24AA",   # token purple
}
_NOTE_WORDS = {1: "এক টাকা", 5: "পাঁচ টাকা", 10: "দশ টাকা", 20: "বিশ টাকা",
               50: "পঞ্চাশ টাকা", 100: "একশত টাকা", 500: "পাঁচশত টাকা"}

DECK_STYLE = {
    # deck -> (Bangla name, motif, ink colour); colours are group colours
    "chance": ("সুযোগ গ্রহণ", "question", "#E754A0"),
    "community": ("ভাগ্য পরীক্ষা", "chest", "#1E3A8A"),
}

FONT_FILE = "TiroBangla-Regular.ttf"
DISPLAY_FAMILY = "Tiro Bangla"
UI_FALLBACKS = ("Hind Siliguri", "Nirmala UI", "Kalpurush")


# --------------------------------------------------------------------------- colour

def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _luminance(hex_color: str) -> float:
    def ch(v: int) -> float:
        s = v / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = _rgb(hex_color)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio between two #rrggbb colours (1 .. 21)."""
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def text_on(fill: str) -> str:
    """The readable text/icon colour on a fill: THEME ink or THEME text_hi."""
    try:
        return THEME["ink"] if contrast(fill, THEME["ink"]) >= contrast(fill, THEME["text_hi"]) \
            else THEME["text_hi"]
    except (ValueError, IndexError):
        return THEME["ink"]


def group_color(group_key: str, groups: dict) -> str:
    """The group's band colour from game_data, tuned once for contrast on paper."""
    if group_key in _GROUP_TUNE:
        return _GROUP_TUNE[group_key]
    g = (groups or {}).get(group_key) or {}
    return g.get("color", _GROUP_FALLBACK)


def token_color(index: int) -> str:
    return TOKEN_COLORS[int(index) % len(TOKEN_COLORS)]


# --------------------------------------------------------------------------- numbers

_BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
MINUS = "−"


def _lakh(n: int) -> str:
    """'12345678' -> '1,23,45,678' (South Asian grouping: 3 then 2s)."""
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])


def num_bn(n: int) -> str:
    """Bangla digits with lakh grouping: 150000 -> '১,৫০,০০০'; negatives use '−'."""
    n = int(round(n))
    return (MINUS if n < 0 else "") + _lakh(abs(n)).translate(_BN_DIGITS)


def taka_bn(amount: int) -> str:
    """Money: 150000 -> '৳১,৫০,০০০', -50 -> '−৳৫০', 0 -> '৳০'."""
    a = int(round(amount))
    return (MINUS if a < 0 else "") + "৳" + _lakh(abs(a)).translate(_BN_DIGITS)


# --------------------------------------------------------------------------- fonts

class Fonts:
    """Two families only: `display` (Tiro Bangla) and `ui` (Nirmala UI).

    Sizes follow Tk: a positive size is points, a negative size is pixels. The draw
    functions in this module use pixel sizes so text scales exactly with the art.
    Tiro Bangla ships only an upright regular, so display() never asks for bold.
    """

    def __init__(self, display_family: str, ui_family: str, display_is_tiro: bool):
        self.display_family = display_family
        self.ui_family = ui_family
        self.display_is_tiro = display_is_tiro

    def display(self, size: int) -> tuple:
        return (self.display_family, int(size))

    def ui(self, size: int, bold: bool = False) -> tuple:
        if bold:
            return (self.ui_family, int(size), "bold")
        return (self.ui_family, int(size))

    def __repr__(self) -> str:
        return "Fonts(display=%r, ui=%r)" % (self.display_family, self.ui_family)


_FONTS: Fonts | None = None
_REGISTERED: set = set()


def _font_candidates() -> list[str]:
    here = os.path.dirname(os.path.abspath(__file__))
    paths = [os.path.join(here, "assets", "fonts", FONT_FILE)]
    frozen = getattr(sys, "_MEIPASS", None)          # PyInstaller one-file bundle
    if frozen:
        paths.insert(0, os.path.join(frozen, "assets", "fonts", FONT_FILE))
    return paths


def _register_private_font(path: str) -> bool:
    """Make a .ttf usable by this process only (FR_PRIVATE): nothing is installed."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        fr_private = 0x10
        return ctypes.windll.gdi32.AddFontResourceExW(str(path), fr_private, 0) > 0
    except Exception:
        return False


def load_fonts(root=None) -> Fonts:
    """Register Tiro Bangla privately and pick the families. Safe to call again."""
    global _FONTS
    if _FONTS is not None:
        return _FONTS
    for path in _font_candidates():
        folder = os.path.dirname(path)
        for file in (FONT_FILE, "HindSiliguri-Regular.ttf", "HindSiliguri-Medium.ttf", "HindSiliguri-Bold.ttf"):
            face = os.path.join(folder, file)
            if face not in _REGISTERED and os.path.isfile(face) and _register_private_font(face):
                _REGISTERED.add(face)
    families: set = set()
    try:
        import tkinter.font as tkfont
        families = set(tkfont.families(root))
    except Exception:
        pass
    ui = next((f for f in UI_FALLBACKS if f in families), "TkDefaultFont")
    tiro = DISPLAY_FAMILY in families
    _FONTS = Fonts(DISPLAY_FAMILY if tiro else ui, ui, tiro)
    return _FONTS


def _fonts(fonts) -> Fonts:
    return fonts if fonts is not None else (_FONTS or Fonts("TkDefaultFont", "TkDefaultFont", False))


# --------------------------------------------------------------------------- shapes

def rounded_rect(canvas, x1, y1, x2, y2, r, **kw) -> int:
    """A rounded rectangle as one smooth polygon (Tk has no native one)."""
    r = max(0.0, min(float(r), (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    if r <= 0:
        return canvas.create_rectangle(x1, y1, x2, y2, **kw)
    pts = (x1 + r, y1, x1 + r, y1, x2 - r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y1 + r,
           x2, y2 - r, x2, y2 - r, x2, y2, x2 - r, y2, x2 - r, y2, x1 + r, y2, x1 + r, y2,
           x1, y2, x1, y2 - r, x1, y2 - r, x1, y1 + r, x1, y1 + r, x1, y1)
    kw.setdefault("smooth", True)
    kw.setdefault("splinesteps", 8)
    return canvas.create_polygon(pts, **kw)


def _arc(cx, cy, rx, ry, a0, a1, step=15.0):
    """Points on an ellipse arc; angles in degrees, 0 = right, 90 = up."""
    n = max(3, int(abs(a1 - a0) / step) + 1)
    out = []
    for i in range(n + 1):
        a = math.radians(a0 + (a1 - a0) * i / n)
        out.append((cx + rx * math.cos(a), cy - ry * math.sin(a)))
    return out


def _wave(x0, x1, y, amp, periods, per=6):
    n = max(4, int(periods * per))
    return [(x0 + (x1 - x0) * i / n, y - amp * math.sin(2 * math.pi * periods * i / n))
            for i in range(n + 1)]


def _leaf(x0, y0, x1, y1, bulge=0.28):
    """A pointed almond (leaf/petal) from base to tip, for a smooth polygon."""
    mx, my = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    dx, dy = x1 - x0, y1 - y0
    nx, ny = -dy * bulge, dx * bulge
    return [(x0, y0), (x0, y0), (mx + nx, my + ny), (x1, y1), (x1, y1), (mx - nx, my - ny)]


def _lerp(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


class _Pen:
    """Draws unit-square geometry (-1..1, y down) at a centre and size."""

    __slots__ = ("c", "cx", "cy", "k", "col", "w", "tags", "ids", "detail")

    def __init__(self, canvas, cx, cy, size, color, width, tags):
        self.c = canvas
        self.cx, self.cy = float(cx), float(cy)
        self.k = float(size) / 2.0
        self.col = color
        self.w = float(width) if width else max(1.5, float(size) / 14.0)
        self.tags = tags
        self.ids: list = []
        self.detail = size >= 30

    def sub(self, dx, dy, scale):
        """A pen for a part drawn smaller/offset, keeping the same stroke weight."""
        p = _Pen.__new__(_Pen)
        p.c, p.col, p.w, p.tags, p.ids, p.detail = self.c, self.col, self.w, self.tags, self.ids, self.detail
        p.cx, p.cy, p.k = self.cx + dx * self.k, self.cy + dy * self.k, self.k * scale
        return p

    def _xy(self, pts):
        cx, cy, k = self.cx, self.cy, self.k
        out = []
        for x, y in pts:
            out.append(cx + x * k)
            out.append(cy + y * k)
        return out

    def line(self, pts, smooth=False):
        self.ids.append(self.c.create_line(
            self._xy(pts), fill=self.col, width=self.w, capstyle="round",
            joinstyle="round", smooth=smooth, tags=self.tags))

    def shape(self, pts, smooth=False, fill=""):
        self.ids.append(self.c.create_polygon(
            self._xy(pts), outline=self.col, fill=fill, width=self.w,
            joinstyle="round", smooth=smooth, tags=self.tags))

    def solid(self, pts, smooth=False):
        self.shape(pts, smooth=smooth, fill=self.col)

    def circle(self, x, y, r, ry=None, fill=""):
        ry = r if ry is None else ry
        cx, cy, k = self.cx, self.cy, self.k
        self.ids.append(self.c.create_oval(
            cx + (x - r) * k, cy + (y - ry) * k, cx + (x + r) * k, cy + (y + ry) * k,
            outline=self.col, fill=fill, width=self.w, tags=self.tags))

    def dot(self, x, y, r=None):
        rp = self.w * 0.8 if r is None else max(self.w * 0.6, r * self.k)
        px, py = self.cx + x * self.k, self.cy + y * self.k
        self.ids.append(self.c.create_oval(px - rp, py - rp, px + rp, py + rp,
                                           fill=self.col, outline="", tags=self.tags))


# --------------------------------------------------------------------------- motifs
# Each motif draws into the unit square. Keep to a few primitives (< 40 items).

def _m_tea_leaf(p):
    # "two leaves and a bud": the plucking standard of Sylhet's tea gardens
    p.shape(_leaf(-0.32, 0.62, 0.5, -0.78, 0.3), smooth=True)
    p.shape(_leaf(-0.38, 0.6, -0.84, -0.22, 0.28), smooth=True)
    p.line([(-0.52, 0.9), (-0.32, 0.62), (0.36, -0.55)])
    if p.detail:
        base, tip = (-0.32, 0.62), (0.5, -0.78)
        for t, s in ((0.3, 0.2), (0.52, 0.17), (0.72, 0.12)):
            mx, my = _lerp(base, tip, t)
            ux, uy = 0.82 * 0.5, -1.4 * 0.5        # along the midrib, towards the tip
            nx, ny = 0.86, 0.5                       # across the leaf
            p.line([(mx - nx * s + ux * s * 0.5, my - ny * s + uy * s * 0.5), (mx, my),
                    (mx + nx * s + ux * s * 0.5, my + ny * s + uy * s * 0.5)])
        p.line([(-0.38, 0.6), (-0.7, 0.05)])


def _m_orange_fruit(p):
    p.circle(0, 0.16, 0.68)
    p.line([(0, -0.52), (0.04, -0.72)])
    p.shape(_leaf(0.04, -0.66, 0.62, -0.84, 0.32), smooth=True)
    if p.detail:
        p.line(_arc(0, 0.16, 0.46, 0.46, 115, 165, 8))
        for x, y in ((0.3, 0.32), (0.08, 0.5), (0.38, 0.06)):
            p.dot(x, y, 0.035)


def _m_chest(p):
    p.shape([(-0.76, -0.08), (0.76, -0.08), (0.76, 0.7), (-0.76, 0.7)])
    lid = [(-0.76, -0.08)] + _arc(0, -0.3, 0.76, 0.34, 180, 0, 15) + [(0.76, -0.08)]
    p.shape(lid)
    for x in (-0.44, 0.44):
        top = -0.3 - 0.34 * math.sqrt(max(0.0, 1 - (x / 0.76) ** 2))
        p.line([(x, top), (x, 0.7)])
    p.shape([(-0.13, -0.2), (0.13, -0.2), (0.13, 0.14), (-0.13, 0.14)])
    if p.detail:
        p.dot(0, -0.06, 0.05)
        p.line([(0, -0.02), (0, 0.06)])


def _m_tax_stamp(p):
    # a perforated revenue stamp with a round seal and value lines
    pts = []
    x0, y0, x1, y1 = -0.66, -0.84, 0.66, 0.84
    n_h, n_v = 6, 8
    for i in range(n_h):                 # top edge, scalloped
        xa = x0 + (x1 - x0) * i / n_h
        xb = x0 + (x1 - x0) * (i + 1) / n_h
        pts += [(xa, y0), ((xa + xb) / 2, y0 + 0.07)]
    for i in range(n_v):
        ya = y0 + (y1 - y0) * i / n_v
        yb = y0 + (y1 - y0) * (i + 1) / n_v
        pts += [(x1, ya), (x1 - 0.07, (ya + yb) / 2)]
    for i in range(n_h):
        xa = x1 - (x1 - x0) * i / n_h
        xb = x1 - (x1 - x0) * (i + 1) / n_h
        pts += [(xa, y1), ((xa + xb) / 2, y1 - 0.07)]
    for i in range(n_v):
        ya = y1 - (y1 - y0) * i / n_v
        yb = y1 - (y1 - y0) * (i + 1) / n_v
        pts += [(x0, ya), (x0 + 0.07, (ya + yb) / 2)]
    p.shape(pts)
    p.circle(0, -0.2, 0.3)
    p.line([(-0.36, 0.34), (0.36, 0.34)])
    if p.detail:
        p.line([(-0.22, 0.54), (0.22, 0.54)])
        star = []
        for i in range(10):
            a = math.radians(90 + 36 * i)
            rr = 0.15 if i % 2 == 0 else 0.065
            star.append((math.cos(a) * rr, -0.2 - math.sin(a) * rr))
        p.solid(star)


def _train_side(p):
    p.shape([(-0.88, -0.46), (0.5, -0.46), (0.86, -0.04), (0.86, 0.36), (-0.88, 0.36)])
    p.shape([(0.5, -0.32), (0.62, -0.32), (0.76, -0.12), (0.5, -0.12)])
    p.shape([(-0.66, -0.3), (-0.3, -0.3), (-0.3, -0.08), (-0.66, -0.08)])
    p.line([(-0.88, 0.12), (0.86, 0.12)])
    for x in (-0.55, 0.0, 0.55):
        p.circle(x, 0.5, 0.13)
    p.line([(-0.95, 0.7), (0.95, 0.7)])
    if p.detail:
        p.shape([(-0.12, -0.3), (0.22, -0.3), (0.22, -0.08), (-0.12, -0.08)])


def _m_train(p):
    _train_side(p)


def _m_dome(p):
    p.shape([(-0.6, 0.1), (0.6, 0.1), (0.6, 0.84), (-0.6, 0.84)])
    door = [(-0.2, 0.84)] + _arc(0, 0.48, 0.2, 0.2, 180, 0, 20) + [(0.2, 0.84)]
    p.line(door)
    p.line([(-0.5, 0.1), (-0.5, -0.02), (0.5, -0.02), (0.5, 0.1)])
    p.line([(-0.42, -0.02), (-0.66, -0.34), (-0.18, -0.58), (0, -0.74), (0, -0.74),
            (0.18, -0.58), (0.66, -0.34), (0.42, -0.02)], smooth=True)
    p.line([(0, -0.74), (0, -0.92)])
    if p.detail:
        for s in (-1, 1):
            x = 0.8 * s
            p.line([(x - 0.07 * s, 0.84), (x - 0.07 * s, -0.12)])
            p.line([(x + 0.07 * s, 0.84), (x + 0.07 * s, -0.12)])
            p.line([(x - 0.1, -0.12), (x, -0.32), (x + 0.1, -0.12)])


def _m_question(p):
    p.circle(0, 0, 0.86)
    hook = _arc(0, -0.2, 0.28, 0.27, 160, -40, 14) + [(0.0, 0.12), (0.0, 0.22)]
    p.line(hook)
    p.dot(0, 0.48, 0.075)


def _m_shop(p):
    p.shape([(-0.8, -0.56), (0.8, -0.56), (0.9, -0.2), (-0.9, -0.2)])
    sc = []
    for i in range(4):
        xa = -0.9 + 0.45 * i
        sc += _arc(xa + 0.225, -0.2, 0.225, 0.15, 180, 360, 30)
    p.line(sc)
    for i in (1, 2, 3):
        p.line([(-0.8 + 0.4 * i, -0.56), (-0.9 + 0.45 * i, -0.2)])
    p.line([(-0.74, -0.05), (-0.74, 0.84)])
    p.line([(0.74, -0.05), (0.74, 0.84)])
    p.line([(-0.9, 0.84), (0.9, 0.84)])
    p.shape([(0.12, 0.24), (0.48, 0.24), (0.48, 0.84), (0.12, 0.84)])
    p.shape([(-0.56, 0.16), (-0.08, 0.16), (-0.08, 0.52), (-0.56, 0.52)])
    if p.detail:
        p.line([(-0.32, 0.16), (-0.32, 0.52)])
        p.dot(0.2, 0.56, 0.03)


def _m_clock_bridge(p):
    # Ali Amjad's clock beside the Keane Bridge's curved steel spans on the Surma
    p.shape([(-0.8, -0.42), (-0.44, -0.42), (-0.44, 0.62), (-0.8, 0.62)])
    p.line([(-0.86, -0.42), (-0.62, -0.84), (-0.38, -0.42)])
    p.circle(-0.62, -0.16, 0.13)
    p.line([(-0.44, 0.28), (0.95, 0.28)])
    p.line(_arc(0.03, 0.28, 0.27, 0.38, 180, 0, 15))
    p.line(_arc(0.6, 0.28, 0.3, 0.42, 180, 0, 15))
    p.line(_wave(-0.95, 0.95, 0.68, 0.05, 4))
    if p.detail:
        p.line([(-0.62, -0.24), (-0.62, -0.16), (-0.55, -0.16)])


def _m_bars(p):
    frame = [(-0.62, 0.84), (-0.62, -0.28)] + _arc(0, -0.28, 0.62, 0.5, 180, 0, 15) + \
        [(0.62, -0.28), (0.62, 0.84)]
    p.shape(frame)
    for x in (-0.31, 0.0, 0.31):
        top = -0.28 - 0.5 * math.sqrt(max(0.0, 1 - (x / 0.62) ** 2))
        p.line([(x, top), (x, 0.84)])
    p.line([(-0.62, 0.22), (0.62, 0.22)])
    if p.detail:
        p.line([(-0.62, -0.28), (0.62, -0.28)])


def _bez(a, c, b, n=10):
    out = []
    for i in range(n + 1):
        t = i / n
        out.append(((1 - t) ** 2 * a[0] + 2 * (1 - t) * t * c[0] + t * t * b[0],
                    (1 - t) ** 2 * a[1] + 2 * (1 - t) * t * c[1] + t * t * b[1]))
    return out


def _m_junction(p):
    # a rail switch seen from above: the main line runs straight up, a branch
    # line peels away to the right, with a signal post beside the points
    g = 0.13
    xm = -0.38
    for s in (-1, 1):                                  # main line rails
        p.line([(xm + g * s, 0.92), (xm + g * s, -0.92)])
    for y in (0.7, 0.3, -0.1, -0.5) if p.detail else (0.6, -0.2):
        p.line([(xm - g - 0.1, y), (xm + g + 0.1, y)])
    # branch: a curve leaving the main line, drawn as two offset rails
    centre = _bez((xm, 0.92), (xm, -0.05), (0.62, -0.92), 12)
    right, left = [], []
    for i in range(len(centre)):
        a = centre[max(0, i - 1)]
        b = centre[min(len(centre) - 1, i + 1)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / L, dx / L
        right.append((centre[i][0] - nx * g, centre[i][1] - ny * g))
        left.append((centre[i][0] + nx * g, centre[i][1] + ny * g))
    p.line(right[3:])
    p.line([q for q in left if q[0] > xm + g + 0.02])
    # signal post
    p.line([(0.7, 0.9), (0.7, 0.12)])
    p.circle(0.7, -0.02, 0.14)
    if p.detail:
        p.dot(0.7, -0.02, 0.05)
        p.line([(0.56, 0.9), (0.84, 0.9)])


def _m_bulb(p):
    glass = [(-0.18, 0.36), (-0.2, 0.22)] + _arc(0, -0.2, 0.44, 0.44, 222, -42, 14) + \
        [(0.2, 0.22), (0.18, 0.36)]
    p.line(glass, smooth=True)
    p.line([(-0.2, 0.46), (0.2, 0.46)])
    p.line([(-0.18, 0.6), (0.18, 0.6)])
    p.line(_arc(0, 0.62, 0.14, 0.14, 180, 360, 30))
    for a in (90, 30, 150, -10, 190):
        r0, r1 = 0.58, 0.76
        ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
        p.line([(ca * r0, -0.2 - sa * r0), (ca * r1, -0.2 - sa * r1)])
    if p.detail:
        p.line(_arc(0, -0.2, 0.26, 0.26, 115, 165, 10))


def _m_sweet(p):
    # sweets heaped on a brass plate (monda / chhanamukhi)
    for x, y in ((-0.31, 0.2), (0.31, 0.2), (0.0, -0.3)):
        p.circle(x, y, 0.28)
    p.line([(-0.88, 0.5), (0.88, 0.5)])
    p.line([(-0.72, 0.5), (-0.5, 0.7), (0.5, 0.7), (0.72, 0.5)], smooth=True)
    p.line([(-0.24, 0.84), (0.24, 0.84)])
    if p.detail:
        for x, y in ((-0.31, 0.2), (0.31, 0.2), (0.0, -0.3)):
            p.line(_arc(x, y, 0.17, 0.17, 110, 160, 10))


def _m_book(p):
    for s in (-1, 1):
        pts = [(0, -0.48), (0, -0.48), (0.42 * s, -0.7), (0.86 * s, -0.6), (0.86 * s, -0.6),
               (0.86 * s, 0.52), (0.86 * s, 0.52), (0.42 * s, 0.42), (0, 0.62), (0, 0.62)]
        p.shape(pts, smooth=True)
        if p.detail:
            for i, y in enumerate((-0.32, -0.08, 0.16)):
                x2 = 0.68 if i < 2 else 0.5
                p.line([(0.16 * s, y), (0.42 * s, y - 0.1), (x2 * s, y - 0.06)], smooth=True)
    p.line([(-0.95, -0.42), (-0.95, 0.7), (-0.06, 0.8), (0.06, 0.8), (0.95, 0.7), (0.95, -0.42)])


def _m_arch_bridge(p):
    p.line([(-0.95, 0.22), (0.95, 0.22)])
    p.line(_arc(0, 0.22, 0.78, 0.84, 180, 0, 12))
    for x in (-0.48, -0.16, 0.16, 0.48):
        top = 0.22 - 0.84 * math.sqrt(max(0.0, 1 - (x / 0.78) ** 2))
        p.line([(x, top), (x, 0.22)])
    for x in (-0.78, 0.78):
        p.line([(x, 0.22), (x, 0.52)])
    p.line(_wave(-0.95, 0.95, 0.7, 0.05, 4))


def _m_scale(p):
    p.line([(0, -0.66), (0, 0.72)])
    p.line([(-0.36, 0.84), (0.36, 0.84), (0.2, 0.72), (-0.2, 0.72), (-0.36, 0.84)])
    p.line([(-0.68, -0.5), (0.68, -0.5)])
    p.circle(0, -0.74, 0.08)
    for s in (-1, 1):
        x = 0.68 * s
        p.line([(x - 0.26, 0.1), (x, -0.5), (x + 0.26, 0.1)])
        p.line([(x - 0.3, 0.1)] + _arc(x, 0.1, 0.3, 0.2, 180, 360, 20) + [(x + 0.3, 0.1)])


def _m_tea_cup(p):
    cup = [(-0.58, -0.06), (-0.58, -0.06), (-0.52, 0.4), (-0.3, 0.56), (0.3, 0.56),
           (0.52, 0.4), (0.58, -0.06), (0.58, -0.06)]
    p.shape(cup, smooth=True)
    p.line(_arc(0.58, 0.16, 0.22, 0.18, 100, -90, 20))
    p.line([(-0.86, 0.66), (0, 0.82), (0.86, 0.66)], smooth=True)
    for x in (-0.16, 0.16):
        p.line([(x, -0.22), (x - 0.12, -0.4), (x + 0.04, -0.6), (x - 0.08, -0.84)], smooth=True)


def _m_hill(p):
    # Batali Hill: the city's highest summit, marked by a pennant
    p.line([(-0.92, 0.72), (-0.5, 0.2), (-0.2, -0.5), (-0.2, -0.5), (0.1, 0.0), (0.56, 0.72)],
           smooth=True)
    p.line([(0.2, 0.18), (0.5, -0.16), (0.5, -0.16), (0.92, 0.72)], smooth=True)
    p.line([(-0.95, 0.72), (0.95, 0.72)])
    p.line([(-0.2, -0.5), (-0.2, -0.9)])
    p.solid([(-0.2, -0.9), (0.12, -0.81), (-0.2, -0.72)])


def _m_ghat(p):
    steps = [(-0.95, -0.3), (-0.52, -0.3), (-0.52, -0.06), (-0.27, -0.06), (-0.27, 0.18),
             (-0.02, 0.18), (-0.02, 0.42), (0.23, 0.42), (0.23, 0.66)]
    p.line(steps)
    p.line(_wave(0.05, 0.95, 0.56, 0.05, 2))
    p.line(_wave(-0.4, 0.95, 0.78, 0.05, 3))
    # a small pavilion (chhatri) on the top landing
    p.line([(-0.88, -0.3), (-0.88, -0.56)])
    p.line([(-0.58, -0.3), (-0.58, -0.56)])
    p.line([(-0.94, -0.56), (-0.52, -0.56)])
    p.line(_arc(-0.73, -0.56, 0.2, 0.26, 180, 0, 20))
    if p.detail:
        p.line([(-0.73, -0.82), (-0.73, -0.92)])
        p.line(_wave(0.35, 0.9, 0.34, 0.04, 1.5))


def _m_leaf(p):
    # a henna (mehedi) sprig: a curved stem with paired small leaves
    stem = [(-0.55, 0.9), (-0.1, 0.25), (0.2, -0.2), (0.48, -0.82)]
    p.line(stem, smooth=True)
    pairs = [((-0.34, 0.52), (-0.78, 0.3), (0.06, 0.66)),
             ((-0.08, 0.14), (-0.52, -0.12), (0.36, 0.28)),
             ((0.16, -0.26), (-0.22, -0.56), (0.62, -0.2))]
    for base, lt, rt in pairs:
        p.shape(_leaf(base[0], base[1], lt[0], lt[1], 0.3), smooth=True)
        p.shape(_leaf(base[0], base[1], rt[0], rt[1], 0.3), smooth=True)
    p.shape(_leaf(0.4, -0.62, 0.56, -0.96, 0.3), smooth=True)


def _m_wrestlers(p):
    # Jabbar's Boli Khela: one wrestler stands tall and wraps his rival's back while
    # the other drives in low, shoulder first, arms round the waist
    p.circle(-0.36, -0.66, 0.14)
    p.line([(-0.32, -0.5), (-0.4, 0.08)])                                   # A torso
    p.line([(-0.4, 0.08), (-0.66, 0.84)])
    p.line([(-0.4, 0.08), (-0.16, 0.44), (-0.2, 0.84)])
    p.line([(-0.32, -0.42), (0.0, -0.36), (0.26, -0.16)])                   # A arm over
    p.circle(-0.02, -0.26, 0.13)
    p.line([(0.1, -0.2), (0.52, 0.02)])                                     # B torso, bent
    p.line([(0.52, 0.02), (0.84, 0.84)])
    p.line([(0.52, 0.02), (0.36, 0.42), (0.46, 0.84)])
    p.line([(0.12, -0.12), (-0.14, 0.04), (-0.38, -0.02)])                  # B arm round waist
    p.line([(-0.95, 0.86), (0.95, 0.86)])


def _m_tower(p):
    p.shape([(-0.3, -0.52), (0.3, -0.52), (0.3, 0.84), (-0.3, 0.84)])
    p.line([(-0.18, -0.52), (-0.18, -0.68), (0.18, -0.68), (0.18, -0.52)])
    p.line([(0, -0.68), (0, -0.94)])
    p.shape([(0.3, 0.2), (0.72, 0.2), (0.72, 0.84), (0.3, 0.84)])
    p.shape([(-0.72, 0.42), (-0.3, 0.42), (-0.3, 0.84), (-0.72, 0.84)])
    p.line([(-0.92, 0.84), (0.92, 0.84)])
    if p.detail:
        p.line([(-0.1, -0.36), (-0.1, 0.7)])
        p.line([(0.1, -0.36), (0.1, 0.7)])
        for y in (-0.1, 0.2, 0.5):
            p.line([(-0.18, y), (0.18, y)])
        p.line([(0.42, 0.42), (0.6, 0.42)])
        p.line([(-0.6, 0.6), (-0.42, 0.6)])


def _m_kolshi(p):
    body = [(-0.34, -0.8), (-0.34, -0.8), (-0.18, -0.66), (-0.2, -0.5), (-0.84, -0.22),
            (-0.84, 0.48), (-0.3, 0.88), (0.3, 0.88), (0.84, 0.48), (0.84, -0.22),
            (0.2, -0.5), (0.18, -0.66), (0.34, -0.8), (0.34, -0.8)]
    p.shape(body, smooth=True)
    p.line([(-0.6, -0.1), (0, 0.0), (0.6, -0.1)], smooth=True)
    if p.detail:
        zz = []
        for i in range(9):
            x = -0.64 + 1.28 * i / 8
            zz.append((x, 0.12 + (0.0 if i % 2 == 0 else 0.12) + 0.04 * (1 - (x / 0.64) ** 2)))
        p.line(zz)
        p.line([(-0.24, -0.66), (0.24, -0.66)])


def _m_hill_lake(p):
    p.line([(-0.95, 0.16), (-0.5, -0.64), (-0.5, -0.64), (0.02, 0.16)], smooth=True)
    p.line([(-0.22, -0.06), (0.4, -0.46), (0.4, -0.46), (0.95, 0.16)], smooth=True)
    p.line([(-0.95, 0.16), (0.95, 0.16)])
    p.line(_wave(-0.8, 0.8, 0.42, 0.05, 3.5))
    p.line(_wave(-0.55, 0.55, 0.64, 0.05, 2.5))
    p.line(_wave(-0.3, 0.3, 0.84, 0.04, 1.5))


def _hull(p, y=0.0):
    pts = [(-0.92, y - 0.16), (-0.92, y - 0.16), (-0.5, y + 0.32), (0.5, y + 0.32),
           (0.92, y - 0.16), (0.92, y - 0.16), (0.5, y + 0.06), (-0.5, y + 0.06)]
    p.shape(pts, smooth=True)


def _m_lake_boat(p):
    _hull(p, 0.12)
    p.line([(-0.42, 0.18)] + _arc(0, 0.18, 0.42, 0.5, 180, 0, 15) + [(0.42, 0.18)])
    p.line(_wave(-0.85, 0.85, 0.66, 0.05, 3.5))
    if p.detail:
        p.line(_arc(0, 0.18, 0.24, 0.3, 170, 10, 20))
        p.line(_wave(-0.5, 0.5, 0.86, 0.04, 2))


def _m_umbrella_roof(p):
    # Kamalapur station: a row of shallow umbrella shells, each on one column,
    # over the platform and the rails
    n = 3
    x0, x1 = -0.94, 0.94
    wseg = (x1 - x0) / n
    roof = []
    for i in range(n):
        xa = x0 + wseg * i
        xc = xa + wseg / 2
        roof += [(xa, -0.16)] + _arc(xc, -0.2, wseg / 2 - 0.04, 0.3, 172, 8, 14) + \
            [(xa + wseg, -0.16)]
    p.line(roof)
    for i in range(n):
        xc = x0 + wseg * (i + 0.5)
        p.line([(xc, -0.5), (xc, 0.36)])
        if p.detail:
            p.line([(xc - 0.2, -0.3), (xc, -0.12), (xc + 0.2, -0.3)])
    p.line([(-0.95, 0.36), (0.95, 0.36)])
    p.line([(-0.95, 0.72), (0.95, 0.72)])


def _m_lake_trees(p):
    p.circle(-0.38, -0.34, 0.36)
    p.line([(-0.38, 0.02), (-0.38, 0.36)])
    p.circle(0.34, -0.14, 0.27)
    p.line([(0.34, 0.13), (0.34, 0.36)])
    p.line([(-0.95, 0.36), (0.95, 0.36)])
    p.line(_wave(-0.8, 0.8, 0.6, 0.05, 3.5))
    if p.detail:
        p.line(_wave(-0.5, 0.5, 0.82, 0.04, 2))
        p.line(_arc(-0.38, -0.34, 0.2, 0.2, 110, 170, 10))
        p.line([(-0.38, 0.12), (-0.24, 0.0)])


def _m_diamond(p):
    p.shape([(-0.42, -0.55), (0.42, -0.55), (0.82, -0.18), (0, 0.82), (-0.82, -0.18)])
    p.line([(-0.82, -0.18), (0.82, -0.18)])
    p.line([(-0.42, -0.55), (-0.24, -0.18), (0, -0.55), (0.24, -0.18), (0.42, -0.55)])
    if p.detail:
        p.line([(-0.24, -0.18), (0, 0.82), (0.24, -0.18)])
        p.line([(0.78, -0.92), (0.78, -0.6)])
        p.line([(0.62, -0.76), (0.94, -0.76)])


def _m_towers(p):
    p.shape([(-0.82, -0.16), (-0.3, -0.16), (-0.3, 0.5), (-0.82, 0.5)])
    p.shape([(-0.3, -0.78), (0.2, -0.78), (0.2, 0.5), (-0.3, 0.5)])
    p.shape([(0.2, -0.42), (0.78, -0.42), (0.78, 0.5), (0.2, 0.5)])
    p.line(_wave(-0.9, 0.9, 0.68, 0.05, 4))
    if p.detail:
        p.line(_wave(-0.5, 0.5, 0.86, 0.04, 2))
        p.line([(-0.05, -0.6), (-0.05, 0.32)])
        p.line([(-0.56, 0.0), (-0.56, 0.32)])
        p.line([(0.49, -0.24), (0.49, 0.32)])


def _m_whistle(p):
    # a referee's pea whistle: round chamber, flat mouthpiece, a blast of sound
    cx, cy, r = -0.36, 0.34, 0.44
    ytop, ybot = cy - r, cy - 0.12
    a_end = math.degrees(math.asin((cy - ybot) / r))
    outline = [(0.66, ybot), (0.66, ytop)] + _arc(cx, cy, r, r, 90, a_end - 360, 14)
    outline.append((0.66, ybot))
    p.shape(outline)
    p.circle(cx, cy, 0.14)
    for a in (20, 50, 80):
        ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
        p.line([(0.62 + ca * 0.16, -0.24 - sa * 0.16), (0.62 + ca * 0.36, -0.24 - sa * 0.36)])
    if p.detail:
        p.line([(-0.06, ytop), (-0.06, ytop + 0.12), (0.16, ytop + 0.12), (0.16, ytop)])


def _petal(cx, cy, ang, r0, r1, hw):
    a = math.radians(ang)
    ux, uy = math.cos(a), -math.sin(a)
    nx, ny = -uy, ux
    b = (cx + ux * r0, cy + uy * r0)
    mid = r0 + (r1 - r0) * 0.5
    return [b, b,
            (cx + ux * mid + nx * hw, cy + uy * mid + ny * hw),
            (cx + ux * r1 + nx * hw * 0.7, cy + uy * r1 + ny * hw * 0.7),
            (cx + ux * r1 - nx * hw * 0.7, cy + uy * r1 - ny * hw * 0.7),
            (cx + ux * mid - nx * hw, cy + uy * mid - ny * hw)]


def _m_flower(p):
    cx, cy = 0.0, -0.3
    for i in range(5):
        p.shape(_petal(cx, cy, 90 + 72 * i, 0.14, 0.56, 0.2), smooth=True)
    p.circle(cx, cy, 0.12)
    p.line([(0, -0.18), (0.02, 0.4), (-0.04, 0.9)], smooth=True)
    p.shape(_leaf(0.0, 0.52, -0.5, 0.3, 0.3), smooth=True)
    p.shape(_leaf(0.0, 0.7, 0.46, 0.5, 0.3), smooth=True)


def _shapla(p, water=True):
    by = 0.36 if water else 0.5
    p.shape([(0, by), (0, by), (0.34, by - 0.56), (0, by - 1.18), (0, by - 1.18),
             (-0.34, by - 0.56)], smooth=True)
    for s in (-1, 1):
        p.line([(0.06 * s, by - 0.02), (0.62 * s, by - 0.28), (0.66 * s, by - 0.86),
                (0.66 * s, by - 0.86), (0.4 * s, by - 0.58), (0.25 * s, by - 0.4)], smooth=True)
        p.line([(0.12 * s, by), (0.84 * s, by - 0.04), (0.9 * s, by - 0.5),
                (0.9 * s, by - 0.5), (0.7 * s, by - 0.28), (0.58 * s, by - 0.2)], smooth=True)
    if water:
        p.line(_wave(-0.86, 0.86, 0.6, 0.05, 3.5))
        if p.detail:
            p.line(_wave(-0.5, 0.5, 0.82, 0.04, 2))
    else:
        p.line([(-0.62, by + 0.2), (0, by + 0.3), (0.62, by + 0.2)], smooth=True)


def _m_shapla(p):
    _shapla(p, True)


def _rickshaw(p):
    # cycle rickshaw from the side: big passenger wheel, folding hood, driver in front
    p.circle(-0.42, 0.48, 0.36)
    p.circle(0.64, 0.62, 0.22)
    p.line([(-0.42, 0.48), (0.16, 0.36), (0.64, 0.62)])                 # chassis
    p.line([(0.64, 0.62), (0.56, -0.1)])                                # steering column
    p.line([(0.42, -0.14), (0.72, -0.14)])                              # handlebar
    p.line([(0.16, 0.36), (0.2, 0.0)])                                  # saddle post
    p.line([(0.08, 0.0), (0.32, 0.0)])                                  # saddle
    # passenger seat under a folding hood: a quarter fan hinged at the seat back
    hinge = (-0.36, 0.02)
    hood = [hinge] + _arc(hinge[0], hinge[1], 0.48, 0.84, 180, 62, 12)
    p.shape(hood)
    p.line([(-0.84, 0.02), (-0.02, 0.02), (0.06, -0.08)])
    if p.detail:
        for a in (140, 100):
            ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
            p.line([hinge, (hinge[0] + ca * 0.48, hinge[1] - sa * 0.84)])
        p.dot(-0.42, 0.48, 0.06)
        p.dot(0.64, 0.62, 0.05)


def _m_sun_rickshaw(p):
    sun = p.sub(0.56, -0.58, 1.0)
    sun.circle(0, 0, 0.2)
    for i in range(8):
        a = math.radians(i * 45)
        sun.line([(math.cos(a) * 0.3, math.sin(a) * 0.3), (math.cos(a) * 0.42, math.sin(a) * 0.42)])
    _rickshaw(p.sub(-0.12, 0.16, 0.8))


def _t_boat(p):
    _hull(p, 0.36)
    p.line([(-0.06, 0.42), (-0.06, -0.86)])
    p.shape([(-0.06, -0.86), (-0.06, -0.86), (0.5, -0.66), (0.64, 0.16), (0.64, 0.16),
             (-0.06, 0.16)], smooth=True)
    if p.detail:
        p.line([(-0.06, -0.3), (0.56, -0.3)])
        p.line([(-0.06, -0.86), (-0.72, 0.26)])


def _t_tiger(p):
    for s in (-1, 1):
        p.line(_arc(0.5 * s, -0.5, 0.2, 0.2, 200 if s > 0 else -20,
                    -20 if s > 0 else 200, 20))
    face = [(0, -0.64), (0.56, -0.56), (0.8, -0.06), (0.76, 0.2), (0.86, 0.34),
            (0.5, 0.66), (0, 0.76), (-0.5, 0.66), (-0.86, 0.34), (-0.76, 0.2),
            (-0.8, -0.06), (-0.56, -0.56)]
    p.shape(face, smooth=True)
    p.dot(-0.26, -0.1, 0.08)
    p.dot(0.26, -0.1, 0.08)
    p.solid([(-0.12, 0.16), (0.12, 0.16), (0, 0.28)])
    p.line([(-0.22, 0.44), (-0.1, 0.48), (0, 0.38), (0.1, 0.48), (0.22, 0.44)], smooth=True)
    p.line([(0, -0.6), (0, -0.4)])
    if p.detail:
        p.line([(-0.2, -0.58), (-0.16, -0.42)])
        p.line([(0.2, -0.58), (0.16, -0.42)])
        for s in (-1, 1):
            p.line([(0.8 * s, -0.02), (0.56 * s, 0.06)])
            p.line([(0.8 * s, 0.3), (0.58 * s, 0.26)])


def _t_hilsa(p):
    body = [(0.86, 0.0), (0.86, 0.0), (0.4, -0.4), (-0.3, -0.36), (-0.62, 0.0), (-0.62, 0.0),
            (-0.3, 0.34), (0.4, 0.4)]
    p.shape(body, smooth=True)
    p.shape([(-0.62, 0.0), (-0.94, -0.36), (-0.8, 0.0), (-0.94, 0.36)])
    p.dot(0.56, -0.06, 0.06)
    p.line(_arc(0.66, 0.0, 0.3, 0.3, 140, 220, 20))
    if p.detail:
        p.line([(0.0, -0.37), (-0.12, -0.58), (-0.28, -0.36)])
        p.line([(-0.3, 0.36), (-0.12, 0.54), (0.06, 0.37)])


def _t_shapla(p):
    _shapla(p, False)


def _t_jackfruit(p):
    # a jackfruit hanging from its stalk, the knobbly rind as scattered dots
    p.circle(0.0, 0.16, 0.56, 0.7)
    p.line([(0, -0.54), (0.06, -0.8)])
    p.line([(-0.3, -0.88), (0.42, -0.84)])
    p.shape(_leaf(0.42, -0.84, 0.84, -0.56, 0.3), smooth=True)
    if p.detail:
        for x, y in ((-0.22, -0.2), (0.2, -0.16), (-0.32, 0.14), (0.04, 0.06), (0.34, 0.18),
                     (-0.18, 0.44), (0.2, 0.46), (0.0, 0.7)):
            p.dot(x, y, 0.045)


def _fallback(p):
    p.circle(0, 0, 0.7)
    p.shape([(0, -0.34), (0.34, 0), (0, 0.34), (-0.34, 0)])


_MOTIFS = {
    "arch_bridge": _m_arch_bridge, "bars": _m_bars, "book": _m_book, "bulb": _m_bulb,
    "chest": _m_chest, "clock_bridge": _m_clock_bridge, "diamond": _m_diamond,
    "dome": _m_dome, "flower": _m_flower, "ghat": _m_ghat, "hill": _m_hill,
    "hill_lake": _m_hill_lake, "junction": _m_junction, "kolshi": _m_kolshi,
    "lake_boat": _m_lake_boat, "lake_trees": _m_lake_trees, "leaf": _m_leaf,
    "orange_fruit": _m_orange_fruit, "question": _m_question, "scale": _m_scale,
    "shapla": _m_shapla, "shop": _m_shop, "sun_rickshaw": _m_sun_rickshaw,
    "sweet": _m_sweet, "tax_stamp": _m_tax_stamp, "tea_cup": _m_tea_cup,
    "tea_leaf": _m_tea_leaf, "tower": _m_tower, "towers": _m_towers, "train": _m_train,
    "umbrella_roof": _m_umbrella_roof, "whistle": _m_whistle, "wrestlers": _m_wrestlers,
    "token:0": _t_boat, "token:1": _rickshaw, "token:2": _t_tiger, "token:3": _t_hilsa,
    "token:4": _t_shapla, "token:5": _t_jackfruit,
}
MOTIF_KEYS = tuple(sorted(k for k in _MOTIFS if not k.startswith("token:")))


def draw_motif(canvas, key: str, cx: float, cy: float, size: float, color: str,
               tags=(), width: float | None = None) -> list[int]:
    """Draw the line-art icon `key` centred on (cx, cy) inside a size x size box.

    Ink on paper (THEME['ink']) or gold on felt (THEME['gold']). `width` overrides the
    stroke (default size/14, min 1.5). Unknown keys draw a neutral fallback glyph.
    """
    p = _Pen(canvas, cx, cy, size, color, width, tags)
    fn = _MOTIFS.get(str(key), _fallback)
    try:
        fn(p)
    except Exception:            # a drawing bug must never break the game screen
        for i in p.ids:
            canvas.delete(i)
        p.ids.clear()
        _fallback(p)
    return p.ids


# --------------------------------------------------------------------------- pieces

def draw_token(canvas, index: int, cx, cy, r, tags=(), color: str | None = None) -> list[int]:
    """A player coin: offset shadow, coloured disc, 2 px light rim, line silhouette."""
    col = color or token_color(index)
    ids = []
    off = max(1.0, r * 0.12)
    ids.append(canvas.create_oval(cx - r + off * 0.6, cy - r + off, cx + r + off * 0.6, cy + r + off,
                                  fill=THEME["ink"], outline="", tags=tags))
    ids.append(canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=col,
                                  outline=THEME["text_hi"], width=2, tags=tags))
    line_col = text_on(col)
    size = r * 1.36
    ids += draw_motif(canvas, "token:%d" % (int(index) % 6), cx, cy, size, line_col, tags,
                      width=max(1.5, size / 13.0))
    return ids


def draw_house(canvas, x, y, s, tags=(), fill: str | None = None) -> list[int]:
    """A small house in an s x s box whose top-left corner is (x, y)."""
    # Paper body with an ink outline reads on every band colour, light or dark.
    f = fill or THEME["paper"]
    ink = THEME["ink"]
    lw = max(1.0, s / 12.0)
    ids = [canvas.create_polygon(x + 0.14 * s, y + 0.44 * s, x + 0.5 * s, y + 0.1 * s,
                                 x + 0.86 * s, y + 0.44 * s, x + 0.86 * s, y + 0.92 * s,
                                 x + 0.14 * s, y + 0.92 * s, fill=f, outline=ink, width=lw,
                                 joinstyle="round", tags=tags),
           canvas.create_line(x + 0.04 * s, y + 0.52 * s, x + 0.5 * s, y + 0.08 * s,
                              x + 0.96 * s, y + 0.52 * s, fill=ink, width=lw * 1.6,
                              capstyle="round", joinstyle="round", tags=tags)]
    if s >= 10:
        ids.append(canvas.create_rectangle(x + 0.41 * s, y + 0.62 * s, x + 0.59 * s, y + 0.92 * s,
                                           fill=ink, outline="", tags=tags))
    return ids


def draw_hotel(canvas, x, y, s, tags=(), fill: str | None = None) -> list[int]:
    """A hotel: a wider block with a flag, 1.4*s wide and s tall, top-left at (x, y)."""
    f = fill or THEME["paper"]
    ink = THEME["ink"]
    w = HOTEL_RATIO * s
    lw = max(1.0, s / 12.0)
    cx = x + w / 2
    ids = [canvas.create_rectangle(x + 0.08 * s, y + 0.3 * s, x + w - 0.08 * s, y + 0.92 * s,
                                   fill=f, outline=ink, width=lw, tags=tags),
           canvas.create_line(x + 0.02 * s, y + 0.3 * s, x + w - 0.02 * s, y + 0.3 * s, fill=ink,
                              width=lw * 1.6, capstyle="round", tags=tags),
           canvas.create_line(cx, y + 0.3 * s, cx, y + 0.02 * s, fill=ink, width=lw,
                              capstyle="round", tags=tags),
           canvas.create_polygon(cx, y + 0.02 * s, cx + 0.3 * s, y + 0.09 * s, cx, y + 0.17 * s,
                                 fill=ink, outline=ink, width=1, tags=tags)]
    if s >= 10:
        ids.append(canvas.create_rectangle(cx - 0.1 * s, y + 0.66 * s, cx + 0.1 * s, y + 0.92 * s,
                                           fill=ink, outline="", tags=tags))
        for wx in (-0.42, 0.42):
            for wy in (0.42, 0.66):
                ids.append(canvas.create_rectangle(cx + (wx - 0.08) * s, y + wy * s,
                                                   cx + (wx + 0.08) * s, y + (wy + 0.12) * s,
                                                   fill=ink, outline="", tags=tags))
        ids.append(canvas.create_rectangle(cx - 0.08 * s, y + 0.42 * s, cx + 0.08 * s,
                                           y + 0.54 * s, fill=ink, outline="", tags=tags))
    return ids


_PIPS = {1: ((0, 0),), 2: ((-1, -1), (1, 1)), 3: ((-1, -1), (0, 0), (1, 1)),
         4: ((-1, -1), (1, -1), (-1, 1), (1, 1)),
         5: ((-1, -1), (1, -1), (0, 0), (-1, 1), (1, 1)),
         6: ((-1, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (1, 1))}


def draw_dice(canvas, cx, cy, s, value: int, tags=()) -> list[int]:
    """An ivory die of side s centred on (cx, cy): shadow, edge, face and ink pips."""
    h = s / 2.0
    r = s * 0.2
    ids = [rounded_rect(canvas, cx - h + s * 0.05, cy - h + s * 0.1, cx + h + s * 0.05,
                        cy + h + s * 0.1, r, fill=THEME["ink"], outline="", tags=tags),
           rounded_rect(canvas, cx - h, cy - h + s * 0.06, cx + h, cy + h + s * 0.06, r,
                        fill=THEME["paper_edge"], outline="", tags=tags),
           rounded_rect(canvas, cx - h, cy - h, cx + h, cy + h, r, fill=THEME["paper"],
                        outline=THEME["paper_edge"], width=1, tags=tags)]
    v = min(6, max(1, int(value)))
    pr = s * (0.1 if v == 1 else 0.082)
    d = s * 0.25
    for px, py in _PIPS[v]:
        x, y = cx + px * d, cy + py * d
        ids.append(canvas.create_oval(x - pr, y - pr, x + pr, y + pr, fill=THEME["ink"],
                                      outline="", tags=tags))
    return ids


# --------------------------------------------------------------------------- text helpers

# Tk frees an unnamed font as soon as no item uses it, and building a complex-script
# font (Tiro Bangla) costs tens of milliseconds. Keeping one named Font per spec
# makes the second tooltip/card as cheap as the first one after warm-up.
_FONT_OBJS: dict = {}


def _named(canvas, spec):
    key = (id(canvas.tk), tuple(spec))
    fo = _FONT_OBJS.get(key)
    if fo is not None and getattr(fo, "_tk", canvas.tk) is canvas.tk:
        return fo
    import tkinter.font as tkfont
    weight = "bold" if len(spec) > 2 and "bold" in str(spec[2]) else "normal"
    try:
        fo = tkfont.Font(root=canvas, family=spec[0], size=int(spec[1]), weight=weight)
    except Exception:
        return None
    if len(_FONT_OBJS) > 300:
        _FONT_OBJS.clear()
    _FONT_OBJS[key] = fo
    return fo


def _text(canvas, x, y, text, font, fill, tags, anchor="center", width=None, justify="center",
          angle=None):
    fo = _named(canvas, font)
    kw = {"text": text, "font": fo if fo is not None else font, "fill": fill, "anchor": anchor,
          "tags": tags, "justify": justify}
    if width:
        kw["width"] = int(width)
    if angle:
        kw["angle"] = angle
    return canvas.create_text(x, y, **kw)


def _fit(canvas, item, maxw, make_font, px, min_px=7, maxh=None):
    """Shrink a text item's pixel font until it fits maxw (and maxh).

    Jumps straight to the proportional size first, then steps down, so only one or
    two fonts are ever built.
    """
    for _ in range(6):
        bb = canvas.bbox(item)
        if not bb or px <= min_px:
            return px
        bw, bh = bb[2] - bb[0], bb[3] - bb[1]
        if bw <= maxw and (maxh is None or bh <= maxh):
            return px
        ratio = min(maxw / max(1.0, bw), 1.0)
        if maxh is not None and bh > maxh:
            ratio = min(ratio, math.sqrt(maxh / max(1.0, bh)))
        new = max(min_px, min(px - 1, int(px * ratio)))
        px = new
        fo = _named(canvas, make_font(-px))
        canvas.itemconfigure(item, font=fo if fo is not None else make_font(-px))
    return px


def draw_stamp(canvas, text, cx, cy, r, angle, color, fonts, tags=()) -> list[int]:
    """A rubber stamp: double ring, rotated text between two rules, end dots."""
    f = _fonts(fonts)
    ids = [canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=color,
                              width=max(2.0, r / 14.0), tags=tags),
           canvas.create_oval(cx - r * 0.84, cy - r * 0.84, cx + r * 0.84, cy + r * 0.84,
                              outline=color, width=max(1.0, r / 34.0), tags=tags)]
    a = math.radians(angle)
    ux, uy = math.cos(a), -math.sin(a)       # along the text
    nx, ny = -uy, ux                         # across the text (screen coords)
    for off in (-0.3, 0.3):
        x1, y1 = cx - ux * r * 0.62 + nx * r * off, cy - uy * r * 0.62 + ny * r * off
        x2, y2 = cx + ux * r * 0.62 + nx * r * off, cy + uy * r * 0.62 + ny * r * off
        ids.append(canvas.create_line(x1, y1, x2, y2, fill=color, width=max(1.0, r / 30.0),
                                      capstyle="round", tags=tags))
    for s in (-1, 1):
        dx, dy = cx + ux * r * 0.7 * s, cy + uy * r * 0.7 * s
        dr = max(1.5, r * 0.045)
        ids.append(canvas.create_oval(dx - dr, dy - dr, dx + dr, dy + dr, fill=color, outline="",
                                      tags=tags))
    px = max(8, int(r * 0.42))
    t = _text(canvas, cx, cy, text, f.display(-px), color, tags, angle=angle)
    ids.append(t)
    return ids


def nakshi_border(canvas, x1, y1, x2, y2, color, tags=()) -> list[int]:
    """A nakshi-kantha style frame: rules, a chain of diamonds, corner rosettes and
    a running stitch, all from repeated small geometric motifs."""
    ids = []
    lw = 1.5
    band = 9.0
    ids.append(canvas.create_rectangle(x1, y1, x2, y2, outline=color, width=lw, tags=tags))
    ids.append(canvas.create_rectangle(x1 + band, y1 + band, x2 - band, y2 - band,
                                       outline=color, width=1, tags=tags))
    # diamond chain: two out-of-phase zigzags between the two rules, per side
    mid = band / 2.0
    amp = band / 2.0 - 2.0
    sides = (((x1 + band, y1 + mid), (x2 - band, y1 + mid), False),
             ((x1 + band, y2 - mid), (x2 - band, y2 - mid), False),
             ((x1 + mid, y1 + band), (x1 + mid, y2 - band), True),
             ((x2 - mid, y1 + band), (x2 - mid, y2 - band), True))
    step = 9.0
    for (ax, ay), (bx, by), vertical in sides:
        length = (by - ay) if vertical else (bx - ax)
        n = max(2, int(round(length / step)))
        n += n % 2
        for phase in (1, -1):
            pts = []
            for i in range(n + 1):
                t = i / n
                off = amp * phase * (1 if i % 2 else -1) if 0 < i < n else 0.0
                if vertical:
                    pts += [ax + off, ay + (by - ay) * t]
                else:
                    pts += [ax + (bx - ax) * t, ay + off]
            ids.append(canvas.create_line(pts, fill=color, width=1, joinstyle="miter", tags=tags))
    # corner rosettes: a filled diamond in each corner square
    for cx, cy in ((x1 + mid, y1 + mid), (x2 - mid, y1 + mid), (x1 + mid, y2 - mid),
                   (x2 - mid, y2 - mid)):
        d = band / 2.0 - 0.5
        ids.append(canvas.create_polygon(cx, cy - d, cx + d, cy, cx, cy + d, cx - d, cy,
                                         fill=color, outline="", tags=tags))
    # running stitch (kantha) just inside
    ins = band + 4.0
    sx1, sy1, sx2, sy2 = x1 + ins, y1 + ins, x2 - ins, y2 - ins
    st, gap = 4.0, 3.0
    for (ax, ay, bx, by) in ((sx1, sy1, sx2, sy1), (sx1, sy2, sx2, sy2),
                             (sx1, sy1 + st + gap, sx1, sy2 - st - gap),
                             (sx2, sy1 + st + gap, sx2, sy2 - st - gap)):
        length = math.hypot(bx - ax, by - ay)
        n = int((length + gap) // (st + gap))
        if n <= 0:
            continue
        used = n * st + (n - 1) * gap
        start = (length - used) / 2.0
        ux, uy = (bx - ax) / length, (by - ay) / length
        for i in range(n):
            d0 = start + i * (st + gap)
            ids.append(canvas.create_line(ax + ux * d0, ay + uy * d0, ax + ux * (d0 + st),
                                          ay + uy * (d0 + st), fill=color, width=1, tags=tags))
    return ids


# --------------------------------------------------------------------------- banknotes

def draw_banknote(canvas, value: int, x, y, w, fonts, tags=()) -> list[int]:
    """Original play money (not a copy of any real note), w x w/2.2, top-left (x, y)."""
    f = _fonts(fonts)
    value = int(value)
    col = NOTE_COLORS.get(value) or NOTE_COLORS[min(NOTE_COLORS, key=lambda v: abs(v - value))]
    h = w / NOTE_RATIO
    ids = [rounded_rect(canvas, x, y, x + w, y + h, max(2.0, h * 0.05), fill=THEME["paper"],
                        outline=col, width=1.5, tags=tags)]
    m = max(3.0, h * 0.07)
    ix1, iy1, ix2, iy2 = x + m, y + m, x + w - m, y + h - m
    ids.append(canvas.create_rectangle(ix1, iy1, ix2, iy2, outline=col, width=1, tags=tags))
    # value strip on the left, value turned up the strip
    bw = h * 0.3
    ids.append(canvas.create_rectangle(ix1, iy1, ix1 + bw, iy2, fill=col, outline=col, tags=tags))
    ids.append(_text(canvas, ix1 + bw / 2, (iy1 + iy2) / 2, num_bn(value),
                     f.ui(-max(7, int(h * 0.2)), True), text_on(col), tags, angle=90))
    # guilloche rosette (a hypotrochoid), with a paper medallion for the value
    rcx, rcy = ix2 - h * 0.42, (iy1 + iy2) / 2
    rr = (iy2 - iy1) * 0.46
    R, rr_, d = 7.0, 3.0, 4.6
    pts = []
    for i in range(0, 241):
        t = 2 * math.pi * 3 * i / 240
        px_ = (R - rr_) * math.cos(t) + d * math.cos((R - rr_) / rr_ * t)
        py_ = (R - rr_) * math.sin(t) - d * math.sin((R - rr_) / rr_ * t)
        pts += [rcx + px_ / (R - rr_ + d) * rr, rcy + py_ / (R - rr_ + d) * rr]
    ids.append(canvas.create_line(pts, fill=col, width=1, tags=tags))
    mr = rr * 0.5
    ids.append(canvas.create_oval(rcx - mr, rcy - mr, rcx + mr, rcy + mr, fill=THEME["paper"],
                                  outline=col, width=1, tags=tags))
    vt = _text(canvas, rcx, rcy, num_bn(value), f.ui(-max(7, int(h * 0.24)), True),
               THEME["ink"], tags)
    _fit(canvas, vt, mr * 1.8, lambda s: f.ui(s, True), max(7, int(h * 0.24)))
    ids.append(vt)
    # body: bank name, a band of interlaced waves, value in words
    bx1, bx2 = ix1 + bw + h * 0.08, rcx - rr - h * 0.06
    bcx = (bx1 + bx2) / 2
    small = h < 50                    # flying note stacks: no unreadable small print
    if not small:
        name = _text(canvas, bcx, iy1 + (iy2 - iy1) * 0.24, "ধনী ব্যাংক",
                     f.display(-max(7, int(h * 0.19))), THEME["ink"], tags)
        _fit(canvas, name, bx2 - bx1, f.display, max(7, int(h * 0.19)))
        ids.append(name)
    wy = iy1 + (iy2 - iy1) * (0.5 if small else 0.53)
    amp = h * 0.05
    for ph in (0.0, math.pi):
        wpts = []
        n = 36
        for i in range(n + 1):
            t = i / n
            wpts += [bx1 + (bx2 - bx1) * t, wy + amp * math.sin(t * 2 * math.pi * 3 + ph)]
        ids.append(canvas.create_line(wpts, fill=col, width=1, smooth=True, tags=tags))
    if small:
        return ids
    words = _text(canvas, bcx, iy1 + (iy2 - iy1) * 0.8, _NOTE_WORDS.get(value, taka_bn(value)),
                  f.ui(-max(7, int(h * 0.13))), col if contrast(col, THEME["paper"]) >= 3
                  else THEME["ink"], tags)
    _fit(canvas, words, bx2 - bx1, f.ui, max(7, int(h * 0.13)))
    ids.append(words)
    return ids


# --------------------------------------------------------------------------- deed cards

_PROPERTY_ROWS = ("ভাড়া", "পূর্ণ রঙের সেট", "১টি বাড়ি", "২টি বাড়ি", "৩টি বাড়ি", "৪টি বাড়ি", "হোটেল")
_RAIL_ROWS = ("১টি স্টেশন", "২টি স্টেশন", "৩টি স্টেশন", "৪টি স্টেশন")


def _mortgage_value(tile, rules):
    return int(tile.get("price", 0) * (rules or {}).get("mortgage_ratio", 0.5))


def _unmortgage_cost(tile, rules):
    # mirrors engine.Game.unmortgage_cost so the card shows what will be charged
    r = rules or {}
    value = _mortgage_value(tile, rules)
    pct = round(r.get("unmortgage_interest", 0.1) * 100)
    return value + (value * pct + 99) // 100


def draw_deed_card(canvas, tile: dict, groups: dict, x, y, w, fonts, *, mortgaged=False,
                   houses=0, owner_name=None, tags=(), rules: dict | None = None) -> list[int]:
    """A title deed, w wide and round(w*1.45) tall, top-left (x, y).

    Property / rail / utility fronts; any other tile gets an info card. With
    mortgaged=True the card shows its back with the red বন্ধক stamp. `rules` is the
    game_data 'rules' object (rail rents, utility multipliers, mortgage ratio);
    standard values are used when it is omitted.
    """
    f = _fonts(fonts)
    c = canvas
    w = float(w)
    h = float(round(w * DEED_RATIO))
    ids = [rounded_rect(c, x + 2, y + 3, x + w + 2, y + h + 3, RADIUS_CARD, fill=THEME["ink"],
                        outline="", tags=tags),
           rounded_rect(c, x, y, x + w, y + h, RADIUS_CARD, fill=THEME["paper"],
                        outline=THEME["paper_edge"], width=1.5, tags=tags)]
    kind = tile.get("type", "")
    band_col = group_color(tile["group"], groups) if kind == "property" else THEME["ink"]
    if mortgaged and kind in ("property", "rail", "utility"):
        ids += _deed_back(c, tile, band_col, x, y, w, h, f, tags, rules)
        return ids
    m = max(6.0, round(w * 0.045))
    hb = round(w * 0.27)
    ink = THEME["ink"]
    # header band
    ids.append(c.create_rectangle(x + m, y + m, x + w - m, y + m + hb, fill=band_col,
                                  outline="", tags=tags))
    on = text_on(band_col)
    caption = {"property": "স্বত্বপত্র", "rail": "রেলস্টেশন", "utility": "সেবা"}.get(kind, "")
    if caption:
        ids.append(_text(c, x + w / 2, y + m + hb * 0.26, caption,
                         f.ui(-max(8, int(w * 0.056))), on, tags))
    npx = max(8, int(w * 0.1))
    name = _text(c, x + w / 2, y + m + hb * (0.62 if caption else 0.5), tile.get("bn", ""),
                 f.display(-npx), on, tags)
    _fit(c, name, w - 2 * m - 10, f.display, npx)
    ids.append(name)
    y0 = y + m + hb
    body_px = max(9, int(w * 0.066))
    rows: list = []
    big_motif = kind != "property"
    if kind == "property":
        rent = list(tile.get("rent", [0] * 6)) + [0] * 6
        vals = [rent[0], rent[0] * 2] + rent[1:6]
        rows = [(lab, taka_bn(v)) for lab, v in zip(_PROPERTY_ROWS, vals)]
        foot = [("মূল্য", taka_bn(tile.get("price", 0))),
                ("বাড়ি / হোটেল খরচ", taka_bn((groups.get(tile["group"]) or {}).get("house_cost", 0))),
                ("বন্ধক মূল্য", taka_bn(_mortgage_value(tile, rules)))]
    elif kind == "rail":
        rr = (rules or {}).get("rail_rent", [25, 50, 100, 200])
        rows = [(lab, taka_bn(v)) for lab, v in zip(_RAIL_ROWS, rr)]
        foot = [("মূল্য", taka_bn(tile.get("price", 0))),
                ("বন্ধক মূল্য", taka_bn(_mortgage_value(tile, rules)))]
    elif kind == "utility":
        mult = (rules or {}).get("utility_multiplier", [4, 10])
        rows = [("একটি সেবা থাকলে", "ছক্কা × " + num_bn(mult[0])),
                ("দুটি সেবাই থাকলে", "ছক্কা × " + num_bn(mult[1]))]
        foot = [("মূল্য", taka_bn(tile.get("price", 0))),
                ("বন্ধক মূল্য", taka_bn(_mortgage_value(tile, rules)))]
    else:
        foot = []
        if tile.get("amount"):
            foot = [("দিতে হবে", taka_bn(tile["amount"]))]
    # landmark line with a small motif (properties), or a big motif (others)
    gap = max(4.0, w * 0.035)
    if not big_motif:
        ms = w * 0.12
        lpx = max(8, int(w * 0.056))
        lm_x = x + m + ms + 6
        lt = _text(c, lm_x, 0, tile.get("landmark_bn", ""), f.ui(-lpx), ink, tags, anchor="w",
                   width=x + w - m - lm_x, justify="left")
        bb = c.bbox(lt) or (0, 0, 0, lpx)
        th = max(ms, bb[3] - bb[1])
        cy_ = y0 + gap + th / 2
        c.coords(lt, lm_x, cy_)
        ids.append(lt)
        ids += draw_motif(c, tile.get("motif", ""), x + m + ms / 2, cy_, ms, ink, tags)
        ty = y0 + gap * 2 + th
    elif kind in ("rail", "utility"):
        ms = w * 0.3
        ids += draw_motif(c, tile.get("motif", ""), x + w / 2, y0 + gap + ms / 2, ms, ink, tags)
        ty = y0 + gap * 2 + ms
    else:
        # corner / tax / card squares: a large motif and the flavour line, centred
        ms = w * 0.34
        mcy = y0 + (y + h - m - y0) * 0.3
        ids += draw_motif(c, tile.get("motif", ""), x + w / 2, mcy, ms, ink, tags)
        lpx = max(8, int(w * 0.068))
        ids.append(_text(c, x + w / 2, mcy + ms / 2 + gap * 1.5, tile.get("landmark_bn", ""),
                         f.display(-lpx), ink, tags, anchor="n", width=w - 2 * m - 8))
        ty = y + h - m - w * 0.1 * len(foot)
    # ruled table
    nrows = len(rows) + len(foot) + (1 if owner_name else 0)
    avail = y + h - m - ty - (gap if foot and rows else 0)
    rh = min(w * 0.11, avail / max(1, nrows)) if nrows else 0
    body_px = max(7, min(body_px, int(rh * 0.78)))
    lx, rx = x + m + 4, x + w - m - 4
    hl = -1
    if kind == "property" and houses:
        hl = min(6, int(houses) + 1)
    cy_ = ty
    for i, (lab, val) in enumerate(rows):
        if i == hl:
            ids.append(c.create_rectangle(x + m, cy_, x + w - m, cy_ + rh, fill=THEME["paper_edge"],
                                          outline="", tags=tags))
        ids += _ruled_row(c, lx, rx, cy_ + rh / 2, lab, val, f, body_px, tags)
        cy_ += rh
        if i < len(rows) - 1:
            ids.append(c.create_line(x + m, cy_, x + w - m, cy_, fill=THEME["paper_edge"],
                                     width=1, tags=tags))
    if foot:
        if not rows:
            ids.append(c.create_line(x + m, cy_, x + w - m, cy_, fill=ink, width=1, tags=tags))
        if rows:
            cy_ += gap / 2
            ids.append(c.create_line(x + m, cy_, x + w - m, cy_, fill=ink, width=1, tags=tags))
            ids.append(c.create_line(x + m, cy_ + 2, x + w - m, cy_ + 2, fill=ink, width=1,
                                     tags=tags))
            cy_ += gap / 2
        for lab, val in foot:
            ids += _ruled_row(c, lx, rx, cy_ + rh / 2, lab, val, f, body_px, tags)
            cy_ += rh
    if owner_name:
        ids.append(c.create_line(x + m, cy_, x + w - m, cy_, fill=THEME["paper_edge"], width=1,
                                 tags=tags))
        ids.append(_text(c, x + w / 2, cy_ + rh / 2, "মালিক: " + str(owner_name),
                         f.ui(-body_px, True), ink, tags))
    return ids


def _ruled_row(c, lx, rx, cy, lab, val, f, px, tags):
    """Label left, value right; the label shrinks if the two would touch."""
    lt = _text(c, lx, cy, lab, f.ui(-px), THEME["ink"], tags, anchor="w")
    vt = _text(c, rx, cy, val, f.ui(-px, True), THEME["ink"], tags, anchor="e")
    lb, vb = c.bbox(lt), c.bbox(vt)
    if lb and vb and lb[2] > vb[0] - 6:
        _fit(c, lt, (vb[0] - 6) - lx, f.ui, px, min_px=6)
    return [lt, vt]


def _deed_back(c, tile, band_col, x, y, w, h, f, tags, rules):
    ids = []
    m = max(6.0, round(w * 0.045))
    ink = THEME["ink"]
    ids.append(c.create_rectangle(x + m, y + m, x + w - m, y + m + max(4.0, w * 0.03),
                                  fill=band_col, outline="", tags=tags))
    npx = max(8, int(w * 0.095))
    name = _text(c, x + w / 2, y + m + w * 0.15, tile.get("bn", ""), f.display(-npx), ink, tags)
    _fit(c, name, w - 2 * m - 8, f.display, npx)
    ids.append(name)
    ids += draw_stamp(c, "বন্ধক", x + w / 2, y + h * 0.47, w * 0.3, 16, THEME["danger"], f, tags)
    body_px = max(9, int(w * 0.066))
    rh = w * 0.1
    cy_ = y + h - m - 2 * rh
    rows = (("বন্ধক মূল্য", taka_bn(_mortgage_value(tile, rules))),
            ("মুক্ত করতে (+১০%)", taka_bn(_unmortgage_cost(tile, rules))))
    ids.append(c.create_line(x + m, cy_, x + w - m, cy_, fill=ink, width=1, tags=tags))
    for i, (lab, val) in enumerate(rows):
        ids += _ruled_row(c, x + m + 4, x + w - m - 4, cy_ + rh / 2, lab, val, f, body_px, tags)
        cy_ += rh
        if i == 0:
            ids.append(c.create_line(x + m, cy_, x + w - m, cy_, fill=THEME["paper_edge"], width=1,
                                     tags=tags))
    return ids


# --------------------------------------------------------------------------- chance / community

def _deck(deck):
    return DECK_STYLE.get(deck, DECK_STYLE["chance"])


def draw_card_back(canvas, deck: str, x, y, w, h, fonts, tags=()) -> list[int]:
    """The back of a সুযোগ / ভাগ্য card: nakshi frame, medallion with the deck motif,
    the deck name in Tiro Bangla."""
    f = _fonts(fonts)
    name, motif, col = _deck(deck)
    ids = [rounded_rect(canvas, x + 2, y + 3, x + w + 2, y + h + 3, RADIUS_CARD,
                        fill=THEME["ink"], outline="", tags=tags),
           rounded_rect(canvas, x, y, x + w, y + h, RADIUS_CARD, fill=THEME["paper"],
                        outline=THEME["paper_edge"], width=1.5, tags=tags)]
    m = max(6.0, min(w, h) * 0.05)
    ids += nakshi_border(canvas, x + m, y + m, x + w - m, y + h - m, col, tags)
    cx, cy = x + w / 2, y + h * 0.44
    mr = min(w, h) * 0.24
    ids.append(canvas.create_oval(cx - mr, cy - mr, cx + mr, cy + mr, outline=col, width=1.5,
                                  tags=tags))
    ids.append(canvas.create_oval(cx - mr - 4, cy - mr - 4, cx + mr + 4, cy + mr + 4,
                                  outline=col, width=1, tags=tags))
    ids += draw_motif(canvas, "chest" if motif == "chest" else "question", cx, cy,
                      mr * (1.45 if motif == "chest" else 1.55), col, tags)
    npx = max(8, int(w * 0.1))
    t = _text(canvas, cx, y + h * 0.75, name, f.display(-npx), col, tags)
    _fit(canvas, t, w - 2 * m - 34, f.display, npx)
    ids.append(t)
    return ids


def draw_card_face(canvas, deck: str, card: dict, x, y, w, h, fonts, tags=()) -> list[int]:
    """The face of a drawn card: deck header, Bangla text centred and wrapped in
    Tiro Bangla, and the amount (if any) in a gold pill."""
    f = _fonts(fonts)
    name, motif, col = _deck(deck)
    ink = THEME["ink"]
    ids = [rounded_rect(canvas, x + 2, y + 3, x + w + 2, y + h + 3, RADIUS_CARD,
                        fill=THEME["ink"], outline="", tags=tags),
           rounded_rect(canvas, x, y, x + w, y + h, RADIUS_CARD, fill=THEME["paper"],
                        outline=THEME["paper_edge"], width=1.5, tags=tags)]
    m = max(8.0, min(w, h) * 0.06)
    # header: deck motif + name, then a coloured double rule
    hpx = max(7, int(w * 0.065))
    ms = hpx * 1.6
    hy = y + m + ms / 2
    ht = _text(canvas, 0, hy, name, f.display(-hpx), col, tags, anchor="w")
    bb = canvas.bbox(ht) or (0, 0, 40, 0)
    tw = bb[2] - bb[0]
    gx = x + (w - (ms + 6 + tw)) / 2
    canvas.coords(ht, gx + ms + 6, hy)
    ids += draw_motif(canvas, motif, gx + ms / 2, hy, ms, col, tags)
    ids.append(ht)
    ry = y + m + ms + 6
    ids.append(canvas.create_line(x + m, ry, x + w - m, ry, fill=col, width=1.5, tags=tags))
    ids.append(canvas.create_line(x + m, ry + 3, x + w - m, ry + 3, fill=col, width=1, tags=tags))
    # amount pill
    amount = card.get("amount")
    if amount is None and card.get("per_house"):
        amount = card.get("per_house")
    pill_h = 0.0
    if amount is not None:
        ppx = max(8, int(w * 0.08))
        label = taka_bn(amount)
        if card.get("action") == "repairs":
            label = taka_bn(card.get("per_house", 0)) + " / " + taka_bn(card.get("per_hotel", 0))
        pt = _text(canvas, x + w / 2, 0, label, f.ui(-ppx, True), ink, tags)
        bb = canvas.bbox(pt) or (0, 0, 40, ppx)
        pw, ph = (bb[2] - bb[0]) + 2 * ppx, (bb[3] - bb[1]) + ppx * 0.5
        pill_h = ph
        py = y + h - m - ph / 2
        canvas.coords(pt, x + w / 2, py)
        ids.append(rounded_rect(canvas, x + w / 2 - pw / 2, py - ph / 2, x + w / 2 + pw / 2,
                                py + ph / 2, ph / 2, fill=THEME["gold"], outline="", tags=tags))
        canvas.tag_raise(pt)
        ids.append(pt)
    # body text, shrunk until it fits between header and pill
    top = ry + 3 + m * 0.6
    bottom = y + h - m - (pill_h + m * 0.6 if pill_h else 0)
    tpx = max(8, int(w * 0.085))
    tt = _text(canvas, x + w / 2, (top + bottom) / 2, card.get("bn", ""), f.display(-tpx), ink,
               tags, width=w - 2 * m - 4)
    _fit(canvas, tt, w - 2 * m, f.display, tpx, maxh=bottom - top)
    ids.append(tt)
    return ids


__all__ = [
    "THEME", "SPACE", "RADIUS_CARD", "RADIUS_DIALOG", "STROKE_HAIR", "STROKE_ICON",
    "TOKEN_COLORS", "NOTE_COLORS", "DECK_STYLE", "MOTIF_KEYS", "DEED_RATIO", "NOTE_RATIO",
    "HOTEL_RATIO", "Fonts", "load_fonts", "group_color", "token_color", "text_on", "contrast",
    "taka_bn", "num_bn", "rounded_rect", "draw_motif", "draw_token", "draw_house",
    "draw_hotel", "draw_dice", "draw_banknote", "draw_deed_card", "draw_card_back",
    "draw_card_face", "draw_stamp", "nakshi_border",
]
