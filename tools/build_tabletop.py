"""Render original isometric board plates and transparent animation sheets. Requires Pillow, freetype-py and uharfbuzz."""

import json
import math
import random
import sys
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image, ImageColor, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from board_view import ASPECT, CLOSE, DECK_HEIGHT, DECK_WIDTH, WIDTHS, View, diagonal_axes, print_frames
from common import taka
from gui_art import TOKEN_COLORS
from motion import LEAN_STEPS, PIECE_SIZE, ROLL_COLUMNS, ROLL_FRAMES, ROLL_SIZE, SMALL_ROLL_SIZE

OUT = ROOT / "assets" / "tabletop"
INK, BRASS, LIGHT = "#312334", "#d78c32", "#ffebae"


def blend(a, b, t):
    return tuple(round(i + (j - i) * t) for i, j in zip(ImageColor.getrgb(a), ImageColor.getrgb(b)))


class Pen:
    def __init__(self, image, k, x=0, y=0):
        self.d = ImageDraw.Draw(image)
        self.k, self.x, self.y = k, x, y

    def xy(self, x, y):
        return (round((x + self.x) * self.k), round((y + self.y) * self.k))

    def poly(self, pts, fill):
        self.d.polygon([self.xy(*pt) for pt in pts], fill)

    def line(self, pts, fill, w=1):
        self.d.line([self.xy(*pt) for pt in pts], fill, max(1, round(w * self.k)), joint="curve")

    def oval(self, x, y, w, h, c):
        self.d.ellipse([self.xy(x - w, y - h), self.xy(x + w, y + h)], c)

    def box(self, x, y, w, h, c):
        self.d.rectangle([self.xy(x, y), self.xy(x + w, y + h)], c)


def waterfront(p):
    """A miniature riverside skyline under a setting sun, drawn inside the felt."""
    rng = random.Random(97)
    for radius, color in [(56, "#175958"), (49, "#21605b"), (42, "#416958")]:
        p.oval(0, -118, radius, radius, color)
    for y in range(-156, -82):
        r = math.sqrt(max(0, 37**2 - (y + 119) ** 2))
        p.box(-r, y, 2 * r, 1, blend("#ffe596", "#f26c37", (y + 156) / 74))
    for x, y, w in [(-70, -127, 48), (-50, -122, 44), (20, -136, 37), (34, -132, 52), (-158, -100, 42)]:
        p.line([(x, y), (x + w, y)], "#facf88", 1.2)
    for x in [-70, -56, 62, 74, 84]:
        y = rng.randrange(-150, -128)
        p.line([(x - 4, y - 2), (x, y), (x + 4, y - 3)], "#ffecbe", 1.4)
    for x in range(-215, 211, 6):
        h = rng.randint(4, 31)
        p.box(x, -69 - h, 8, h, "#254850")
        if rng.random() < 0.7:
            p.box(x + 2, -67 - h, 2, 2, "#ffc772")
    for x, y in [(-180, -74), (-146, -74), (-117, -70), (154, -70), (175, -70), (194, -70)]:
        p.line([(x, y), (x + 1, y - 19), (x + 6, y - 38)], "#102f38", 4)
        for i in range(8):
            a = math.pi * i / 4
            dx, dy = 18 * math.cos(a), 11 * math.sin(a)
            p.poly(
                [
                    (x + 6, y - 38),
                    (x + 6 + dx * 0.6, y - 41 + dy * 0.6),
                    (x + 6 + dx, y - 34 + dy),
                    (x + 6 + dx * 0.5, y - 38 + dy * 0.5),
                ],
                "#102f38",
            )
    for x in [-93, -60, -26]:
        h = 28 if x == -60 else 18
        p.box(x - 16, -73 - h, 32, h, "#e09259")
        p.box(x + 7, -73 - h, 9, h, "#8b5041")
        p.oval(x, -73 - h, 13, 13, "#113740")
        p.poly([(x - 12, -74 - h), (x, -97 - h), (x + 12, -74 - h)], "#113740")
        p.line([(x, -98 - h), (x, -104 - h)], LIGHT, 1.5)
        p.box(x - 17, -74 - h, 34, 3, LIGHT)
        for j in [-10, -3, 4]:
            p.oval(x + j, -67 - h, 2, 3, "#472e38")
            p.box(x + j - 2, -67 - h, 4, h - 8, "#472e38")
    for x in (38, 114):
        for dx in [-4, 4]:
            p.line([(x + dx, -116), (x + dx, -67)], "#142f3a", 4)
            p.line([(x + dx - 2, -116), (x + dx - 2, -67)], "#efab64")
        for j in range(-36, 37, 6):
            p.line([(x, -113), (x + j, -83)], "#edba75", 0.85)
    p.box(-6, -83, 164, 4, "#142f3a")
    p.line([(-6, -83), (158, -83)], LIGHT, 1)
    p.line([(-219, -69), (219, -69)], "#102f38", 6)
    for _ in range(145):
        x, y = rng.uniform(-206, 200), rng.uniform(-65, -40)
        p.line(
            [(x, y), (x + rng.uniform(1, 17), y)],
            rng.choice(
                ["#f5b96f", "#ffdf96", "#aa7855"] if abs(x) < 32 else ["#216967", "#438077", "#155451"]
            ),
            0.9,
        )
    p.poly([(47, -60), (87, -60), (77, -54), (56, -54)], "#122535")
    p.poly([(67, -85), (51, -62), (67, -62)], "#ffdf92")
    p.poly([(70, -79), (70, -62), (81, -62)], "#d56643")


def lettering(data):
    """Project all the printed artwork from the same square layout."""
    import freetype
    import uharfbuzz as hb
    from PIL import ImageChops

    path = ROOT / "assets/fonts/HindSiliguri-Bold.ttf"
    face = freetype.Face(str(path))
    face.set_pixel_sizes(0, 96)
    font = hb.Font(hb.Face(path.read_bytes()))
    font.scale = (96 * 64, 96 * 64)

    def line(text):
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(font, buf)
        mask = Image.new("L", (2048, 192))
        x = 32
        for glyph, pos in zip(buf.glyph_infos, buf.glyph_positions):
            face.load_glyph(glyph.codepoint, freetype.FT_LOAD_RENDER)
            slot = face.glyph
            bitmap = slot.bitmap
            if bitmap.width:
                ink = Image.frombytes("L", (bitmap.width, bitmap.rows), bytes(bitmap.buffer))
                left = round(x + pos.x_offset / 64) + slot.bitmap_left
                top = 128 - round(pos.y_offset / 64) - slot.bitmap_top
                box = (left, top, left + ink.width, top + ink.height)
                mask.paste(ImageChops.lighter(mask.crop(box), ink), box)
            x += pos.x_advance / 64
        return mask.crop(mask.getbbox())

    # All source artwork is drawn in the square board's axes at 4x resolution.
    from tools.build_sprites import Surface
    from gui_art import DECK_STYLE, draw_motif

    def text_image(words, max_width, height, color):
        lines = [line(word) for word in words]
        scale = min(
            height * 4 / max(im.height for im in lines), max_width * 4 / max(im.width for im in lines)
        )
        row = round(1.34 * height * 4)
        mask = Image.new("L", (round(max(im.width for im in lines) * scale), row * len(lines)))
        for j, im in enumerate(lines):
            size = round(im.width * scale), round(im.height * scale)
            mask.paste(
                im.resize(size, Image.Resampling.LANCZOS),
                ((mask.width - size[0]) // 2, j * row + (row - size[1]) // 2),
            )
        image = Image.new("RGBA", mask.size, color)
        image.putalpha(mask)
        return image

    river = Image.new("RGBA", (460 * 4, 340 * 4))
    waterfront(Pen(river, 4, 230, 184))
    title = text_image(["ধনী হবার মজার খেলা"], 388, 48, "#ffe29c")
    x, y = (river.width - title.width) // 2, 170 * 4 - title.height // 2
    shadow = Image.new("RGBA", title.size, "#062329")
    shadow.putalpha(title.getchannel("A"))
    river.alpha_composite(shadow, (x, y + 10))
    river.alpha_composite(title, (x, y))
    art = {"river": river}
    for deck, (name, motif, _) in DECK_STYLE.items():
        art[deck + "_label"] = text_image([name], 170, 20, "#ffe3a5")
        image = Image.new("RGBA", (800, 560))
        p = Pen(image, 4, 100, 70)
        draw = ImageDraw.Draw(image)
        w, h = DECK_WIDTH * 1000, DECK_HEIGHT * 1000
        for z, pad, fill, edge in [
            (0.05, 0.085, "#061e28", "#b79158"),
            (0.08, 0, "#c39564", "#805739"),
            (0.045, 0, "#ffdf9a", "#fff3cb"),
            (0, 0, "#21488c" if deck == "community" else "#a12e56", "#fff4ce"),
            (0, -0.07, None, "#ffe3a5"),
        ]:
            a, b = w / 2 + pad * h, h / 2 + pad * h
            draw.rounded_rectangle([p.xy(-a, -b + z * h), p.xy(a, b + z * h)], 36, fill, edge, 6)
        for sign in (-1, 1):
            for offset, radius in [(0.30, 0.055), (0.37, 0.027)]:
                x, r = sign * w * offset, h * radius
                p.poly([(x - r, 0), (x, -r), (x + r, 0), (x, r)], "#ffe3a5")
        draw_motif(Surface(image), motif, 400, 280, h * 0.77 * 4, "#ffe3a5", width=h * 0.035 * 4)
        art[deck] = image
    for tile in data["tiles"]:
        i = tile["id"]
        corner, wide = i % 10 == 0, i // 10 in (1, 3)
        words = [tile["bn"]] if corner or wide else tile["bn"].split()
        art[f"name{i}"] = text_image(
            words, 119 if corner else 96 if wide else 75, 18 if corner else 15, "#102936"
        )
        value = tile.get("price") or tile.get("amount")
        if value:
            art[f"price{i}"] = text_image([taka(value)], 54, 12, "#344960")
        if tile.get("motif") and tile["type"] != "property":
            size = 54 if corner else 24 if wide else 29
            icon = Image.new("RGBA", (size * 5, size * 5))
            draw_motif(Surface(icon), tile["motif"], size * 2.5, size * 2.5, size * 4, "#163441")
            art[f"icon{i}"] = icon

    def project(image, flat, angle, diagonal):
        # The two axis vectors are exactly those used to interpolate tile corners.
        if diagonal:
            a, b, c, d = diagonal_axes(flat, angle)
        else:
            a, c = View(angle, 0, 0).project(1.5, 0.5)
            b, d = View(angle, 0, 0).project(0.5, 1.5)
            a, d = a + flat, d + flat
        a, b, c, d = a / 4000, b / 4000, c / 4000, d / 4000
        width = math.ceil(abs(a) * image.width + abs(b) * image.height) + 2
        height = math.ceil(abs(c) * image.width + abs(d) * image.height) + 2
        det = a * d - b * c
        a, b, c, d = d / det, -b / det, -c / det, a / det
        matrix = (
            a,
            b,
            (image.width - a * width - b * height) / 2,
            c,
            d,
            (image.height - c * width - d * height) / 2,
        )
        return image.transform(
            (width * 2, height * 2),
            Image.Transform.AFFINE,
            (a / 2, b / 2, matrix[2], c / 2, d / 2, matrix[5]),
            Image.Resampling.BILINEAR,
        ).resize((width, height), Image.Resampling.LANCZOS)

    with ZipFile(OUT / "labels.zip", "w") as labels, ZipFile(OUT / "waterfront.zip", "w") as sky:
        for flat, angle in print_frames():
            for key, image in art.items():
                sprite = project(image, flat, angle, key.startswith(("river", "community", "chance")))
                buf = BytesIO()
                if flat and angle:
                    sprite = sprite.quantize(colors=64, method=Image.Quantize.FASTOCTREE)
                sprite.save(buf, format="PNG")
                archive = sky if key == "river" else labels
                archive.writestr(
                    ZipInfo(f"{flat}-{angle}/{key}.png"), buf.getvalue(), compress_type=ZIP_DEFLATED
                )
                if key == "river" and not angle:
                    # Keep the print in place behind a centered turn prompt.
                    sprite.putalpha(sprite.getchannel("A").point(lambda alpha: alpha * 0.15))
                    buf = BytesIO()
                    sprite.save(buf, format="PNG")
                    sky.writestr(ZipInfo(f"{flat}-0/watermark.png"), buf.getvalue(), compress_type=ZIP_DEFLATED)


def board(data):
    # Work in a 1000-unit coordinate space with room for the bevel and shadow.
    k = 4
    im = Image.new("RGBA", (1040 * k, 740 * k))
    p = Pen(im, k, 520, 370)

    def diamond(r, y=0):
        return [(-r, y), (0, y - ASPECT * r), (r, y), (0, y + ASPECT * r)]

    p.poly(diamond(506, 17), (0, 0, 0, 172))
    im = im.filter(ImageFilter.GaussianBlur(6 * k))
    p = Pen(im, k, 520, 370)
    for y, col in [
        (18, "#1d121f"),
        (16, "#723b25"),
        (14, "#bc7931"),
        (12, "#5a2d25"),
        (6, "#934723"),
        (4, "#ffe392"),
        (2, "#c37431"),
        (0, "#533220"),
    ]:
        p.poly(diamond(506, y), col)
    for i in range(1, 40):
        x = 506 * i / 40
        for sign in (-1, 1):
            p.line([(sign * x, (506 - x) * ASPECT + 5), (sign * x, (506 - x) * ASPECT + 12)], "#58231e", 1.5)
    p.poly(diamond(504), LIGHT)
    p.poly(diamond(502), "#4e372d")
    p.poly(diamond(501), "#17383c")
    for r in range(369, 0, -1):
        p.poly(diamond(r), blend("#165356", "#062b38", (r / 369) ** 2))
    for radius, color, thick in [
        (367, BRASS, 2),
        (362, "#f6c574", 1),
        (356, "#925938", 0.8),
        (350, "#246058", 1),
    ]:
        pts = diamond(radius)
        p.line(pts + pts[:1], color, thick)
    view = View(1000, 0, 0)
    for t in data["tiles"]:
        i = t["id"]
        pts = view.polygon(i, 0.009)
        p.poly(pts, "#905e39")
        p.poly([(x, y - 3) for x, y in pts], "#fff2c8")
        surface = [(x, y - 4) for x, y in view.polygon(i, 0.024)]
        color = {
            "chance": "#f6cb88",
            "community": "#9edacb",
            "rail": "#c2d7dc",
            "go": "#faaf74",
            "jail": "#e6aa82",
            "gotojail": "#e6aa82",
            "parking": "#a4dfad",
            "tax": "#f5c791",
            "utility": "#bcddde",
        }.get(t["type"], "#fff3d2")
        p.poly(surface, color)
        p.line(surface + surface[:1], "#fffbdf", 1.6)
        if "group" in t:
            color = data["groups"][t["group"]]["color"]
            band = [(x, y - 4) for x, y in view.polygon(i, 0.022, 0.238)]
            p.poly(band, color)
            p.line(band[:2], blend(color, "white", 0.44), 2)
            p.line(band[2:], blend(color, INK, 0.45), 2)
            x, y = view.point(i, 0.12, 0.12)
            p.oval(x, y - 4, 1.6, 1.6, LIGHT)
    for w in (*WIDTHS, CLOSE):
        im.resize((round(1.04 * w), round(0.74 * w)), Image.Resampling.LANCZOS).save(OUT / f"board-{w}.png")


def figurine(p, n):
    c = TOKEN_COLORS[n]
    dark = blend(c, INK, 0.55)
    for y, r, h, col in [
        (79, 40, 14, INK),
        (77, 39, 13, BRASS),
        (75, 38, 12, LIGHT),
        (73, 36, 12, dark),
        (69, 36, 12, c),
        (68, 32, 10, "#fff3c1"),
        (68, 29, 9, dark),
    ]:
        p.oval(50, y, r, h, col)
    if n == 0:  # river boat
        p.line([(47, 64), (47, 9)], INK, 4)
        p.poly([(48, 10), (48, 53), (79, 49), (72, 24)], "#e0412f")
        p.poly([(51, 14), (51, 47), (73, 44), (68, 24)], "#ff8953")
        p.poly([(41, 21), (41, 51), (16, 49)], "#fff0b5")
        p.poly([(6, 50), (47, 56), (94, 44), (78, 65), (46, 71), (21, 65)], "#692734")
        p.line([(8, 51), (47, 56), (92, 45)], "#ffb739", 5)
        p.line([(25, 61), (48, 65), (76, 59)], c, 4)
    elif n == 1:  # rickshaw
        for x, y in [(30, 57), (76, 57), (45, 62)]:
            p.oval(x, y, 12, 13, INK)
            p.oval(x, y, 8, 9, LIGHT)
            p.oval(x, y, 4, 5, dark)
        p.line([(28, 56), (28, 21), (49, 32), (47, 55), (68, 41), (76, 57)], INK, 5)
        p.line([(27, 54), (58, 61), (68, 41), (62, 36)], "#d86830", 5)
        p.box(22, 34, 29, 12, "#e83648")
        p.oval(35, 25, 24, 17, dark)
        p.oval(34, 23, 22, 16, c)
        p.oval(42, 28, 15, 11, INK)
        p.line([(14, 29), (26, 35), (29, 22), (38, 16), (50, 16), (57, 24)], LIGHT, 3)
    elif n == 2:  # tiger
        for x in (26, 74):
            p.oval(x, 23, 12, 13, INK)
            p.oval(x, 23, 9, 10, "#ffbf53")
        p.oval(50, 42, 32, 30, INK)
        p.oval(50, 41, 30, 28, "#fa993a")
        for s in (-1, 1):
            p.oval(50 + 12 * s, 41, 5, 6, INK)
            p.oval(49 + 12 * s, 39, 2, 2, "white")
            p.oval(50 + 8 * s, 56, 12, 10, LIGHT)
            for y in (32, 46):
                p.poly([(50 + 29 * s, y - 6), (50 + 17 * s, y), (50 + 29 * s, y + 3)], INK)
        for x in (39, 50, 61):
            p.poly([(x - 4, 14), (x + 4, 14), (x, 30)], INK)
        p.poly([(43, 50), (57, 50), (50, 57)], INK)
    elif n == 3:  # hilsa
        p.poly([(60, 41), (89, 17), (86, 37), (94, 53)], "#357896")
        p.poly([(26, 31), (42, 10), (54, 28), (66, 71), (40, 61)], "#e98226")
        for x, y, w, h, col in [
            (41, 43, 34, 23, INK),
            (41, 42, 32, 21, "#377e9c"),
            (38, 46, 29, 16, "#b1dddf"),
            (35, 51, 22, 9, "#fff7da"),
            (24, 39, 6, 6, INK),
            (22, 37, 2, 2, "white"),
        ]:
            p.oval(x, y, w, h, col)
        p.poly([(39, 41), (61, 36), (47, 49)], "#4486a0")
    elif n == 4:  # shapla
        p.oval(51, 61, 36, 10, "#278960")
        for angle in (-68, 68, -40, 40, 0):
            a = math.radians(angle)
            for r, col in [(47, "#782d68"), (43, "#fa88b2"), (35, "#ffd1cc")]:
                p.poly(
                    [
                        (
                            49 + math.sin(a) * r * u + math.cos(a) * v,
                            57 - math.cos(a) * r * u + math.sin(a) * v,
                        )
                        for u, v in [(0, 0), (0.45, -12), (1, 0), (0.45, 12)]
                    ],
                    col,
                )
        p.oval(50, 56, 18, 8, "#ffbd47")
    else:  # jackfruit
        p.line([(47, 29), (45, 11), (39, 7)], "#5e3b24", 6)
        p.poly([(47, 20), (61, 6), (83, 9), (69, 21)], "#27965a")
        for x, y, w, h, col in [
            (49, 46, 24, 28, INK),
            (50, 45, 22, 26, "#729331"),
            (45, 43, 17, 23, "#c3c834"),
        ]:
            p.oval(x, y, w, h, col)
        for y in range(29, 65, 9):
            for x in range(34, 66, 9):
                p.poly([(x, y), (x + 3, y - 4), (x + 6, y), (x + 3, y + 3)], LIGHT if x < 50 else "#829f26")


def building(p, hotel):
    p.poly([(14, 44), (48, 26), (88, 42), (88, 78), (54, 94), (14, 73)], "#542d27")
    p.poly([(18, 47), (55, 62), (55, 89), (18, 71)], "#ffefb4")
    p.poly([(55, 61), (84, 44), (84, 76), (55, 89)], "#eea258")
    for x in [23, 36, 62, 74]:
        p.box(x, 60 if x in (23, 74) else 66, 7, 11, "#16404d")
    p.poly([(6, 45), (31, 13), (72, 27), (56, 67)], "#ed5641" if hotel else "#159c65")
    p.poly([(56, 67), (72, 27), (95, 46)], "#9c243c" if hotel else "#115851")
    p.line([(6, 45), (31, 13), (72, 27), (95, 46)], LIGHT, 4)
    if hotel:
        p.box(21, 14, 28, 30, "#9c243c")
        p.line([(27, 19), (27, 39)], "white", 5)
        p.line([(42, 19), (42, 39)], "white", 5)
        p.line([(27, 29), (42, 29)], "white", 5)


def rolling_die(result, frame, size=ROLL_SIZE):
    """Tumble in board space, with the rolled number on the upward (+Z) face."""
    cell = Image.new("RGBA", (500, 500))
    p = Pen(cell, 5)
    t = frame / (ROLL_FRAMES - 1)
    remaining = (1 - t) ** 1.35
    angle = math.tau * remaining
    # Positive X, Y and Z faces of the same cube in six orientations.
    sides = ((2, 3, 1), (3, 1, 2), (1, 2, 3), (6, 2, 4), (4, 1, 5), (5, 3, 6))[result - 1]
    rx = angle * 1.14
    ry = angle * (1.42 if result % 2 else -1.42)
    rz = 0.43 * math.sin(angle * 1.55) * remaining + 0.08 * math.sin(6 * math.pi * t) * (1 - t)
    c, s = math.cos(rx), math.sin(rx)
    a, b = math.cos(ry), math.sin(ry)
    d, e = math.cos(rz), math.sin(rz)

    # View.project foreshortens the board's depth by ASPECT. Use the
    # complementary tilt for height so vertical edges stand straight up.
    diagonal = math.sqrt(0.5)
    vertical = math.sqrt(1 - ASPECT**2)

    def project(x, y, z):
        y, z = c * y - s * z, s * y + c * z
        x, z = a * x + b * z, a * z - b * x
        x, y = d * x - e * y, e * x + d * y
        depth = (x + y) * diagonal
        return (x - y) * diagonal, ASPECT * depth - vertical * z, vertical * depth + ASPECT * z

    def face(axis, sign):
        def point(u, v):
            coords = [sign, u, v]
            return project(*(coords[-axis:] + coords[:-axis]))

        nx, ny, nz = point(0, 0)
        if nz <= 0:
            return

        def xy(u, v):
            x, y, _ = point(u, v)
            return 50 + 27 * x, 50 + 27 * y

        light = max(0.0, min(1.0, 0.36 + 0.66 * nz - 0.26 * nx - 0.46 * ny))
        color = blend("#a56337", "#fff5db", light)
        corners = [xy(-1, -1), xy(-1, 1), xy(1, 1), xy(1, -1)]
        p.poly(corners, color)
        p.line(corners + corners[:1], blend("#d48e4a", "#ffedbc", light), 1.3)
        # Inset rim and recessed pips.
        rim = [
            xy(-0.79, -0.95),
            xy(0.79, -0.95),
            xy(0.95, -0.79),
            xy(0.95, 0.79),
            xy(0.79, 0.95),
            xy(-0.79, 0.95),
            xy(-0.95, 0.79),
            xy(-0.95, -0.79),
        ]
        p.line(rim + rim[:1], blend("#cf8b4e", "#fffef2", light), 0.65)
        n = sides[axis] if sign > 0 else 7 - sides[axis]
        dots = [(0, 0)] if n % 2 else []
        if n >= 2:
            dots.extend([(-0.55, -0.55), (0.55, 0.55)])
        if n >= 4:
            dots.extend([(-0.55, 0.55), (0.55, -0.55)])
        if n == 6:
            dots.extend([(-0.55, 0), (0.55, 0)])
        # Keep the top result legible even in the small overview sprites.
        upward = max(0.0, ASPECT * nz - vertical * ny)
        ink = blend("#86502e", "#b02824" if n == 1 else "#162538", upward)
        radius = 0.145 + 0.049 * upward
        for x, y in dots:
            for r, fill in ((radius + 0.02, LIGHT), (radius, ink)):
                p.poly(
                    [
                        xy(x + r * math.cos(j * math.pi / 12), y + r * math.sin(j * math.pi / 12))
                        for j in range(24)
                    ],
                    fill,
                )

    for axis in range(3):
        for sign in (-1, 1):
            face(axis, sign)
    return cell.resize((size, size), Image.Resampling.LANCZOS)


def motion_sheets():
    """Short PNG strips keep Tk's image decoding fast even on Tk 9."""

    def write_strip(name, strip):
        buf = BytesIO()
        strip.save(buf, format="PNG")
        archive.writestr(ZipInfo(name), buf.getvalue())

    with ZipFile(OUT / "motion.zip", "w") as archive:
        for row in range(6 * ROLL_FRAMES // ROLL_COLUMNS):
            strip = Image.new("RGBA", (ROLL_COLUMNS * ROLL_SIZE, ROLL_SIZE))
            for col in range(ROLL_COLUMNS):
                face, frame = divmod(row * ROLL_COLUMNS + col, ROLL_FRAMES)
                strip.paste(rolling_die(face + 1, frame), (col * ROLL_SIZE, 0))
            write_strip(f"roll{row}.png", strip)
            dims = (ROLL_COLUMNS * SMALL_ROLL_SIZE, SMALL_ROLL_SIZE)
            write_strip(f"compact{row}.png", strip.resize(dims, Image.Resampling.LANCZOS))

        for token in range(6):
            strip = Image.new("RGBA", ((2 * LEAN_STEPS + 1) * PIECE_SIZE, PIECE_SIZE))
            master = Image.new("RGBA", (500, 500))
            figurine(Pen(master, 5), token)
            for lean in range(-LEAN_STEPS, LEAN_STEPS + 1):
                tilt = master.rotate(-lean * 1.85, center=(250, 400), resample=Image.Resampling.BICUBIC)
                strip.paste(
                    tilt.resize((PIECE_SIZE, PIECE_SIZE), Image.Resampling.LANCZOS),
                    ((lean + LEAN_STEPS) * PIECE_SIZE, 0),
                )
            write_strip(f"hop{token}.png", strip)


def sheet():
    cells = []
    for i in range(14):
        cell = Image.new("RGBA", (400, 400))
        p = Pen(cell, 4)
        if i < 6:
            figurine(p, i)
        elif i < 12:
            cell = rolling_die(i - 5, ROLL_FRAMES - 1, size=400)
        else:
            building(p, i == 13)
        cells.append(cell)
    sizes = [14, 18, 22, 26, 32, 38, 44, 52, 64, 80, 98, 120, 144]
    atlas = Image.new("RGBA", (max(sizes) * len(cells), sum(sizes)))
    y = 0
    for size in sizes:
        for i, cell in enumerate(cells):
            atlas.paste(cell.resize((size, size), Image.Resampling.LANCZOS), (size * i, y))
        y += size
    atlas.save(OUT / "pieces.png")
    (OUT / "sizes.json").write_text(json.dumps(sizes) + "\n", encoding="utf8")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    sheet()
    motion_sheets()
    data = json.loads((ROOT / "data/game_data.json").read_text(encoding="utf8"))
    board(data)
    lettering(data)
