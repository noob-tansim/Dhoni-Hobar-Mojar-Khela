"""Tk renderer. The overview and moving camera share the board_view transform."""

import json
import tkinter as tk
from zipfile import ZipFile

from board_view import CLOSE, View
from common import ROOT, taka
from motion import LEAN_STEPS, PIECE_SIZE, ROLL_COLUMNS, ROLL_FRAMES, ROLL_SIZE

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
        self.offset = (0, 0)
        self.view = View(width, center, center)
        self.close = False

    def paint(self, board, close=False):
        cv = self.cv
        cv.delete("world")
        self.offset = (0, 0)
        self.close = close
        w = CLOSE if close else self.width
        self.view = View(w, self.m, self.m)
        self.prices = {}
        tags = ("world", "base")
        cv.create_image(self.m, self.m, image=self.plates[w], tags=tags)
        unit = w / 1000
        for tile in board["tiles"]:
            i = tile["id"]
            x, y = self.view.point(i, 0.5, 0.56 if i % 10 else 0.5)
            y -= unit * 4
            price = tile.get("price") or tile.get("amount")
            if tile.get("motif"):
                size = 34 if i % 10 == 0 else 20 if price else 27
                self.motifs.draw(cv, tile["motif"], x, y - (7 if price else 0) * unit, size * unit, tags)
            if price:
                self.prices[i] = cv.create_text(
                    x,
                    y + 10 * unit,
                    text=taka(price),
                    font=self.font(max(7, round(9 * unit)), True),
                    fill="#243643",
                    tags=tags,
                )
            if i % 10 and not close:
                sx = -1 if i < 20 else 1
                sy = 1 if i < 10 or i > 30 else -1
                ax, ay = self.view.point(i, 0.5, 1.0)
                # Names sit beyond the raised rim, aligned with the outside of each tile.
                px, py = ax + sx * 13 * unit, ay + sy * (34 * unit) + (7 * unit if sy == 1 else 0)
                anchor = "e" if sx < 0 else "w"
                if abs(ax - self.m) > 0.35 * w:
                    anchor = "center"
                    px = ax + sx * 8 * unit
                    px = self.m + sx * min(abs(px - self.m), 0.438 * w)
                cv.create_text(
                    px,
                    py,
                    text=tile["bn"],
                    font=self.font(max(8, round(10 * unit)), True),
                    anchor=anchor,
                    fill="#e9e1cc",
                    tags=tags,
                )
            if i % 10 == 0:
                cv.create_text(
                    x,
                    y + 23 * unit,
                    text=tile["bn"],
                    fill="#213038",
                    font=self.font(max(8, round(10 * unit)), True),
                    tags=tags,
                )
        self.marked = {}

    def update(self, state, colors):
        cv, v = self.cv, self.view
        unit = v.width / 1000
        focus = (state.get("auction") or {}).get("tile", state.get("pending_buy"))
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
                x, y = v.point(i, 0.5, 0.56)
                y += 7 * unit
                r = max(4, 6 * unit)
                cv.create_oval(x - r, y - r, x + r, y + r, fill=owner, outline="#382431", width=2, tags=tags)
                if mortgage:
                    cv.create_line(x - r, y + r, x + r, y - r, fill="#ffffff", width=2, tags=tags)
                    cv.create_line(
                        *v.point(i, 0, 0.94), *v.point(i, 1, 0.94), fill="#ae2437", width=4, tags=tags
                    )
                for k in range(1 if houses == 5 else houses):
                    x, y = v.point(i, 0.5 if houses == 5 else 0.5 + (k - (houses - 1) / 2) * 0.235, 0.12)
                    img = self.atlas.get(13 if houses == 5 else 12, unit * (26 if houses == 5 else 15))
                    cv.create_image(x, y - 6 * unit, image=img, tags=tags)
            if i == focus:
                cv.create_polygon(
                    [(x, y - unit * 4) for x, y in v.polygon(i, 0.025)],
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
