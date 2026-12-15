"""
Tests for the console client: trade-command parsing and the PURE bot functions.
No network is used: every state is a hand-made v2 snapshot (PLAN.md §4.2 + §4.4).

    python -m unittest tests.test_console -v
"""
import argparse
import copy
import logging
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import client_console as cc  # noqa: E402
from client_console import (CommandError, bot_decide, bot_observe, bot_reply,  # noqa: E402
                            new_bot_memory, parse_amount, parse_trade_args)
from common import load_game_data  # noqa: E402

DATA = load_game_data()
BOARD = {"tiles": DATA["tiles"], "groups": DATA["groups"], "rules": dict(DATA["rules"]),
         "tokens": DATA["tokens"], "meta": DATA["meta"]}
STAT_KEYS = ["rent_paid", "rent_received", "properties_bought", "auctions_won", "trades_done",
             "jail_visits", "passed_go", "cards_drawn", "taxes_paid"]
ME = 1


def player(pid, name, cash=1500, **kw):
    p = {"id": pid, "name": name, "token": pid - 1, "cash": cash, "pos": 0, "in_jail": False,
         "jail_turns": 0, "jail_cards": 0, "bankrupt": False, "connected": True, "net_worth": cash}
    p.update(kw)
    return p


def make_state(version=10, phase="act", current=ME, cash=1500, tiles=None, auction=None, trade=None,
               players=None, **extra):
    """A v2 STATE message body: engine snapshot + server-added fields."""
    s = {
        "state": "playing", "phase": phase, "round": 3, "current": current,
        "pending_buy": None, "last_dice": [3, 4], "extra_roll": False, "winner": None,
        "players": players or [player(1, "Bot1", cash), player(2, "Bot2"), player(3, "Bot3")],
        "tiles": {str(t): dict(v) for t, v in (tiles or {}).items()},
        "auction": auction, "trade": trade,
        "bank": {"houses": 32, "hotels": 12},
        "stats": {"players": {str(i): {k: 0 for k in STAT_KEYS} for i in (1, 2, 3)}, "landings": [0] * 40},
        "host_id": 1, "version": version, "turn_seconds_left": 20,
        "auction_seconds_left": 3 if auction else None,
        "dice_commit": "ab" * 32, "spectators": 0, "locked": False,
    }
    s.update(extra)
    return s


def own(pid, houses=0, mortgaged=False):
    return {"owner": pid, "houses": houses, "mortgaged": mortgaged}


def auction(tile=39, high_bid=0, high_bidder=None, min_next=10, participants=(1, 2, 3), passed=()):
    return {"tile": tile, "high_bid": high_bid, "high_bidder": high_bidder, "min_next": min_next,
            "participants": list(participants), "passed": list(passed)}


def trade(frm=2, to=ME, give_tiles=(), give_cash=0, want_tiles=(), want_cash=0, tid=4):
    return {"id": tid, "from": frm, "to": to, "give_tiles": list(give_tiles), "give_cash": give_cash,
            "want_tiles": list(want_tiles), "want_cash": want_cash}


class FixedRng:
    """rng stub: uniform() returns a fixed fraction of the way from a to b; counts the calls."""

    def __init__(self, *values):
        self.values = list(values) or [1.0]
        self.calls = 0

    def uniform(self, a, b):
        v = self.values[min(self.calls, len(self.values) - 1)]
        self.calls += 1
        return v


def decide(state, memory, rng=None, my_id=ME):
    return bot_decide(state, BOARD, my_id, rng or FixedRng(1.0), memory)


def ok(memory, cmd):
    bot_reply(memory, "OK", {"cmd": cmd})


def err(memory, cmd, code="X"):
    bot_reply(memory, "ERROR", {"cmd": cmd, "code": code})


# =============================================================================
class TestTradeParsing(unittest.TestCase):
    def test_full_command(self):
        self.assertEqual(parse_trade_args("2 give=1,3 gcash=100 want=6 wcash=0"),
                         {"to": 2, "give_tiles": [1, 3], "give_cash": 100, "want_tiles": [6], "want_cash": 0})

    def test_minimal_and_any_order(self):
        self.assertEqual(parse_trade_args("3 wcash=50"),
                         {"to": 3, "give_tiles": [], "give_cash": 0, "want_tiles": [], "want_cash": 50})
        self.assertEqual(parse_trade_args("#2 WANT=6 give=1"),
                         {"to": 2, "give_tiles": [1], "give_cash": 0, "want_tiles": [6], "want_cash": 0})

    def test_bangla_digits_and_empty_list(self):
        self.assertEqual(parse_trade_args("২ give= want=৬,৮ gcash=১২০"),
                         {"to": 2, "give_tiles": [], "give_cash": 120, "want_tiles": [6, 8], "want_cash": 0})

    def test_invalid_inputs(self):
        bad = ["", "abc want=6", "2", "2 give=", "2 gcash=0 wcash=0", "2 give=1,x", "2 give=40",
               "2 give=-1", "2 give=1,1", "2 gcash=-5", "2 gcash=abc", "2 gcash=1.5", "2 foo=1",
               "2 give", "2 want=6 want=8", "2 give=6 want=6", "2 give=1;3"]
        for text in bad:
            with self.subTest(text=text):
                with self.assertRaises(CommandError) as ctx:
                    parse_trade_args(text)
                self.assertTrue(ctx.exception.bn and ctx.exception.en)

    def test_cannot_trade_with_self(self):
        with self.assertRaises(CommandError):
            parse_trade_args("1 want=6", my_id=1)
        self.assertEqual(parse_trade_args("1 want=6", my_id=2)["to"], 1)

    def test_parse_amount(self):
        self.assertEqual(parse_amount("120"), 120)
        self.assertEqual(parse_amount(" ১২০ "), 120)
        for text in ("", "-5", "12a", "1.5", "²"):
            with self.assertRaises(CommandError):
                parse_amount(text)


# =============================================================================
class TestBotAuction(unittest.TestCase):
    def test_bids_min_next_when_not_high_bidder_even_off_turn(self):
        s = make_state(phase="auction", current=2, auction=auction(39, 100, 2, 110))
        self.assertEqual(decide(s, {}, FixedRng(1.0)), ("BID", {"amount": 110}))

    def test_first_bid_of_auction(self):
        s = make_state(phase="auction", current=2, auction=auction(39, 0, None, 10))
        self.assertEqual(decide(s, {}, FixedRng(0.8)), ("BID", {"amount": 10}))

    def test_passes_when_min_next_above_valuation(self):
        # Lama Bazar costs 60; valuation 60 * 0.8 = 48 < 50
        s = make_state(phase="auction", current=2, auction=auction(1, 40, 2, 50))
        self.assertEqual(decide(s, {}, FixedRng(0.8)), ("PASS_AUCTION", None))

    def test_never_outbids_itself(self):
        s = make_state(phase="auction", current=2, auction=auction(39, 100, ME, 110))
        self.assertIsNone(decide(s, {}))

    def test_keeps_cash_reserve(self):
        s = make_state(phase="auction", current=2, cash=150, auction=auction(39, 50, 2, 60))
        self.assertEqual(decide(s, {}), ("PASS_AUCTION", None))       # 150 - 60 < 100
        s = make_state(phase="auction", current=2, cash=160, auction=auction(39, 50, 2, 60))
        self.assertEqual(decide(s, {}), ("BID", {"amount": 60}))       # 160 - 60 = 100 is fine

    def test_not_participant_or_passed(self):
        s = make_state(phase="auction", current=2, auction=auction(39, 0, None, 10, participants=(2, 3)))
        self.assertIsNone(decide(s, {}))
        s = make_state(phase="auction", current=2, auction=auction(39, 0, None, 10, passed=(ME,)))
        self.assertIsNone(decide(s, {}))

    def test_valuation_fixed_once_per_auction(self):
        rng, mem = FixedRng(0.9, 1.25), {}
        price = BOARD["tiles"][39]["price"]                              # 400 -> valuation 360
        s = make_state(version=10, phase="auction", current=2, auction=auction(39, 0, None, 10))
        self.assertEqual(decide(s, mem, rng), ("BID", {"amount": 10}))
        ok(mem, "BID")
        val = mem["auction"]["valuation"]
        self.assertEqual(val, int(price * 0.9))
        for v, (hb, mn) in enumerate([(350, 360), (355, 365)], start=11):
            s = make_state(version=v, phase="auction", current=2, auction=auction(39, hb, 2, mn))
            got = decide(s, mem, rng)
            self.assertEqual(got, ("BID", {"amount": 360}) if mn <= val else ("PASS_AUCTION", None))
            ok(mem, got[0])
            self.assertEqual(mem["auction"]["valuation"], val)
        self.assertEqual(rng.calls, 1)
        # the auction ends; a NEW auction gets a new valuation
        decide(make_state(version=13, phase="act", current=2), mem, rng)
        self.assertIsNone(mem["auction"])
        s = make_state(version=14, phase="auction", current=3, auction=auction(37, 0, None, 10))
        self.assertEqual(decide(s, mem, rng), ("BID", {"amount": 10}))
        self.assertEqual(rng.calls, 2)
        self.assertEqual(mem["auction"]["valuation"], int(BOARD["tiles"][37]["price"] * 1.25))

    def test_valuation_range_with_real_rng(self):
        rng = random.Random(7)
        for i in range(300):
            mem = {}
            s = make_state(version=i, phase="auction", current=2, auction=auction(39, 0, None, 10))
            decide(s, mem, rng)
            self.assertTrue(320 <= mem["auction"]["valuation"] <= 500)

    def test_bid_error_falls_back_to_pass_once(self):
        mem = {}
        s = make_state(phase="auction", current=2, auction=auction(39, 100, 2, 110))
        self.assertEqual(decide(s, mem)[0], "BID")
        err(mem, "BID", "BID_TOO_LOW")
        self.assertEqual(decide(s, mem), ("PASS_AUCTION", None))
        err(mem, "PASS_AUCTION")
        self.assertIsNone(decide(s, mem))


# =============================================================================
class TestBotTradeReply(unittest.TestCase):
    def test_accept_at_exactly_110_percent(self):
        # we give Ambarkhana (100), we get 110 cash -> 110 >= 1.1 * 100
        s = make_state(current=2, tiles={6: own(ME)}, trade=trade(give_cash=110, want_tiles=[6]))
        self.assertEqual(decide(s, {}), ("TRADE_ACCEPT", None))

    def test_reject_just_below_threshold(self):
        s = make_state(current=2, tiles={6: own(ME)}, trade=trade(give_cash=109, want_tiles=[6]))
        self.assertEqual(decide(s, {}), ("TRADE_REJECT", None))

    def test_mortgaged_tile_counts_half(self):
        tiles = {6: own(ME, mortgaged=True)}
        s = make_state(current=2, tiles=tiles, trade=trade(give_cash=55, want_tiles=[6]))
        self.assertEqual(decide(s, {}), ("TRADE_ACCEPT", None))          # 55 >= 1.1 * 50
        s = make_state(current=2, tiles=tiles, trade=trade(give_cash=54, want_tiles=[6]))
        self.assertEqual(decide(s, {}), ("TRADE_REJECT", None))
        # receiving a mortgaged square: Gulshan 400 counts 200
        tiles = {39: own(2, mortgaged=True)}
        s = make_state(current=2, tiles=tiles, trade=trade(give_tiles=[39], want_cash=190))
        self.assertEqual(decide(s, {}), ("TRADE_REJECT", None))          # 200 < 209
        s = make_state(current=2, tiles=tiles, trade=trade(give_tiles=[39], want_cash=180))
        self.assertEqual(decide(s, {}), ("TRADE_ACCEPT", None))          # 200 >= 198

    def test_tiles_and_cash_both_sides(self):
        tiles = {39: own(2), 1: own(ME)}
        s = make_state(current=2, tiles=tiles,
                       trade=trade(give_tiles=[39], give_cash=10, want_tiles=[1], want_cash=300))
        self.assertEqual(decide(s, {}), ("TRADE_ACCEPT", None))          # 410 >= 1.1 * 360 = 396

    def test_only_the_target_answers(self):
        s = make_state(current=2, phase="roll", trade=trade(to=3, give_cash=500, want_tiles=[6]))
        self.assertIsNone(decide(s, {}))

    def test_accept_error_falls_back_to_reject(self):
        mem = {}
        s = make_state(current=2, tiles={6: own(ME)}, trade=trade(give_cash=200, want_tiles=[6]))
        self.assertEqual(decide(s, mem)[0], "TRADE_ACCEPT")
        err(mem, "TRADE_ACCEPT", "NO_MONEY")
        self.assertEqual(decide(s, mem), ("TRADE_REJECT", None))


# =============================================================================
class TestBotTradeProposal(unittest.TestCase):
    SKY = {6: own(ME), 8: own(ME), 9: own(2)}                 # Bandar Bazar (120) is missing

    def test_proposes_for_missing_tile(self):
        s = make_state(cash=1000, tiles=self.SKY)
        self.assertEqual(decide(s, {}), ("TRADE_OFFER", {"to": 2, "give_tiles": [], "give_cash": 180,
                                                         "want_tiles": [9], "want_cash": 0}))

    def test_offer_limited_by_cash(self):
        s = make_state(cash=330, tiles=self.SKY)
        self.assertEqual(decide(s, {})[1]["give_cash"], 130)              # min(180, 330-200)
        s = make_state(cash=310, tiles=self.SKY)                          # 110 < price 120
        self.assertEqual(decide(s, {}), ("END_TURN", None))

    def test_no_proposal_when_group_has_buildings(self):
        tiles = dict(self.SKY)
        tiles[9] = own(2, houses=1)
        self.assertEqual(decide(make_state(cash=1000, tiles=tiles), {}), ("END_TURN", None))

    def test_no_proposal_when_not_my_turn(self):
        self.assertIsNone(decide(make_state(cash=1000, current=2, tiles=self.SKY), {}))

    def test_no_proposal_for_unowned_or_bankrupt_owner(self):
        tiles = {6: own(ME), 8: own(ME)}
        self.assertEqual(decide(make_state(cash=1000, tiles=tiles), {}), ("END_TURN", None))
        players = [player(1, "Bot1", 1000), player(2, "Bot2", 0, bankrupt=True), player(3, "Bot3")]
        self.assertEqual(decide(make_state(cash=1000, tiles=self.SKY, players=players), {}), ("END_TURN", None))

    def test_no_proposal_when_trades_disabled_or_trade_open(self):
        board = copy.deepcopy(BOARD)
        board["rules"]["trade_enabled"] = False
        s = make_state(cash=1000, tiles=self.SKY)
        self.assertEqual(bot_decide(s, board, ME, FixedRng(), {}), ("END_TURN", None))
        s = make_state(cash=1000, tiles=self.SKY, trade=trade(frm=3, to=2, give_cash=10))
        self.assertEqual(decide(s, {}), ("END_TURN", None))

    def test_at_most_one_proposal_per_turn(self):
        mem = {}
        self.assertEqual(decide(make_state(version=10, cash=1000, tiles=self.SKY), mem)[0], "TRADE_OFFER")
        ok(mem, "TRADE_OFFER")
        # rejected -> trade gone; same turn: no second offer, just end the turn
        self.assertEqual(decide(make_state(version=12, cash=1000, tiles=self.SKY), mem), ("END_TURN", None))
        ok(mem, "END_TURN")
        # next turn (next round) it may propose again
        s = make_state(version=20, cash=1000, tiles=self.SKY, round=4)
        self.assertEqual(decide(s, mem)[0], "TRADE_OFFER")

    def test_waits_for_answer_then_cancels(self):
        mem = new_bot_memory()
        open_trade = trade(frm=ME, to=2, give_cash=180, want_tiles=[9])
        mem["now"] = 100.0
        self.assertIsNone(decide(make_state(version=11, cash=1000, tiles=self.SKY, trade=open_trade), mem))
        mem["now"] = 100.0 + cc.TRADE_WAIT_S - 1
        self.assertIsNone(decide(make_state(version=12, cash=1000, tiles=self.SKY, trade=open_trade), mem))
        mem["now"] = 100.0 + cc.TRADE_WAIT_S + 0.1
        self.assertEqual(decide(make_state(version=12, cash=1000, tiles=self.SKY, trade=open_trade), mem),
                         ("TRADE_CANCEL", None))

    def test_accepted_trade_lets_bot_build(self):
        tiles = {6: own(ME), 8: own(ME), 9: own(ME)}
        self.assertEqual(decide(make_state(cash=800, tiles=tiles), {}), ("BUILD", {"tile": 6}))


# =============================================================================
class TestBotNoDuplicates(unittest.TestCase):
    def test_same_version_never_twice(self):
        mem = {}
        s = make_state(version=5, phase="roll")
        self.assertEqual(decide(s, mem), ("ROLL", None))
        self.assertIsNone(decide(s, mem))                   # still waiting for the reply
        ok(mem, "ROLL")
        self.assertIsNone(decide(s, mem))                   # OK received, but same version
        self.assertEqual(mem["sent"][5], ["ROLL"])

    def test_waits_for_reply_even_if_newer_state_arrives(self):
        mem = {}
        self.assertEqual(decide(make_state(version=5, phase="roll"), mem)[0], "ROLL")
        bot_observe(mem, make_state(version=6, phase="roll"))
        self.assertIsNone(decide(make_state(version=6, phase="roll"), mem))
        ok(mem, "ROLL")
        # the OK came after v6 was seen: v6 is stale (our own STATE is v7)
        self.assertIsNone(decide(make_state(version=6, phase="roll"), mem))
        self.assertEqual(decide(make_state(version=7, phase="act"), mem), ("END_TURN", None))

    def test_error_fallbacks(self):
        mem = {}
        tiles = {1: own(ME), 3: own(ME)}
        s = make_state(version=8, cash=1000, tiles=tiles)
        self.assertEqual(decide(s, mem), ("BUILD", {"tile": 1}))
        err(mem, "BUILD", "HOUSE_SHORTAGE")
        self.assertEqual(decide(s, mem), ("END_TURN", None))
        err(mem, "END_TURN")
        self.assertIsNone(decide(s, mem))                    # nothing left at this version
        s = make_state(version=9, phase="buy", pending_buy=39)
        self.assertEqual(decide(s, mem), ("BUY", None))
        err(mem, "BUY", "NO_MONEY")
        self.assertEqual(decide(s, mem), ("DECLINE", None))

    def test_reply_matching_by_seq(self):
        mem = {}
        decide(make_state(version=5, phase="roll"), mem)
        mem["awaiting"]["seq"] = 42
        self.assertIsNone(bot_reply(mem, "OK", {"cmd": "BUY"}, ref=7))   # not ours
        self.assertIsNotNone(mem["awaiting"])
        self.assertEqual(bot_reply(mem, "ERROR", {"code": "RATE_LIMIT"}, ref=42), "ROLL")
        self.assertIsNone(mem["awaiting"])

    def test_lost_reply_times_out(self):
        mem = new_bot_memory()
        mem["now"] = 10.0
        decide(make_state(version=5, phase="roll"), mem)
        mem["now"] = 10.0 + cc.AWAIT_TIMEOUT_S + 1
        self.assertIsNone(decide(make_state(version=5, phase="roll"), mem))   # never re-sends at v5
        self.assertEqual(decide(make_state(version=6, phase="roll"), mem), ("ROLL", None))

    def test_server_restart_resets_version_bookkeeping(self):
        mem = {}
        self.assertEqual(decide(make_state(version=500, phase="roll"), mem), ("ROLL", None))
        ok(mem, "ROLL")
        # server crashed and was restarted with --load: versions start again from 1
        bot_observe(mem, make_state(version=1, phase="roll"))
        self.assertEqual(decide(make_state(version=1, phase="roll"), mem), ("ROLL", None))

    def test_auction_bids_each_new_version_only_once(self):
        mem, sent = {}, []
        for v in range(20, 30):
            s = make_state(version=v, phase="auction", current=2, auction=auction(39, v * 2, 2, v * 2 + 10))
            for _ in range(3):                               # several wake-ups per version
                got = decide(s, mem)
                if got:
                    sent.append((v, got[0]))
                    ok(mem, got[0])
        self.assertEqual(sent, [(v, "BID") for v in range(20, 30)])


# =============================================================================
class TestBotDebtAndTurn(unittest.TestCase):
    def test_debt_sells_most_built_square_first(self):
        tiles = {6: own(ME, 2), 8: own(ME, 3), 9: own(ME, 3), 5: own(ME)}
        s = make_state(phase="debt", cash=-50, tiles=tiles)
        self.assertEqual(decide(s, {}), ("SELL_HOUSE", {"tile": 8}))

    def test_debt_sell_error_falls_back_to_mortgage(self):
        mem = {}
        tiles = {6: own(ME, 2), 8: own(ME, 3), 9: own(ME, 3), 5: own(ME)}
        s = make_state(phase="debt", cash=-50, tiles=tiles)
        decide(s, mem)
        err(mem, "SELL_HOUSE", "SELL_EVENLY")
        self.assertEqual(decide(s, mem), ("MORTGAGE", {"tile": 5}))      # the rail: no houses in group

    def test_debt_mortgages_cheapest_free_square(self):
        tiles = {1: own(ME, mortgaged=True), 3: own(ME), 39: own(ME)}
        s = make_state(phase="debt", cash=-20, tiles=tiles)
        self.assertEqual(decide(s, {}), ("MORTGAGE", {"tile": 3}))

    def test_debt_bankrupt_when_nothing_left(self):
        s = make_state(phase="debt", cash=-20, tiles={1: own(ME, mortgaged=True)})
        self.assertEqual(decide(s, {}), ("BANKRUPT", None))

    def test_roll_and_jail(self):
        self.assertEqual(decide(make_state(phase="roll"), {}), ("ROLL", None))
        ps = [player(1, "Bot1", 300, in_jail=True, jail_cards=1), player(2, "Bot2")]
        self.assertEqual(decide(make_state(phase="roll", players=ps), {}), ("USE_CARD", None))
        ps = [player(1, "Bot1", 500, in_jail=True), player(2, "Bot2")]
        self.assertEqual(decide(make_state(phase="roll", players=ps), {}), ("PAY_BAIL", None))
        ps = [player(1, "Bot1", 300, in_jail=True), player(2, "Bot2")]
        self.assertEqual(decide(make_state(phase="roll", players=ps), {}), ("ROLL", None))

    def test_buy_or_decline(self):
        self.assertEqual(decide(make_state(phase="buy", pending_buy=39, cash=550), {}), ("BUY", None))
        self.assertEqual(decide(make_state(phase="buy", pending_buy=39, cash=549), {}), ("DECLINE", None))

    def test_build_respects_bank_supply(self):
        tiles = {1: own(ME), 3: own(ME)}
        self.assertEqual(decide(make_state(cash=1000, tiles=tiles), {}), ("BUILD", {"tile": 1}))
        s = make_state(cash=1000, tiles=tiles, bank={"houses": 0, "hotels": 12})
        self.assertEqual(decide(s, {}), ("END_TURN", None))

    def test_lobby_autostart_and_passive_cases(self):
        lobby = make_state(phase=None, current=None, state="lobby")
        self.assertEqual(decide(lobby, new_bot_memory(autostart=3)), ("START", None))
        self.assertIsNone(decide(lobby, new_bot_memory(autostart=4)))
        self.assertIsNone(decide(lobby, new_bot_memory(autostart=3), my_id=2))      # not the host
        self.assertIsNone(decide(make_state(phase="roll"), {}, my_id=None))          # spectator
        self.assertIsNone(decide(make_state(phase=None, state="over"), {}))
        ps = [player(1, "Bot1", 0, bankrupt=True), player(2, "Bot2")]
        self.assertIsNone(decide(make_state(phase="roll", current=ME, players=ps), {}))


# =============================================================================
class TestFormatting(unittest.TestCase):
    def test_fair_dice_line(self):
        self.assertEqual(cc.fair_dice_line({"kind": "dice_proof", "verified": True}), "✔ ন্যায্য ছক্কা যাচাই হয়েছে")
        self.assertEqual(cc.fair_dice_line({"kind": "dice_proof", "verified": False}), "✖ যাচাই ব্যর্থ")
        self.assertIn("verified", cc.fair_dice_line({"verified": True}, "en"))

    def test_describe_incoming_trade(self):
        s = make_state(tiles={6: own(ME, mortgaged=True)})
        line = cc.describe_trade(trade(give_cash=150, want_tiles=[6]), s, BOARD, "bn", my_id=ME)
        self.assertIn("Bot2", line)
        self.assertIn("আপনি পাবেন", line)
        self.assertIn("বন্ধক", line)
        self.assertIn("you get", cc.describe_trade(trade(give_cash=150, want_tiles=[6]), s, BOARD, "en", ME))

    def test_format_stats(self):
        s = make_state()
        s["stats"]["players"]["2"]["auctions_won"] = 3
        s["stats"]["landings"][10] = 9
        s["stats"]["landings"][24] = 4
        lines = cc.format_stats(s, BOARD, "en")
        self.assertTrue(any("Bot2" in ln and "auctions won 3" in ln for ln in lines))
        self.assertIn("most landed", lines[-1])
        self.assertLess(lines[-1].index(BOARD["tiles"][10]["en"]), lines[-1].index(BOARD["tiles"][24]["en"]))
        self.assertEqual(len(cc.format_stats({"players": []}, BOARD)), 1)        # no stats yet


class FakeNet:
    """Stands in for NetworkClient: records what the console would send."""

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.sent = []
        self.connected = True
        self.rtt_ms = 3.2
        self.stats = {"msgs_sent": 5, "msgs_recv": 9, "bytes_sent": 400, "bytes_recv": 9000,
                      "reconnects": 0, "acks_late": 0, "rtt_ms": 3.2}
        self.fair = {"commit": "ab" * 32, "verified": 4, "failed": 0, "last_ok": True}

    def send(self, mtype, data=None):
        self.sent.append((mtype, data))
        return len(self.sent)


class TestConsoleClientOffline(unittest.TestCase):
    """The human console: prompts, commands and fatal errors, with a fake network."""

    def make(self, lang="bn", spectate=False, password=None):
        orig = cc.NetworkClient
        cc.NetworkClient = FakeNet
        try:
            args = argparse.Namespace(host="10.0.0.5", port=6200, name="Ami", password=password,
                                      spectate=spectate, lang=lang, bot=False, bot_delay=0.0,
                                      autostart=0, exit_on_end=False)
            client = cc.ConsoleClient(args, logging.getLogger("test_console"))
        finally:
            cc.NetworkClient = orig
        client.lines = []
        client.out = lambda text="": client.lines.append(text)
        return client

    def welcome(self, client, pid=ME, spectator=False):
        client.on_message({"type": "WELCOME", "data": {
            "player_id": pid, "spectator": spectator, "token": None if spectator else "t0k",
            "reconnected": False, "host_id": 1, "server_name": "Test Room", "heartbeat": 5,
            "locked": True, "board": BOARD}})

    def text(self, client):
        return "\n".join(client.lines)

    def test_kwargs_passed_to_network_client(self):
        c = self.make(spectate=True, password="pw")
        self.assertEqual(c.net.kwargs, {"password": "pw", "spectate": True})

    def test_auction_and_trade_prompts(self):
        c = self.make()
        self.welcome(c)
        c.on_message({"type": "EVENT", "data": {"events": [
            {"kind": "auction_start", "bn": "নিলাম শুরু", "en": "Auction", "tile": 39},
            {"kind": "dice_proof", "bn": "x", "en": "x", "verified": True}]}})
        c.on_message({"type": "STATE", "data": make_state(phase="auction", current=2,
                                                         auction=auction(39, 0, None, 10))})
        out = self.text(c)
        self.assertIn("নিলাম শুরু!", out)
        self.assertIn("৳১০", out)                      # minimum bid
        self.assertIn("৩ সেকেন্ড", out)                # seconds left
        self.assertIn("✔ ন্যায্য ছক্কা যাচাই হয়েছে", out)
        c.lines.clear()
        c.on_message({"type": "STATE", "data": make_state(version=11, current=2, tiles={6: own(ME)},
                                                         trade=trade(give_cash=150, want_tiles=[6]))})
        out = self.text(c)
        self.assertIn("আপনি পাবেন", out)
        self.assertIn("accept", out)
        self.assertIn("reject", out)

    def test_commands_send_v2_messages(self):
        c = self.make()
        self.welcome(c)
        c.on_message({"type": "STATE", "data": make_state(phase="auction", current=2,
                                                         auction=auction(39, 100, 2, 110))})
        cmds, tile_cmds = {"pass": "PASS_AUCTION", "accept": "TRADE_ACCEPT", "reject": "TRADE_REJECT",
                           "cancel": "TRADE_CANCEL"}, {}
        for line in ("bid", "bid ১২০", "pass", "trade 2 give=1 gcash=10 want=6", "accept", "reject", "cancel"):
            word, _, rest = line.partition(" ")
            c.handle_command(word, rest, cmds, tile_cmds)
        self.assertEqual(c.net.sent, [
            ("BID", {"amount": 110}), ("BID", {"amount": 120}), ("PASS_AUCTION", None),
            ("TRADE_OFFER", {"to": 2, "give_tiles": [1], "give_cash": 10, "want_tiles": [6], "want_cash": 0}),
            ("TRADE_ACCEPT", None), ("TRADE_REJECT", None), ("TRADE_CANCEL", None)])
        with self.assertRaises(CommandError):
            c.handle_command("trade", "2 give=99", cmds, tile_cmds)
        for word in ("stats", "net", "status", "help"):
            c.handle_command(word, "", cmds, tile_cmds)
        out = self.text(c)
        self.assertIn("পরিসংখ্যান", out)
        self.assertIn("যাচাই সফল 4", out)
        self.assertIn("নিলাম:", out)
        self.assertIn("trade <খেলোয়াড়#>", out)

    def test_spectator_banner_and_no_game_commands(self):
        c = self.make(spectate=True)
        self.welcome(c, pid=None, spectator=True)
        self.assertTrue(c.spectator)
        self.assertIn("দর্শক", self.text(c))
        c.handle_command("r", "", {"r": "ROLL"}, {})
        c.handle_command("say", "hello", {}, {})
        self.assertEqual(c.net.sent, [("CHAT", {"text": "hello"})])

    def test_bad_password_is_fatal_with_clear_message(self):
        c = self.make(lang="en", password="wrong")
        c.on_message({"type": "ERROR", "ref": 1, "data": {"code": "BAD_PASSWORD", "en": "Wrong room password",
                                                         "bn": "ভুল পাসওয়ার্ড"}})
        self.assertEqual(c.fatal_code, "BAD_PASSWORD")
        self.assertTrue(c.done.is_set())
        self.assertIn("Wrong password", self.text(c))

    def test_kick_resumable_keeps_running(self):
        c = self.make()
        c.on_message({"type": "KICK", "data": {"bn": "সার্ভার বন্ধ", "en": "Server stopping", "resumable": True}})
        self.assertFalse(c.done.is_set())
        c.on_message({"type": "KICK", "data": {"bn": "বের করা হলো", "en": "Kicked"}})
        self.assertTrue(c.done.is_set())

    def test_english_prompt(self):
        c = self.make(lang="en")
        self.welcome(c)
        c.on_message({"type": "STATE", "data": make_state(phase="buy", pending_buy=39)})
        self.assertIn("Buy Gulshan? b = yes, n = no (auction)", self.text(c))


if __name__ == "__main__":
    unittest.main()
