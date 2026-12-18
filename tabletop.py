"""Tk renderer. The overview and moving camera share the board_view transform."""

import json
import tkinter as tk
from zipfile import ZipFile

from board_view import (
    CLOSE,
    CORNER,
    DECKS,
    DECK_WIDTH,
    DECK_HEIGHT,
    SquareView,
    View,
    TILT_STEPS,
    ZOOM_WIDTHS,
    tilt_sequence,
    print_layout,
)
from common import ROOT, taka
from motion import LEAN_STEPS, PIECE_SIZE, ROLL_COLUMNS, ROLL_FRAMES, ROLL_SIZE, SMALL_ROLL_SIZE

ART = ROOT / "assets" / "tabletop"


def token_size(count):
    return 0.036 if count == 1 else 0.029 if count == 2 else 0.021 if count < 5 else 0.016


class Atlas:
    def __init__(self, master):
        self.sheet = tk.PhotoImage(master=master, file=str(ART / "pieces.png"))
        self.sizes = json.loads((ART / "sizes.json").read_text(encoding="utf8"))
        self.cache = {}
        with ZipFile(ART / "motion.zip") as archive:

            def strip(name):
                return tk.PhotoImage(master=master, data=archive.read(name), format="png")

            rows = range(6 * ROLL_FRAMES // ROLL_COLUMNS)
            self.roll = [strip(f"roll{i}.png") for i in rows]
            self.compact = [strip(f"compact{i}.png") for i in rows]
            self.hops = [strip(f"hop{i}.png") for i in range(6)]

    def _frame(self, sheet, col, size, step):
        key = (sheet, col, step)
        if key not in self.cache:
            x = col * size
            image = tk.PhotoImage(master=sheet, width=size // step, height=size // step)
            image.tk.call(image, "copy", sheet, "-from", x, 0, x + size, size, "-subsample", step, step)
            self.cache[key] = image
        return self.cache[key]

    def rolling(self, value, frame, width):
        row, col = divmod((value - 1) * ROLL_FRAMES + frame, ROLL_COLUMNS)
        if 600 <= width < 900:
            return self._frame(self.compact[row], col, SMALL_ROLL_SIZE, 1)
        return self._frame(self.roll[row], col, ROLL_SIZE, 1 if width >= 900 else 2)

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
    def __init__(self, canvas, width, center, atlas, font):
        self.cv, self.width, self.m = canvas, width, center
        self.atlas, self.font = atlas, font
        self.plates = {
            w: tk.PhotoImage(master=canvas, file=str(ART / f"board-{w}.png")) for w in (width, CLOSE)
        }
        self.offset = (0, 0)
        self.square = SquareView(int(min(2 * center, width * 1.04) - 28), center, center)
        self.angled = View(width, center, center)
        self.view = self.square
        self.mode = "square"
        self.center_print = None
        # Load only the projections needed for this display and its follow camera.
        self.tilts = {w: tilt_sequence(self.square.width, w) for w in (width, CLOSE)}
        frames = {f"{a}-{b}": (a, b) for seq in self.tilts.values() for a, b in seq}
        # The push toward the player keeps the board at its settled angle.
        self.zoom = [
            (0, min(ZOOM_WIDTHS, key=lambda w: abs(w - (width + (CLOSE - width) * step / TILT_STEPS))))
            for step in range(TILT_STEPS + 1)
        ]
        frames.update({f"{a}-{b}": (a, b) for a, b in self.zoom})
        self.prints = {frame: {} for frame in frames.values()}
        for file in ("labels.zip", "waterfront.zip"):
            with ZipFile(ART / file) as archive:
                for name in archive.namelist():
                    prefix, key = name.split("/")
                    if prefix in frames:
                        self.prints[frames[prefix]][key[:-4]] = archive.read(name)
        self.images = {}

    def _images(self, frame):
        if frame not in self.images:
            self.images[frame] = {
                key: tk.PhotoImage(master=self.cv, data=png, format="png")
                for key, png in self.prints.pop(frame).items()
            }
        return self.images[frame]

    def warm_prints(self):
        for frame in list(self.prints):
            yield lambda frame=frame: self._images(frame)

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
            color = "#%02x%02x%02x" % (round(22 - 16 * t), round(83 - 40 * t), round(86 - 30 * t))
            cv.create_rectangle(m - r, m - r, m + r, m + r, fill=color, outline="", tags=tags)
        for tile in board["tiles"]:
            i = tile["id"]
            cv.create_polygon(v.polygon(i), fill=self._paper(tile), outline="#806445", tags=tags)
            if tile["type"] == "property":
                color = board["groups"][tile["group"]]["color"]
                cv.create_polygon(v.polygon(i, 0, 0.215), fill=color, outline="#5d4329", tags=tags)

    def begin_turn(self, board, returning, state, positions, colors, focus=None):
        """Interpolate the four corners of each tile between the two projections."""
        cv = self.cv
        cv.itemconfigure("world", state="hidden")
        self.center_print = None
        self.turn_items = []
        start = self.view
        if focus is not None:
            # Place the stationary token at screen center in the final projection.
            u, v = start.unproject(*focus)
            x, y = View(CLOSE, 0, 0).project(u, v)
            end = View(CLOSE, self.m - x, self.m - y)
            self.sequence = self.zoom if self.mode == "throw" else self.tilts[CLOSE]
        else:
            end = self.square if returning else self.angled
            self.sequence = self.tilts[start.width][::-1] if returning else self.tilts[end.width]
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
        for tile in board["tiles"]:
            i = tile["id"]
            polygon(lambda v: v.polygon(i), self._paper(tile), "#896541")
            if tile["type"] == "property":
                polygon(lambda v: v.polygon(i, 0, 0.22), board["groups"][tile["group"]]["color"], "#70503d")
            owner = colors.get(state.get("tiles", {}).get(str(i), {}).get("owner"))
            if owner:

                def marker(v):
                    x, y = v.project(*self.anchors[f"price{i}"])
                    r = v.width * 0.006
                    return [(x - r, y), (x, y - r), (x + r, y), (x, y + r)]

                polygon(marker, owner, "#382431")

        self.turn_prints = {}
        self.turn_frame_key = None
        for key, uv in self.anchors.items():
            if key.startswith("price") and state.get("tiles", {}).get(key[5:], {}).get("owner"):
                continue
            x, y = start.project(*uv)
            ex, ey = end.project(*uv)
            item = cv.create_image(x + dx, y + dy, tags="turning")
            self.turn_prints[key] = (item, x + dx, y + dy, ex, ey)

        self.turn_tokens = []
        groups = {}
        for player in state["players"]:
            if not player.get("bankrupt"):
                tile = positions.get(player["id"], player["pos"])
                groups.setdefault(tile, []).append(player)
        for tile, players in groups.items():
            n = len(players)
            players.sort(key=lambda player: player["id"])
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

        start, end = self.turn_widths
        frame = self.sequence[round(t * TILT_STEPS)]
        sprites = self._images(frame)
        for key, (item, x, y, ex, ey) in self.turn_prints.items():
            self.cv.coords(item, x + (ex - x) * t, y + (ey - y) * t)
            if frame != self.turn_frame_key:
                self.cv.itemconfigure(item, image=sprites[key])
        self.turn_frame_key = frame
        width = start + (end - start) * t
        for item, token, x, y, ex, ey, n in self.turn_tokens:
            image = self.atlas.get(token, width * token_size(n))
            self.cv.itemconfigure(item, image=image)
            self.cv.coords(item, x + (ex - x) * t, y + (ey - y) * t)

    def end_turn(self):
        self.cv.delete("turning")
        self.turn_prints = {}
        self.turn_items = []
        self.turn_tokens = []

    def paint(self, board, mode="square"):
        cv = self.cv
        cv.delete("world")
        self.offset = (0, 0)
        self.mode = mode
        self.marked = {}
        self.prices = {}
        tags = ("world", "base")
        if mode == "square":
            self.view = self.square
            self._flat_board(board)
            frame = self.tilts[self.width][0]
        else:
            self.view = View(CLOSE, self.m, self.m) if self.close else self.angled
            cv.create_image(self.m, self.m, image=self.plates[self.view.width], tags=tags)
            frame = (0, self.view.width)
        self.anchors = print_layout(board["tiles"])
        sprites = self._images(frame)
        self.center_print = None
        for key, uv in self.anchors.items():
            item = cv.create_image(*self.view.project(*uv), image=sprites[key], tags=tags)
            if key == "river" and mode == "square":
                self.center_print = item
                cv.itemconfigure(item, disabledimage=sprites["watermark"])
            if key.startswith("price"):
                self.prices[int(key[5:])] = item

    def dim_print(self, dim):
        if self.center_print is not None:
            self.cv.itemconfigure(self.center_print, state="disabled" if dim else "normal")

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
                x, y = v.project(*self.anchors[f"price{i}"])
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

    def deck_slot(self, deck):
        # Match the printed sprite's scale, including the rounded overview size.
        width = self.tilts[self.width][0][0] if self.mode == "square" else self.view.width
        x, y = self.view.project(*DECKS[deck])
        dx, dy = self.offset
        return x + dx, y + dy, width * DECK_WIDTH, width * DECK_HEIGHT

    def pan_to(self, x, y):
        # World coordinates remain stable for tweens. Only the canvas group moves.
        dx, dy = round(self.m - x), round(self.m - y)
        self.cv.move("world", dx - self.offset[0], dy - self.offset[1])
        self.offset = dx, dy

    def follow(self, x, y, tile):
        self.pan_to(x, y)
        if self.cv.find_withtag("landing"):
            self.cv.itemconfigure("landing-caption", state="normal")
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
            tags=("landing", "landing-caption"),
        )
        self.cv.create_text(
            self.m,
            self.m * 1.62 + 23,
            text=name,
            font=self.font(15, True),
            fill="#ffe2a4",
            tags=("landing", "landing-caption", "landing-name"),
        )

    @staticmethod
    def caption(tile):
        return tile["bn"] + ("    ·    " + taka(tile["price"]) if tile.get("price") else "")

    def hit(self, x, y):
        return self.view.hit(self.cv.canvasx(x) - self.offset[0], y - self.offset[1])
