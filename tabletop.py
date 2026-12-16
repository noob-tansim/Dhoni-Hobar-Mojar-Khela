"""Tk renderer. The overview and moving camera share the board_view transform."""

import json
import tkinter as tk
from pathlib import Path
from zipfile import ZipFile

from board_view import CLOSE, CORNER, SquareView, View
from card_draw import draw_stacks, stack_layout
from common import ROOT, taka
from motion import LEAN_STEPS, PIECE_SIZE, ROLL_COLUMNS, ROLL_FRAMES, ROLL_SIZE

MARKER_DEPTH = 0.815
ART = ROOT / "assets" / "tabletop"


class Atlas:
    def __init__(self, master):
        self.sheet = tk.PhotoImage(master=master, file=str(ART / "pieces.png"))
        self.sizes = json.loads((ART / "sizes.json").read_text(encoding="utf8"))
        self.cache = {}
        with ZipFile(ART / "motion.zip") as archive:

            def strip(name):
                return tk.PhotoImage(master=master, data=archive.read(name), format="png")

            self.roll = [strip(f"roll{i}.png") for i in range(6 * ROLL_FRAMES // ROLL_COLUMNS)]
            self.hops = [strip(f"hop{i}.png") for i in range(6)]

    def _frame(self, sheet, col, size, step):
        key = (sheet, col, step)
        if key not in self.cache:
            x = col * size
            image = tk.PhotoImage(master=sheet, width=size // step, height=size // step)
            image.tk.call(image, "copy", sheet, "-from", x, 0, x + size, size, "-subsample", step, step)
            self.cache[key] = image
        return self.cache[key]

    def rolling(self, value, frame, large):
        row, col = divmod((value - 1) * ROLL_FRAMES + frame, ROLL_COLUMNS)
        return self._frame(self.roll[row], col, ROLL_SIZE, 1 if large else 2)

    def hopping(self, token, lean, width):
        return self._frame(self.hops[token], lean + LEAN_STEPS, PIECE_SIZE, max(1, round(PIECE_SIZE / width)))

    def get(self, index, target):
        size = min(self.sizes, key=lambda n: abs(n - target))
        key = index, size
        if key not in self.cache:
            image = tk.PhotoImage(master=self.sheet, width=size, height=size)
            x = index * size
            y = sum(self.sizes[: self.sizes.index(size)])
            image.tk.call(image, "copy", self.sheet, "-from", x, y, x + size, y + size)
            self.cache[key] = image
        return self.cache[key]


class Table:
    def __init__(self, canvas, width, center, atlas, motifs, font):
        self.cv, self.width, self.m = canvas, width, center
        self.atlas, self.motifs, self.font = atlas, motifs, font
        self.plates = {
            w: tk.PhotoImage(master=canvas, file=str(ART / f"board-{w}.png")) for w in (width, CLOSE)
        }
        with ZipFile(ART / "waterfront.zip") as archive:
            self.skyline = tk.PhotoImage(master=canvas, data=archive.read(f"{width}.png"), format="png")
        self.lettering = {}
        with ZipFile(ART / "labels.zip") as archive:
            for w in (width, CLOSE):
                self.lettering[w] = {
                    Path(name).stem: tk.PhotoImage(master=canvas, data=archive.read(name), format="png")
                    for name in archive.namelist()
                    if name.startswith(f"{w}/")
                }
        self.offset = (0, 0)
        self.square = SquareView(int(min(2 * center, width * 1.04) - 28), center, center)
        self.angled = View(width, center, center)
        self.view = self.square
        self.mode = "square"

    @property
    def close(self):
        return self.mode == "follow"

    @staticmethod
    def _paper(tile):
        return {
            "chance": "#f7d192",
            "community": "#b5dfcd",
            "rail": "#c9dfe7",
            "utility": "#c4dedc",
            "tax": "#f4d8ad",
            "go": "#f7b581",
            "parking": "#b5dfa7",
            "jail": "#f2bf99",
            "gotojail": "#f2bf99",
        }.get(tile["type"], "#fff3d8")

    def _flat_board(self, board):
        cv, v = self.cv, self.square
        tags = ("world", "base")
        unit = v.width / 800
        outer = v.width / 2
        for inset, fill, edge in [
            (-6, "#63391f", "#e7ac59"),
            (-2, "#d6a25e", "#fff3bf"),
            (0, "#103b40", "#6e462a"),
            (CORNER * v.width + 3, "#103b40", "#d78c32"),
            (CORNER * v.width + 6, "#103b40", "#f6c574"),
            (CORNER * v.width + 9, "#0d3439", "#925938"),
        ]:
            r = outer - inset
            cv.create_rectangle(
                self.m - r, self.m - r, self.m + r, self.m + r, fill=fill, outline=edge, tags=tags
            )
        m = self.m
        for i in range(42, 0, -1):
            t = (i / 42) ** 2
            r = (outer - CORNER * v.width - 10) * i / 42
            color = "#%02x%02x%02x" % (round(22 - 16*t), round(83 - 40*t), round(86 - 30*t))
            cv.create_rectangle(m-r, m-r, m+r, m+r, fill=color, outline="", tags=tags)
        cv.create_image(m, m - .18 * v.width, image=self.skyline, tags=tags)
        for sign in (-1, 1):
            for j in range(3):
                x = m + sign * (.301 - j * .014) * v.width
                cv.create_polygon(x-4*unit, m, x, m-3*unit, x+4*unit, m, x, m+3*unit, fill="#e0b264", tags=tags)
        self.deck_slots = draw_stacks(cv, m, v.width, True, self.font)
        self.price_xy = {}
        for tile in board["tiles"]:
            i = tile["id"]
            pts = v.polygon(i)
            cv.create_polygon(pts, fill=self._paper(tile), outline="#806445", tags=tags)
            x0, y0 = map(min, zip(*pts))
            x1, y1 = map(max, zip(*pts))
            corner = i % 10 == 0
            side = i // 10
            if tile["type"] == "property":
                color = board["groups"][tile["group"]]["color"]
                cv.create_polygon(v.polygon(i, 0, 0.215), fill=color, outline="#5d4329", tags=tags)
                band = 0.215 * CORNER * v.width
                if side == 0:
                    y0 += band
                elif side == 1:
                    x1 -= band
                elif side == 2:
                    y1 -= band
                else:
                    x0 += band
            x, y = (x0 + x1) / 2, (y0 + y1) / 2
            wide = side in (1, 3)
            special = tile.get("motif") and tile["type"] != "property"
            name = tile["bn"]
            if not wide and not corner:
                name = name.replace(" ", "\n")
            size = round((16 if corner else 13.5) * unit)
            family = self.font(9, True)[0]
            while size > 7 and any(
                cv.tk.call("font", "measure", (family, -size, "bold"), row) > x1 - x0 - 4
                for row in name.splitlines()
            ):
                size -= 1
            cv.create_text(
                x,
                y0 + (y1 - y0) * (0.23 if corner else 0.31 if special else 0.36),
                text=name,
                font=(family, -size, "bold"),
                justify="center",
                fill="#17303a",
                tags=tags,
            )
            value = tile.get("price") or tile.get("amount")
            py = y1 - 13 * unit
            if special:
                sy = y0 + (y1 - y0) * (0.64 if corner or not wide else 0.70)
                scale = 43 if corner else 19 if wide else 23
                self.motifs.draw(
                    cv, tile["motif"], x - (22 * unit if wide and value else 0), sy, scale * unit, tags
                )
            if value:
                px = x + (12 * unit if special and wide else 0)
                self.price_xy[i] = px, py
                self.prices[i] = cv.create_text(
                    px,
                    py,
                    text=taka(value),
                    font=(family, -max(8, round(12 * unit)), "bold"),
                    fill="#395067",
                    tags=tags,
                )

    def begin_turn(self, board, returning, state, positions, colors):
        """Interpolate the four corners of each tile between the two projections."""
        cv = self.cv
        cv.itemconfigure("world", state="hidden")
        self.turn_items = []
        start = self.view
        end = self.square if returning else self.angled
        dx, dy = self.offset

        def polygon(points, fill, outline, width=1):
            source = [(x + dx, y + dy) for x, y in points(start)]
            target = points(end)
            item = cv.create_polygon(source, fill=fill, outline=outline, width=width, tags="turning")
            self.turn_items.append((item, [(a, b - a) for p, q in zip(source, target) for a, b in zip(p, q)]))

        polygon(
            lambda v: [v.project(u, b) for u, b in ((0, 0), (1, 0), (1, 1), (0, 1))], "#103940", "#dfa950", 8
        )
        for inset, color in ((0.137, "#e4b962"), (0.144, "#437372")):
            polygon(
                lambda v: [
                    v.project(a, b)
                    for a, b in (
                        (inset, inset),
                        (1 - inset, inset),
                        (1 - inset, 1 - inset),
                        (inset, 1 - inset),
                    )
                ],
                "",
                color,
                2,
            )
        # Keep the skyline and the actual deck backs on the felt as its corners move.
        self.turn_sky = cv.create_image(0, 0, image=self.skyline, tags="turning")
        self.sky_path = (dx, self.m + dy - start.width * (.18 if start is self.square else .107),
                         self.m - end.width * (.18 if returning else .107))
        self.turn_stacks = {}
        for deck, target in stack_layout(self.m, end.width, returning).items():
            tag = "deck_" + deck
            cv.itemconfigure(tag, state="normal")
            cv.tag_raise(tag)
            x, y, w, h = self.deck_slots[deck]
            origin = x + dx, y + dy, w, h
            self.turn_stacks[tag] = (origin, target, origin)

        for tile in board["tiles"]:
            i = tile["id"]
            polygon(lambda v: v.polygon(i), self._paper(tile), "#896541")
            if tile["type"] == "property":
                polygon(lambda v: v.polygon(i, 0, 0.22), board["groups"][tile["group"]]["color"], "#70503d")
            owner = colors.get(state.get("tiles", {}).get(str(i), {}).get("owner"))
            if owner:

                def marker(v):
                    x, y = self.price_xy[i] if v is self.square else v.point(i, 0.5, MARKER_DEPTH)
                    r = v.width * 0.006
                    return [(x - r, y), (x, y - r), (x + r, y), (x, y + r)]

                polygon(marker, owner, "#382431")

        self.turn_tokens = []
        groups = {}
        for player in state["players"]:
            if not player.get("bankrupt"):
                tile = positions.get(player["id"], player["pos"])
                groups.setdefault(tile, []).append(player)
        for tile, players in groups.items():
            n = len(players)
            for player, (x, y), (ex, ey) in zip(players, start.occupants(tile, n), end.occupants(tile, n)):
                item = cv.create_image(x + dx, y + dy, tags="turning")
                self.turn_tokens.append((item, player["token"], x + dx, y + dy, ex, ey, n))
        self.turn_widths = start.width, end.width
        cv.create_rectangle(self.m - 102, 10, self.m + 102, 42, fill="#082129", outline="", tags="turning")
        cv.tag_raise("center")

    def turn_frame(self, progress):
        t = progress * progress * (3 - 2 * progress)
        for item, coords in self.turn_items:
            self.cv.coords(item, *(a + t * delta for a, delta in coords))

        dx, y0, y1 = self.sky_path
        self.cv.coords(self.turn_sky, self.m + dx * (1 - t), y0 + (y1 - y0) * t)
        for tag, (origin, target, previous) in self.turn_stacks.items():
            x, y, w, h = previous
            current = tuple(a + (b - a) * t for a, b in zip(origin, target))
            self.cv.scale(tag, x, y, current[2] / w, current[3] / h)
            self.cv.move(tag, current[0] - x, current[1] - y)
            self.turn_stacks[tag] = (origin, target, current)

        start, end = self.turn_widths
        width = start + (end - start) * t
        for item, token, x, y, ex, ey, n in self.turn_tokens:
            image = self.atlas.get(token, width * (0.043 if n == 1 else 0.024))
            self.cv.itemconfigure(item, image=image)
            self.cv.coords(item, x + (ex - x) * t, y + (ey - y) * t - image.height() * 0.32)

    def end_turn(self):
        self.cv.delete("turning")
        self.turn_items = []
        self.turn_tokens = []

    def paint(self, board, mode="square"):
        cv = self.cv
        cv.delete("world")
        self.offset = (0, 0)
        self.mode = mode
        self.marked = {}
        self.prices = {}
        if mode == "square":
            self.view = self.square
            self._flat_board(board)
            return
        self.view = View(CLOSE, self.m, self.m) if self.close else self.angled
        w = self.view.width
        tags = ("world", "base")
        cv.create_image(self.m, self.m, image=self.plates[w], tags=tags)
        self.deck_slots = draw_stacks(cv, self.m, w, False, self.font)
        unit = w / 1000
        labels = self.lettering[w]
        for tile in board["tiles"]:
            i = tile["id"]
            corner = i % 10 == 0
            if tile["type"] != "property" and tile.get("motif"):
                x, y = self.surface(i, 0.42 if corner else 0.16)
                self.motifs.draw(cv, tile["motif"], x, y, (34 if corner else 19) * unit, tags)
            cv.create_image(*self.surface(i, 0.77 if corner else 0.49), image=labels[f"name{i}"], tags=tags)
            if f"price{i}" in labels:
                self.prices[i] = cv.create_image(
                    *self.surface(i, MARKER_DEPTH), image=labels[f"price{i}"], tags=tags
                )

    def surface(self, tile, depth):
        """Center across the tile, measured from the inner band toward the rim."""
        x, y = self.view.point(tile, 0.5, depth)
        return x, y - self.view.width * 0.004

    def update(self, state, colors, show_focus=True):
        cv, v = self.cv, self.view
        unit = v.width / 1000
        focus = (state.get("auction") or {}).get("tile", state.get("pending_buy")) if show_focus else None
        for i in range(40):
            info = state.get("tiles", {}).get(str(i), {})
            owner = colors.get(info.get("owner"))
            houses, mortgage = info.get("houses", 0), info.get("mortgaged")
            signature = owner, houses, mortgage, i == focus
            if self.marked.get(i) == signature:
                continue
            self.marked[i] = signature
            tag = f"d{i}"
            tags = ("world", tag)
            cv.delete(tag)
            if i in self.prices:
                cv.itemconfigure(self.prices[i], state="hidden" if owner else "normal")
            if owner:
                x, y = self.price_xy[i] if self.mode == "square" else self.surface(i, MARKER_DEPTH)
                r = 5.5 * unit
                cv.create_oval(
                    x - r,
                    y - r,
                    x + r,
                    y + r,
                    fill=owner,
                    outline="#382431",
                    width=max(1, round(1.5 * unit)),
                    tags=tags,
                )
                if mortgage:
                    cv.create_line(x - r, y + r, x + r, y - r, fill="#ffffff", width=2, tags=tags)
                    cv.create_line(
                        *v.point(i, 0, 0.94), *v.point(i, 1, 0.94), fill="#ae2437", width=4, tags=tags
                    )
                for k in range(1 if houses == 5 else houses):
                    x, y = v.point(i, 0.5 if houses == 5 else 0.5 + (k - (houses - 1) / 2) * 0.235, 0.12)
                    img = self.atlas.get(13 if houses == 5 else 12, unit * (26 if houses == 5 else 15))
                    cv.create_image(x, y - (0 if self.mode == "square" else 6 * unit), image=img, tags=tags)
            if i == focus:
                cv.create_polygon(
                    v.polygon(i, 0.025)
                    if self.mode == "square"
                    else [(x, y - unit * 4) for x, y in v.polygon(i, 0.025)],
                    outline="#fc8300",
                    width=4,
                    fill="",
                    tags=tags,
                )
            cv.move(tag, *self.offset)
        cv.tag_raise("tok")

    def follow(self, x, y, tile):
        # World coordinates remain stable for tweens. Only the canvas group moves.
        dx, dy = round(self.m - x), round(self.m - y)
        self.cv.move("world", dx - self.offset[0], dy - self.offset[1])
        self.offset = dx, dy
        if self.cv.find_withtag("landing"):
            self.cv.itemconfigure("landing-name", text=self.caption(tile))
            return
        self.cv.create_rectangle(
            self.m - self.width, 0, self.m + self.width, 75, fill="#082129", outline="", tags="landing"
        )
        self.cv.create_rectangle(
            self.m - self.width,
            self.m * 2 - 55,
            self.m + self.width,
            self.m * 2,
            fill="#082129",
            outline="",
            tags="landing",
        )
        name = self.caption(tile)
        self.cv.create_rectangle(
            self.m - 158,
            self.m * 1.62,
            self.m + 158,
            self.m * 1.62 + 46,
            fill="#092833",
            outline="#d99642",
            width=2,
            tags="landing",
        )
        self.cv.create_text(
            self.m,
            self.m * 1.62 + 23,
            text=name,
            font=self.font(15, True),
            fill="#ffe2a4",
            tags=("landing", "landing-name"),
        )

    @staticmethod
    def caption(tile):
        return tile["bn"] + ("    ·    " + taka(tile["price"]) if tile.get("price") else "")

    def hit(self, x, y):
        return self.view.hit(self.cv.canvasx(x) - self.offset[0], y - self.offset[1])
