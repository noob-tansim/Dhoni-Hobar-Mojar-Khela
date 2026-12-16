"""The two card stacks and their canvas-based lift and flip."""

import math

import gui_art as art

LIFT_MS = 510
FLIP_MS = 620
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


def _ease(t):
    t = max(0, min(t, 1))
    return t * t * (3 - 2 * t)


class Draw:
    """Project each side from its original coordinates to avoid cumulative distortion."""

    def __init__(self, cv, deck, slot, center, width, card, fonts):
        self.cv, self.slot, self.m = cv, slot, center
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
        self.shapes = {}
        for side in ("cardback", "cardfront"):
            self.shapes[side] = [
                (item, cv.coords(item)) for item in cv.find_withtag(side) if cv.type(item) != "text"
            ]
        self.shapes["shadow"] = [(self.shadow, cv.coords(self.shadow))]
        cv.itemconfigure("cardfront", state="hidden")

    def frame(self, elapsed):
        cv, m = self.cv, self.m
        if elapsed >= DRAW_MS:
            cv.delete("cardback")
            cv.delete(self.shadow)
            # Restore the native text and geometry together once the paper is flat.
            for item, coords in self.shapes["cardfront"]:
                cv.coords(item, *coords)
            cv.move("cardfront", m, self.y)
            cv.addtag_withtag("revealed", "cardfront")
            cv.itemconfigure("cardfront", state="normal")
            return True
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
        for layer in ("shadow", side):
            dy = self.h * 0.09 * lift * (1 + cosine) / 2 if layer == "shadow" else 0
            for item, coords in self.shapes[layer]:
                points = []
                for x, y in zip(coords[::2], coords[1::2]):
                    k = 1 / (1 + x * depth)
                    points.extend((cx + x * scale_x * k * abs(cosine), cy + y * scale_y * k + dy))
                cv.coords(item, *points)
                if layer == "cardfront":
                    cv.itemconfigure(item, state="normal")
        return False
