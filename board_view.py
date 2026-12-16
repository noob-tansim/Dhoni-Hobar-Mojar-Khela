"""Shared projection for the tabletop painter, hit testing and follow camera."""

from __future__ import annotations

from dataclasses import dataclass

WIDTHS = (600, 700, 800, 900, 1000, 1100, 1200, 1300, 1400)
CLOSE = 2200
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
        if count == 1:
            return [self.point(tile, 0.5, 0.56)]
        cols = 2 if count <= 4 else 3
        rows = (count + cols - 1) // cols
        positions = []
        for n in range(count):
            row, col = divmod(n, cols)
            size = min(cols, count - row * cols)
            positions.append(self.point(tile, (col + 0.5) / size, (row + 0.5) / rows))
        return positions


class SquareView(View):
    """Same tile bounds and travel order, seen from directly overhead."""

    def project(self, u, v):
        return self.cx + (u - 0.5) * self.width, self.cy + (v - 0.5) * self.width

    def unproject(self, x, y):
        return 0.5 + (x - self.cx) / self.width, 0.5 + (y - self.cy) / self.width

    def occupants(self, tile, count):
        # Reserve the upper part of each square for its name. Arrange pieces
        # along the lower edge, keeping the middle free for the price/owner.
        x0, _, x1, y1 = bounds(tile)
        u = (x0 + x1) / 2
        side = tile // 10
        if tile % 10:
            if side in (1, 3):
                u += -0.013 if side == 1 else 0.013
            elif side == 2:
                y1 -= 0.028
        gap = 0.025 if tile % 10 and side in (0, 2) else 0.034
        if count <= 2:
            return [self.project(u + gap * sign, y1 - 0.007) for sign in (1, -1)[:count]]
        return [self.project(u + (k % 3 - 1) * gap, y1 - 0.006 - (k // 3) * 0.022) for k in range(count)]
