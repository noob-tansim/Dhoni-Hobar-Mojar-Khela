"""Client-side decision and layout checks. No active network connection required."""
import unittest
from array import array
from unittest.mock import Mock

import client_gui as gui
from common import load_game_data
from board_view import View, SquareView, WIDTHS, CLOSE


class InterfaceTest(unittest.TestCase):
    def setUp(self):
        self.win = gui.GameWindow.__new__(gui.GameWindow)
        self.win.board = load_game_data()
        self.win.my_id = 1
        self.win.spectator = False
        self.state = self.win.state = {
            "current": 1, "state": "playing", "phase": "act",
            "players": [{"id": 1, "cash": 500, "bankrupt": False}],
            "tiles": {"1": {"owner": 1}, "3": {"owner": 1}},
            "bank": {"houses": 32, "hotels": 12},
        }

    def test_build_and_sell_are_even(self):
        self.assertTrue(self.win.tile_actions(1)["BUILD"])
        self.state["tiles"]["1"]["houses"] = 1
        self.assertFalse(self.win.tile_actions(1)["BUILD"])
        self.assertTrue(self.win.tile_actions(3)["BUILD"])
        self.assertFalse(self.win.tile_actions(3)["MORTGAGE"])
        self.state["tiles"]["3"]["houses"] = 2
        self.assertFalse(self.win.tile_actions(1)["SELL_HOUSE"])

    def test_bank_balance_and_group_limit_construction(self):
        self.state["bank"]["houses"] = 0
        self.assertFalse(self.win.tile_actions(1)["BUILD"])
        self.state["bank"]["houses"] = 4
        self.state["tiles"]["3"]["mortgaged"] = True
        self.assertFalse(self.win.tile_actions(1)["BUILD"])
        self.state["players"][0]["cash"] = 32
        self.assertFalse(self.win.tile_actions(3)["UNMORTGAGE"])
        self.state["players"][0]["cash"] = 33
        self.assertTrue(self.win.tile_actions(3)["UNMORTGAGE"])
        del self.state["tiles"]["3"]
        self.assertFalse(self.win.tile_actions(1)["BUILD"])

    def test_amounts_and_bad_pastes(self):
        self.assertEqual(gui.parse_amount("৳১,৩৬০"), 1360)
        for bad in ("²", "1"*5000, "-20", "3.2", ""):
            self.assertIsNone(gui.parse_amount(bad))

    def test_pieces_fit_each_square_and_expand_when_alone(self):
        for view_type in (SquareView, View):
            for width in (*WIDTHS, CLOSE):
                self.check_positions(view_type(width, 360, 360))

    def check_positions(self, view):
        width = view.width
        self.assertIsNone(view.hit(360, 360))
        for tile in range(40):
            self.assertEqual(view.hit(*view.point(tile)), tile)
            for count in range(1, 7):
                centers = view.occupants(tile, count)
                self.assertEqual(len(centers), count)
                for i, (x, y) in enumerate(centers):
                    self.assertEqual(view.hit(x, y), tile)
                    for xx, yy in centers[:i]:
                        self.assertGreater((x - xx) ** 2 + (y - yy) ** 2, (0.015 * width) ** 2)

    def test_shared_tile_patterns_are_centered_before_projection(self):
        view = SquareView(1000, 500, 500)
        for tile in range(40):
            x, y = view.point(tile)
            self.assertEqual(view.occupants(tile, 1), [(x, y)])
            a, b, c, d = view.occupants(tile, 4)
            self.assertEqual(view.occupants(tile, 2), [a, b])
            self.assertEqual(view.occupants(tile, 3), [a, b, c])
            self.assertEqual(c, (b[0], a[1]))
            self.assertEqual(d, (a[0], b[1]))
            for p, q in ((a, b), (c, d)):
                self.assertAlmostEqual((p[0] + q[0]) / 2, x)
                self.assertAlmostEqual((p[1] + q[1]) / 2, y)
                self.assertNotEqual(p[0], q[0])
                self.assertNotEqual(p[1], q[1])

    def test_guide_uses_room_rules(self):
        text = str(gui.guide_pages({"auction_enabled": False, "trade_enabled": False,
                                   "starting_cash": 1200, "jail_bail": 65}, 8))
        for expected in (gui.taka(1200), gui.taka(65), "৮ রাউন্ড", "ব্যাংকের কাছেই"):
            self.assertIn(expected, text)
        self.assertNotIn("লেনদেন", text)
        self.assertIn("দেউলিয়া", str(gui.guide_pages({}, 0)))

    def test_audio_clips_match_mixer_format(self):
        for notes in gui.Sound.TUNES.values():
            pcm = gui.Sound._clip(notes)
            self.assertEqual((pcm.typecode, pcm.itemsize), ("h", 2))
            self.assertLess(len(pcm) / gui.RATE, .5)
            self.assertEqual((pcm[0], pcm[-1]), (0, 0))
            self.assertTrue(0 < max(map(abs, pcm)) < 5000)

    def test_muting_clears_waiting_effects_and_rapid_events_do_not_stack(self):
        audio = gui.Music(Mock())
        audio.driver = Mock()
        audio.device = Mock()  # Hold the queue without a playback thread.
        sound = gui.Sound(audio)
        sound.play("dice")
        sound.play("money")
        self.assertEqual(audio.mixer.pending, sound._clip(sound.TUNES["money"]))
        audio.mixer.render(10)
        sound.play("money")
        self.assertIsNone(audio.mixer.pending)
        sound.play("turn")
        sound.set_enabled(False)
        sound.play("won")
        self.assertEqual(audio.mixer.render(10), array("h", [0]) * 10)
        sound.set_enabled(True)
        sound.play("won")
        self.assertEqual(audio.mixer.pending, sound._clip(sound.TUNES["won"]))

    def test_auction_has_one_cue_and_other_players_purchases_stay_quiet(self):
        for attr in ("sfx", "add_event", "_start_animation", "toast"):
            setattr(self.win, attr, Mock())
        self.win.on_events([{"kind": "buy", "pid": 2}, {"kind": "auction_start"}])
        self.win.sfx.assert_called_once_with("notify")
