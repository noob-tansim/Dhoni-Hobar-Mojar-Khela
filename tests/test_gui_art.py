"""Tests for gui_art.py: number formatting, and that every drawing works and is fast.

GUI tests use one withdrawn Tk root and are skipped cleanly when Tk cannot start
(for example on a headless machine).

    python -m unittest tests.test_gui_art -v
"""
from __future__ import annotations

import json
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import gui_art as A  # noqa: E402

with open(os.path.join(ROOT, "data", "game_data.json"), encoding="utf-8") as _fh:
    DATA = json.load(_fh)

try:
    import tkinter as tk
    _ROOT = tk.Tk()
    _ROOT.withdraw()
    _TK_ERROR = None
except Exception as exc:          # no display, or Tk missing
    _ROOT = None
    _TK_ERROR = str(exc)


def tearDownModule():
    if _ROOT is not None:
        try:
            _ROOT.destroy()
        except Exception:
            pass


class NumberFormatTests(unittest.TestCase):
    def test_taka_bn(self):
        cases = {0: "৳০", 5: "৳৫", 50: "৳৫০", 999: "৳৯৯৯", 1500: "৳১,৫০০",
                 150000: "৳১,৫০,০০০", 12345678: "৳১,২৩,৪৫,৬৭৮", -50: "−৳৫০",
                 -150000: "−৳১,৫০,০০০"}
        for value, want in cases.items():
            self.assertEqual(A.taka_bn(value), want, value)

    def test_num_bn(self):
        self.assertEqual(A.num_bn(0), "০")
        self.assertEqual(A.num_bn(1500), "১,৫০০")
        self.assertEqual(A.num_bn(100000), "১,০০,০০০")
        self.assertEqual(A.num_bn(12345678), "১,২৩,৪৫,৬৭৮")
        self.assertEqual(A.num_bn(-7), "−৭")

    def test_theme_tokens(self):
        want = {"ink", "paper", "paper_edge", "felt", "felt_dark", "night", "panel", "panel_hi",
                "text_hi", "text_lo", "gold", "gold_hi", "danger", "gain"}
        self.assertEqual(set(A.THEME), want)
        self.assertEqual(A.SPACE, (4, 8, 12, 16, 24, 32))

    def test_group_color(self):
        groups = DATA["groups"]
        for key in groups:
            col = A.group_color(key, groups)
            self.assertRegex(col, r"^#[0-9A-Fa-f]{6}$")
        self.assertEqual(A.group_color("brown", groups), groups["brown"]["color"])
        self.assertEqual(A.group_color("nope", groups), A.THEME["ink"])

    def test_text_on(self):
        self.assertEqual(A.text_on(A.THEME["paper"]), A.THEME["ink"])
        self.assertEqual(A.text_on(A.THEME["night"]), A.THEME["text_hi"])


@unittest.skipIf(_ROOT is None, "Tk unavailable: %s" % _TK_ERROR)
class DrawingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fonts = A.load_fonts(_ROOT)
        cls.c = tk.Canvas(_ROOT, width=800, height=800)

    def tearDown(self):
        self.c.delete("all")

    def test_load_fonts_idempotent(self):
        f2 = A.load_fonts(_ROOT)
        self.assertIs(f2, self.fonts)
        self.assertTrue(self.fonts.display_family)
        self.assertTrue(self.fonts.ui_family)
        self.assertEqual(self.fonts.display(14), (self.fonts.display_family, 14))
        self.assertEqual(self.fonts.ui(12, bold=True), (self.fonts.ui_family, 12, "bold"))
        if sys.platform == "win32":
            self.assertEqual(self.fonts.display_family, "Tiro Bangla")

    def test_every_motif_in_data_draws(self):
        keys = {t["motif"] for t in DATA["tiles"]}
        self.assertEqual(len(keys), 33)
        self.assertTrue(keys <= set(A.MOTIF_KEYS), keys - set(A.MOTIF_KEYS))
        for key in sorted(keys) + ["token:%d" % i for i in range(6)]:
            for size, col in ((18, A.THEME["ink"]), (64, A.THEME["gold"])):
                ids = A.draw_motif(self.c, key, 50, 50, size, col, tags=("m",))
                self.assertGreaterEqual(len(ids), 1, key)
                self.assertLess(len(ids), 40, key)

    def test_unknown_motif_falls_back(self):
        ids = A.draw_motif(self.c, "no_such_motif", 50, 50, 32, A.THEME["ink"])
        self.assertGreaterEqual(len(ids), 1)

    def test_tags_applied(self):
        ids = A.draw_motif(self.c, "shapla", 50, 50, 32, A.THEME["ink"], tags=("t1", "t2"))
        for i in ids:
            self.assertIn("t1", self.c.gettags(i))

    def test_every_tile_draws_deed_front_and_back(self):
        for tile in DATA["tiles"]:
            ids = A.draw_deed_card(self.c, tile, DATA["groups"], 10, 10, 200, self.fonts,
                                   rules=DATA["rules"])
            self.assertGreater(len(ids), 3, tile["id"])
            ids = A.draw_deed_card(self.c, tile, DATA["groups"], 10, 10, 200, self.fonts,
                                   mortgaged=True, houses=0, owner_name="রহিম")
            self.assertGreater(len(ids), 3, tile["id"])
            self.c.delete("all")

    def test_deed_with_houses_and_owner(self):
        tile = DATA["tiles"][39]
        for h in range(6):
            ids = A.draw_deed_card(self.c, tile, DATA["groups"], 0, 0, 180, self.fonts, houses=h,
                                   owner_name="শিলা")
            self.assertTrue(ids)

    def test_every_card_draws_a_face(self):
        for deck in ("chance", "community"):
            A.draw_card_back(self.c, deck, 0, 0, 150, 210, self.fonts)
            for card in DATA["cards"][deck]:
                ids = A.draw_card_face(self.c, deck, card, 50, 50, 180, 250, self.fonts,
                                       tags=("face",))
                self.assertGreater(len(ids), 3, card["id"])
                x1, y1, x2, y2 = self.c.bbox("face")   # text must stay on the card
                self.assertGreaterEqual(x1, 47, card["id"])
                self.assertGreaterEqual(y1, 47, card["id"])
                self.assertLessEqual(x2, 50 + 180 + 6, card["id"])
                self.assertLessEqual(y2, 50 + 250 + 7, card["id"])
                self.c.delete("face")
            self.c.delete("all")

    def test_all_denominations_draw(self):
        notes = [n["note"] for n in DATA["money_notes"]]
        self.assertEqual(sorted(notes), [1, 5, 10, 20, 50, 100, 500])
        for v in notes:
            for w in (90, 240):
                self.assertTrue(A.draw_banknote(self.c, v, 0, 0, w, self.fonts))

    def test_pieces(self):
        for i in range(6):
            self.assertTrue(A.draw_token(self.c, i, 30, 30, 14))
        self.assertTrue(A.draw_token(self.c, 0, 30, 30, 14, color=A.THEME["gold"]))
        for v in range(1, 7):
            self.assertTrue(A.draw_dice(self.c, 40, 40, 48, v))
        self.assertTrue(A.draw_house(self.c, 0, 0, 16))
        self.assertTrue(A.draw_hotel(self.c, 0, 0, 16))
        self.assertTrue(A.draw_stamp(self.c, "বন্ধক", 60, 60, 40, 15, A.THEME["danger"],
                                     self.fonts))
        self.assertTrue(A.nakshi_border(self.c, 0, 0, 150, 210, A.THEME["gold"]))
        self.assertIsInstance(A.rounded_rect(self.c, 0, 0, 50, 30, 6, fill=A.THEME["paper"]), int)

    def test_board_motifs_under_50ms(self):
        tiles = DATA["tiles"]
        A.draw_motif(self.c, "shapla", 0, 0, 30, A.THEME["ink"])          # warm-up
        self.c.delete("all")
        best = None
        for _ in range(3):
            t0 = time.perf_counter()
            for i, t in enumerate(tiles):
                size = 56 if i % 10 == 0 else 30
                A.draw_motif(self.c, t["motif"], 20 + (i % 10) * 60, 20 + (i // 10) * 60, size,
                             A.THEME["ink"], tags=("board",))
            ms = (time.perf_counter() - t0) * 1000
            best = ms if best is None else min(best, ms)
            self.c.delete("all")
        print("\n    40 board motifs: %.1f ms" % best)
        self.assertLess(best, 50.0)


if __name__ == "__main__":
    unittest.main()
