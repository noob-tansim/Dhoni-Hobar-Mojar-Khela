"""Shared projection for the tabletop painter, hit testing and follow camera."""

from __future__ import annotations

from dataclasses import dataclass

WIDTHS = (600, 700, 800, 900, 1000, 1100, 1200, 1300, 1400)
CLOSE = 2200
ZOOM_WIDTHS = tuple(range(WIDTHS[0], CLOSE + 1, 100))
ASPECT = 0.68
CORNER = 0.131
STEP = (1 - CORNER * 2) / 9


def bounds(index):
    """Tile bounds in unit board coordinates before rotation."""
    side, n = divmod(index, 10)
    a = 1 - CORNER - n * STEP if n else 1 - CORNER
    b = a + STEP if n else 1.0
    x, y, u, v = a, 1 - CORNER, b, 1.0
    for _ in range(side):
        x, y, u, v = 1 - v, x, 1 - y, u
    return x, y, u, v


@dataclass(frozen=True)
class View:
    width: int
    cx: float
    cy: float

    def project(self, u, v):
        return (self.cx + (u - v) * self.width / 2, self.cy + (u + v - 1) * self.width * ASPECT / 2)

    def point(self, i, a=0.5, b=0.5):
        """a runs along an edge in play order. b runs from inside to outside."""
        u, v, x, y = bounds(i)
        a = 1 - a
        for _ in range(i // 10):
            a, b = 1 - b, a
        return self.project(u + (x - u) * a, v + (y - v) * b)

    def polygon(self, i, inset=0, depth=1):
        return [
            self.point(i, a, b)
            for a, b in (
                (inset, inset),
                (1 - inset, inset),
                (1 - inset, depth - inset),
                (inset, depth - inset),
            )
        ]

    def unproject(self, x, y):
        dx, dy = (x - self.cx) / self.width, (y - self.cy) / (self.width * ASPECT)
        return 0.5 + dx + dy, 0.5 - dx + dy

    def hit(self, x, y):
        u, v = self.unproject(x, y)
        for i in range(40):
            x0, y0, x1, y1 = bounds(i)
            if x0 <= u <= x1 and y0 <= v <= y1:
                return i
        return None

    def occupants(self, tile, count):
        """Place sprite centers in the tile's own rectangle before projecting it."""
        if not count:
            return []
        if count == 1:
            return [self.point(tile)]

        x0, y0, x1, y1 = bounds(tile)
        # Fill one diagonal, then the other. The third piece shares a row
        # with the first and a column with the second.
        # The larger corner spaces have room for a tighter group below the title.
        lo = 0.36 if tile % 10 == 0 and count <= 4 else 0.28
        hi = 1 - lo
        slots = [(hi, lo), (lo, hi), (lo, lo), (hi, hi)]
        if count == 5:
            slots.append((0.5, 0.5))
        elif count == 6:
            slots = [(u, v) for v in (0.28, 0.72) for u in (0.22, 0.5, 0.78)]
            if y1 - y0 > x1 - x0:
                slots = [(v, u) for u, v in slots]
        return [self.project(x0 + u * (x1 - x0), y0 + v * (y1 - y0)) for u, v in slots[:count]]


class SquareView(View):
    """Same tile bounds and travel order, seen from directly overhead."""

    def project(self, u, v):
        return self.cx + (u - 0.5) * self.width, self.cy + (v - 0.5) * self.width

    def unproject(self, x, y):
        return 0.5 + (x - self.cx) / self.width, 0.5 + (y - self.cy) / self.width


# All printed positions live on the same unit square as the 40 spaces.
DECK_WIDTH = 0.17
DECK_HEIGHT = DECK_WIDTH * 0.59
DECKS = {"community": (0.268, 0.268), "chance": (0.738, 0.738)}
DIAGONAL = 2 ** -0.5
TILT_STEPS = 16
PRINT_WIDTHS = (600, 700, 800, 900, 1000)


def diagonal_axes(flat, angle):
    """Project the Jail-to-Go-to-Jail baseline and its perpendicular onto the table."""
    a = (flat + angle) * DIAGONAL
    b = flat * DIAGONAL
    return a, b, -b, (flat + angle * ASPECT) * DIAGONAL


def print_layout(tiles):
    """Centers for the ink, including prices replaced by ownership dots."""
    centers = {"river": (0.5, 0.5)}
    for deck, (u, v) in DECKS.items():
        centers[deck] = u, v
        offset = 0.086 * DIAGONAL * (1 if deck == "community" else -1)
        centers[deck + "_label"] = u + offset, v + offset
    for tile in tiles:
        i = tile["id"]
        x0, y0, x1, y1 = bounds(i)
        side = i // 10
        if tile["type"] == "property":
            band = 0.215 * CORNER
            if side == 0:
                y0 += band
            elif side == 1:
                x1 -= band
            elif side == 2:
                y1 -= band
            else:
                x0 += band
        x = (x0 + x1) / 2
        corner = i % 10 == 0
        wide = side in (1, 3)
        special = tile.get("motif") and tile["type"] != "property"
        value = tile.get("price") or tile.get("amount")
        centers[f"name{i}"] = x, y0 + (y1 - y0) * (0.23 if corner else 0.31 if special else 0.36)
        if special:
            centers[f"icon{i}"] = (
                x - (0.0275 if wide and value else 0),
                y0 + (y1 - y0) * (0.64 if corner or not wide else 0.70),
            )
        if value:
            centers[f"price{i}"] = x + (0.015 if special and wide else 0), y1 - 0.01625
    return centers


def tilt_sequence(square_width, angled_width):
    """Both rendering and preloading use these exact sprite keys, including endpoints."""
    flat = min(1000, max(400, round(square_width / 25) * 25))
    group = min(PRINT_WIDTHS, key=lambda w: abs(w - square_width - 50))
    angle = CLOSE if angled_width == CLOSE else group
    frames = [(flat, 0)]
    for step in range(1, TILT_STEPS):
        t = step / TILT_STEPS
        frames.append((round((group - 50) * (1 - t)), round(angle * t)))
    frames.append((0, angled_width))
    return frames


def print_frames():
    """All display and animation sizes used by the desktop client."""
    for w in range(400, 1001, 25):
        yield w, 0
    for w in ZOOM_WIDTHS:
        yield 0, w
    for w in PRINT_WIDTHS:
        for end in (w, CLOSE):
            yield from tilt_sequence(w - 50, end)[1:-1]
