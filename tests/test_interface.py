"""Client-side decision and layout checks. No active network connection required."""
import unittest
from array import array
from collections import deque
from unittest.mock import Mock, call, patch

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

    def movement_window(self):
        """Run the event queue without starting Tk's animation clock."""
        w = self.win
        for attr in ("root", "canvas", "sfx", "fly_money", "toast", "add_event", "hide_details",
                     "_camera_view", "_place_tokens", "request_render"):
            setattr(w, attr, Mock())
        w.table = Mock(mode="square", close=False)
        w.tok_xy = {1: (0, 0)}
        w.anim_queue, w.anim_pos, w._keys, w._landing_events = [], {}, {}, []
        w._turning = w.camera = w._skipping = w._expect_companion = False
        w._backlog, w._jobs, w.alive, w.log = deque(), {}, True, Mock()
        w._anim_job = w._tumble_job = w._tumble_faces = None
        w.practice_room = w.turn_window = None
        return w

    def test_salary_and_tax_wait_for_landing_and_settle_once(self):
        w = self.movement_window()
        w.on_events([{"kind": "move", "pid": 1, "frm": 39, "to": 4},
                     {"kind": "collect", "to": 1, "amount": 200, "en": "Salary"},
                     {"kind": "pay", "frm": 1, "amount": 150, "en": "Tax"}])
        w.state = dict(self.state, players=[{"id": 1, "cash": 550}])
        self.assertEqual(w._before_move["players"][0]["cash"], 500)
        w.fly_money.assert_not_called()
        w.toast.assert_not_called()
        w.sfx.assert_not_called()
        self.assertEqual(w.add_event.call_count, 1)
        w._return_to_board()
        w._finish_animation()
        self.assertIsNone(w._before_move)
        self.assertEqual(w.fly_money.call_args_list, [call(None, 1, 200), call(1, None, 150)])
        w.sfx.assert_called_once_with("money")
        self.assertEqual(w.add_event.call_count, 3)

    @patch("client_gui.card_draw.Draw")
    def test_movement_card_does_not_pay_rent_on_reveal(self, draw):
        w = self.movement_window()
        w.on_events([{"kind": "card", "deck": "chance", "pid": 1},
                     {"kind": "move", "pid": 1, "frm": 7, "to": 15},
                     {"kind": "pay", "frm": 1, "to": 2, "amount": 50, "en": "Rent"}])
        w._anim_next_square()
        draw.return_value.frame.assert_called_once()
        w.fly_money.assert_not_called()
        w.toast.assert_not_called()
        self.assertIs(w._before_move, self.state)
        w._finish_animation()
        w.fly_money.assert_called_once_with(1, 2, 50)
        w.toast.assert_called_once_with("Rent", "bad")

    def test_clawback_waits_for_landing_and_warns_only_the_player_who_repays(self):
        claw = {"kind": "clawback", "frm": 1, "pid": 2, "amount": 6, "en": "Repaid"}
        w = self.movement_window()
        w.on_events([{"kind": "move", "pid": 1, "frm": 0, "to": 2}, claw])
        w.fly_money.assert_not_called()
        w._finish_animation()
        w.fly_money.assert_called_once_with(1, None, 6)
        w.toast.assert_called_once_with("Repaid", "bad")
        w = self.movement_window()
        w.on_events([dict(claw, frm=2, pid=1)])
        w.fly_money.assert_called_once_with(2, None, 6)
        w.toast.assert_not_called()

    # DH-03 and DH-21: later messages wait for the running animation
    WALK = [{"kind": "dice", "dice": [1, 3]}, {"kind": "move", "pid": 2, "frm": 0, "to": 4},
            {"kind": "pay", "frm": 2, "amount": 200, "en": "Tax"}]

    def walking_window(self):
        """Player 2 is on the way to the tax square. Its own STATE has already arrived."""
        w = self.movement_window()
        w.tok_xy = {1: (0, 0), 2: (0, 0)}
        self.shown = []

        def on_state(d, received=None):
            if d.get("auction") or d["state"] != "playing":
                w._finish_animation()
            w._expect_companion, w.state = False, d
            self.shown.append((d["name"], received))
        w.on_state = on_state
        w.state = self.snap("start")
        w._start_tumble = lambda dice: setattr(w, "_tumble_faces", dice)
        w._receive("EVENT", {"events": self.WALK})
        w._receive("STATE", self.snap("walk"))
        self.assertTrue(w.animating())
        return w

    def snap(self, name, **kw):
        return {**self.state, "name": name, "current": 2, **kw}

    def names(self):
        return [name for name, _ in self.shown]

    def logged(self, w):
        return [c.args[0] for c in w.add_event.call_args_list if c.args[0]]

    def test_spectators_joining_and_leaving_do_not_disturb_a_walk(self):
        w = self.walking_window()
        for text in ("join", "leave"):
            w._receive("EVENT", {"events": [{"kind": "spectator", "en": text}]})
            w._receive("STATE", self.snap(text))
        self.assertTrue(w.animating())
        self.assertEqual(len(w._landing_events), 1)          # the tax is still waiting for the landing
        w.fly_money.assert_not_called()
        self.assertEqual(self.names(), ["walk"])
        w._finish_animation()                                # what the last landing frame does
        w.fly_money.assert_called_once_with(2, None, 200)
        w._drain()
        self.assertEqual(self.names(), ["walk", "join", "leave"])
        self.assertEqual(self.logged(w), ["Tax", "join", "leave"])
        w.fly_money.assert_called_once()

    def test_the_next_roll_waits_for_the_current_one(self):
        w = self.walking_window()
        w._receive("EVENT", {"events": [{"kind": "buy", "pid": 2, "en": "bought"}]})
        w._receive("STATE", self.snap("bought"))
        w._receive("EVENT", {"events": self.WALK})
        w._receive("STATE", self.snap("second walk"))
        w._receive("EVENT", {"events": [{"kind": "turn", "pid": 3, "en": "next"}]})
        w._receive("STATE", self.snap("next"))
        self.assertEqual(self.names(), ["walk"])
        self.assertEqual(w._pace(), 2.0)                     # one roll is waiting
        w._finish_animation()
        w._drain()
        self.assertTrue(w.animating())
        self.assertEqual(self.names(), ["walk", "bought", "second walk"])
        self.assertEqual(w._pace(), 1.0)
        w._finish_animation()
        w._drain()
        self.assertEqual(self.names()[-1], "next")
        self.assertFalse(w._backlog)

    def test_auctions_and_results_skip_to_the_live_state(self):
        for last in ({"auction": {"tile": 5}}, {"state": "over"}):
            w = self.walking_window()
            w._receive("EVENT", {"events": self.WALK})
            w._receive("STATE", self.snap("second walk"))
            w._receive("EVENT", {"events": [{"kind": "info", "en": "urgent"}]})
            w._receive("STATE", self.snap("urgent", **last))
            self.assertFalse(w.animating())
            self.assertFalse(w._backlog or w._skipping)
            self.assertEqual(self.names(), ["walk", "second walk", "urgent"])
            self.assertEqual(self.logged(w), ["Tax", "Tax", "urgent"])
            self.assertEqual(w.fly_money.call_count, 2)      # each payment settled once

    def test_own_turn_speeds_up_the_display_and_never_waits_long(self):
        w = self.walking_window()
        w._receive("STATE", self.snap("mine", current=1, turn_seconds_left=20))
        arrived = w._backlog[0][0]
        self.assertEqual(w._pace(), gui.MAX_PACE)
        with patch("client_gui.time.monotonic", return_value=arrived + 4.9):
            w._check_backlog()
            self.assertTrue(w.animating())
        with patch("client_gui.time.monotonic", return_value=arrived + 5.1):    # a quarter of the turn
            w._check_backlog()
        self.assertFalse(w.animating())
        self.assertEqual(self.shown[-1], ("mine", arrived))

    def test_long_backlog_is_skipped(self):
        w = self.walking_window()
        for k in range(5):
            w._receive("EVENT", {"events": self.WALK})
            w._receive("STATE", self.snap(f"walk {k}"))
        self.assertEqual(w._pace(), gui.MAX_PACE)
        with patch("client_gui.time.monotonic", return_value=w._backlog[0][0] + gui.MAX_BEHIND_S + 1):
            w._check_backlog()
        self.assertEqual(self.names()[-1], "walk 4")
        self.assertFalse(w.animating() or w._backlog)

    def test_a_bad_message_does_not_block_the_queue(self):
        w = self.walking_window()
        w._receive("EVENT", {"events": [None]})
        w._receive("STATE", self.snap("after"))
        w._finish_animation()
        w._drain()
        w.log.exception.assert_called_once()
        self.assertEqual(self.names()[-1], "after")

    def test_countdowns_run_from_the_arrival_of_a_snapshot(self):
        w = self.movement_window()
        w.new_arrival = w.waiting_for_bots = False
        w.guide = w.trade_dialog = w.deed_popup = None
        w.on_state({**self.state, "turn_seconds_left": 30}, 100.0)
        self.assertEqual(w.deadline, 130.0)

    # DH-22: a double-click on the primary button sends one command
    def primary_window(self):
        w = self.movement_window()
        w.sent, w.now = [], 100.0
        w.net = Mock(connected=True)
        w.send_cmd = lambda cmd, data=None: w.sent.append(cmd)
        w.primary, w.secondary, w.action_bar, w.spect_banner = (Mock(accent=gui.GOLD) for _ in range(4))
        w.buttons = {k: Mock(accent=gui.GOLD) for k in ("deed", "assets", "decline", "bail", "card", "trade", "bankrupt")}
        w.canvas.find_withtag.return_value = ()
        w._show_prompt, w.can_propose_trade, w.select_tab = Mock(), Mock(return_value=False), Mock()
        w._forget_click()
        w._primary_key, w._primary_shown, w._primary_click = None, 0.0, 0.0
        clock = patch("client_gui.time.monotonic", side_effect=lambda: w.now)
        clock.start()
        self.addCleanup(clock.stop)
        return w

    def show(self, w, phase, roll_no, **kw):
        w.state = {**self.state, "phase": phase, "roll_no": roll_no, "pending_buy": 3, **kw}
        w.refresh_actions()

    def test_double_click_on_buy_does_not_end_the_turn_or_roll(self):
        for after in ("act", "roll"):                        # "roll" follows doubles
            w = self.primary_window()
            self.show(w, "buy", 5)
            w.on_primary()
            w.now += .05
            self.show(w, after, 5)                           # the reply swaps the action under the cursor
            w.now += .12
            w.on_primary()
            self.assertEqual(w.sent, ["BUY"])
            w.now += 1
            w.on_primary()                                   # a deliberate click still works
            self.assertEqual(w.sent, ["BUY", {"act": "END_TURN", "roll": "ROLL"}[after]])

    def test_clicks_before_the_reply_send_one_command(self):
        w = self.primary_window()
        self.show(w, "roll", 5)
        w.on_primary()
        for _ in range(3):
            w.now += .3
            self.show(w, "roll", 5)                          # e.g. a spectator joined: still the same action
            w.on_primary()
        self.assertEqual(w.sent, ["ROLL"])
        w._forget_click()                                    # the server refused it, or we reconnected
        w.now += .3
        w.on_primary()
        self.assertEqual(w.sent, ["ROLL", "ROLL"])

    def test_lost_reply_does_not_lock_the_button(self):
        w = self.primary_window()
        self.show(w, "roll", 5)
        w.on_primary()
        w.now += gui.REPLY_WAIT_S + .1
        w.on_primary()
        self.assertEqual(w.sent, ["ROLL", "ROLL"])

    def test_first_click_of_a_turn_is_immediate_and_offline_clicks_do_not_lock(self):
        w = self.primary_window()
        self.show(w, "roll", 5)
        w.net.connected = False
        w.on_primary()                                       # send_cmd() only shows a notice
        w.net.connected = True
        w.now += .6
        w.on_primary()
        self.assertEqual(w.sent, ["ROLL", "ROLL"])
        self.show(w, "debt", 6, players=[{"id": 1, "cash": -50, "bankrupt": False}])
        w.now += 2
        w.on_primary()
        w.now += 2
        w.on_primary()                                       # opening the assets sends nothing to wait for
        self.assertEqual(w.select_tab.call_count, 2)

    def test_error_reply_releases_the_button(self):
        w = self.primary_window()
        self.show(w, "roll", 5)
        w.now += .6
        w.on_primary()
        w.on_message({"type": "ERROR", "data": {"code": "STALE_PLAY", "en": "The turn changed"}})
        w.on_primary()
        self.assertEqual(w.sent, ["ROLL", "ROLL"])

    def test_standalone_payment_has_no_delay(self):
        w = self.movement_window()
        w.on_events([{"kind": "pay", "frm": 1, "amount": 50}])
        w.fly_money.assert_called_once_with(1, None, 50)
        self.assertFalse(w.animating())
