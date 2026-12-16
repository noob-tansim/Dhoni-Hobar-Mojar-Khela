"""The two card stacks and their canvas-based lift and flip."""

import math

import gui_art as art
from board_view import ASPECT

LIFT_MS = 510
FLIP_MS = 830
DRAW_MS = LIFT_MS + FLIP_MS
FACE_W, FACE_H = 0.47, 0.30


def _back(cv, deck, x, y, w, h, tags):
    color = "#21488c" if deck == "community" else "#a12e56"
    _, motif, _ = art.DECK_STYLE[deck]
    gold = "#ffe3a5"
    for inset, edge in [(0, "#fff4ce"), (h * 0.07, gold)]:
        a, b = w / 2 - inset, h / 2 - inset
        art.rounded_rect(cv, x - a, y - b, x + a, y + b, h * 0.09, fill=color, outline=edge, tags=tags)
    for sign in (-1, 1):
        for offset, radius in [(0.30, 0.055), (0.37, 0.027)]:
            u, r = x + sign * w * offset, h * radius
            cv.create_polygon(u - r, y, u, y - r, u + r, y, u, y + r, fill=gold, tags=tags)
    art.draw_motif(cv, motif, x, y, h * 0.77, gold, tags, width=max(1.5, h * 0.035))


def _projectable_oval(cv, item):
    """Use the whole perimeter because a Tk oval's bounding box cannot rotate."""
    x0, y0, x1, y1 = cv.coords(item)
    x, y = (x0 + x1) / 2, (y0 + y1) / 2
    angles = (math.tau * i / 48 for i in range(48))
    points = [(x + (x1 - x) * math.cos(a), y + (y1 - y) * math.sin(a)) for a in angles]
    style = {key: cv.itemcget(item, key) for key in ("fill", "outline", "width")}
    ring = cv.create_polygon(points, tags=cv.gettags(item), **style)
    cv.tag_lower(ring, item)
    cv.delete(item)
    return ring


def _ease(t):
    t = max(0, min(t, 1))
    return t * t * (3 - 2 * t)


class Draw:
    """Project each side from its original coordinates to avoid cumulative distortion."""

    def __init__(self, cv, deck, slot, center, width, card, fonts, tilted=False):
        self.cv, self.slot, self.m = cv, slot, center
        self.tilted = tilted
        if tilted:
            width = max(width, 730)
        self.w, self.h = width * FACE_W, width * FACE_H
        self.y = center - width * 0.027
        self.shadow = art.rounded_rect(
            cv,
            -self.w / 2,
            -self.h / 2,
            self.w / 2,
            self.h / 2,
            10,
            fill="#06252c",
            outline="",
            tags=("cardpop",),
        )
        _back(cv, deck, 0, 0, self.w, self.h, ("cardpop", "cardback"))
        art.draw_card_face(
            cv, deck, card, -self.w / 2, -self.h / 2, self.w, self.h, fonts, ("cardpop", "cardfront")
        )
        # Preserve the shaped Bangla strings and their original type sizes. Animate
        # the anchors in card space, with the line widths shrinking with the paper.
        self.ink = {}
        self.shapes = {}
        for side in ("cardback", "cardfront"):
            self.shapes[side] = []
            for item in cv.find_withtag(side):
                if cv.type(item) == "text":
                    font = cv.itemcget(item, "font")
                    family, size, weight = (
                        cv.tk.call("font", "configure", font, "-" + k) for k in ("family", "size", "weight")
                    )
                    self.ink[item] = (
                        cv.coords(item),
                        family,
                        abs(int(size)),
                        weight,
                        float(cv.itemcget(item, "width")),
                    )
                else:
                    if cv.type(item) == "oval":
                        item = _projectable_oval(cv, item)
                    self.shapes[side].append((item, cv.coords(item)))
        self.shapes["shadow"] = [(self.shadow, cv.coords(self.shadow))]
        cv.itemconfigure("cardfront", state="hidden")

    def frame(self, elapsed):
        cv, m = self.cv, self.m
        sx, sy, sw, sh = self.slot
        lift = _ease(elapsed / LIFT_MS)
        angle = math.pi * _ease((elapsed - LIFT_MS) / FLIP_MS)
        scale_x = sw / self.w + (1 - sw / self.w) * lift
        scale_y = sh / self.h + (1 - sh / self.h) * lift
        cx = sx + (m - sx) * lift
        cy = sy + (self.y - sy) * lift - self.h * (0.19 * math.sin(math.pi * lift) + 0.065 * math.sin(angle))
        cosine = math.cos(angle)
        side = "cardback" if cosine > 0 else "cardfront"
        depth = math.copysign(math.sin(angle), cosine) / (self.w * 2)
        if side == "cardfront":
            cv.delete("cardback")
        tilt = (1 - lift) if self.tilted else 0
        # Interpolate the two basis vectors of the deck into the upright card.
        ax, bx = scale_x * (1 - tilt / 2), -scale_y * tilt / 2
        ay, by = scale_x * tilt * ASPECT / 2, scale_y * (1 - tilt * (1 - ASPECT / 2))
        for layer in ("shadow", side):
            dy = self.h * 0.09 * lift * (1 + cosine) / 2 if layer == "shadow" else 0
            for item, coords in self.shapes[layer]:
                points = []
                for x, y in zip(coords[::2], coords[1::2]):
                    k = 1 / (1 + x * depth)
                    points.extend((cx + (x * ax + y * bx) * k * abs(cosine), cy + (x * ay + y * by) * k + dy))
                cv.coords(item, *points)
                if layer == "cardfront":
                    cv.itemconfigure(item, state="normal")
        if side == "cardfront" and abs(cosine) > 0.035:
            for item, ((x, y), family, px, weight, wrap) in self.ink.items():
                k = 1 / (1 + x * depth)
                # Wrap within the nearer edge of the foreshortened paper. Otherwise
                # centered text can extend beyond the narrow side halfway through a flip.
                scale = abs(cosine) / (1 + abs(depth) * self.w / 2) if wrap else abs(cosine) * k
                cv.coords(item, cx + x * abs(cosine) * k, cy + y * k)
                # A line at height y follows the same sloping baseline as the rules.
                angle = math.degrees(math.atan2(y * depth, abs(cosine)))
                cv.itemconfigure(
                    item,
                    font=(family, -max(1, round(px * scale)), weight),
                    angle=angle,
                    width=round(wrap * scale),
                    state="normal",
                )
        if elapsed >= DRAW_MS:
            cv.delete(self.shadow)
            cv.addtag_withtag("revealed", "cardfront")
            return True
        return False
