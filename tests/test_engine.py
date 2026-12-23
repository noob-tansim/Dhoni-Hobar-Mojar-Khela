"""Unit tests for the game rules (no network).  Run:  python -m unittest discover -s tests -v"""
import json
import os
import random
import sys
import unittest
from collections import Counter
from unittest.mock import Mock, call

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from common import load_game_data  # noqa: E402
from engine import STAT_KEYS, Game, GameError  # noqa: E402

# PLAN.md section 4.3: every error code the engine may raise.
ALL_CODES = set(
    "NO_PLAYER NOT_PLAYING NOT_YOUR_TURN WRONG_PHASE BAD_TILE GAME_STARTED ROOM_FULL "
    "NOT_ENOUGH_PLAYERS NO_MONEY NOT_IN_JAIL NO_CARD NOT_OWNER NOT_BUILDABLE NEED_GROUP "
    "GROUP_MORTGAGED MAX_BUILT BUILD_EVENLY NO_HOUSE SELL_EVENLY ALREADY_MORTGAGED HAS_HOUSES "
    "NOT_MORTGAGED HOUSE_SHORTAGE HOTEL_SHORTAGE NO_AUCTION NOT_PARTICIPANT ALREADY_PASSED "
    "BID_TOO_LOW BAD_AMOUNT TRADES_DISABLED TRADE_OPEN NO_TRADE BAD_TARGET EMPTY_TRADE "
    "NOT_TRADE_TARGET NOT_TRADE_OWNER".split())

# PLAN.md section 4.2: event kinds and the extra fields each must carry.
EVENT_FIELDS = {
    "start": (), "turn": ("pid",), "dice": ("dice",), "move": ("pid", "to"), "pay": ("frm", "amount"),
    "collect": ("to", "amount"), "offer": ("pid", "tile"), "buy": ("pid", "tile"), "info": (),
    "card": ("pid", "card", "deck"), "jail": ("pid",), "debt": ("pid",), "build": ("pid", "tile"),
    "sell": ("pid", "tile"), "mortgage": ("pid", "tile"), "unmortgage": ("pid", "tile"),
    "game_over": ("winner",),
    "auction_start": ("tile",), "bid": ("pid", "tile", "amount"), "auction_pass": ("pid",),
    "auction_won": ("pid", "tile", "amount"), "auction_none": ("tile",),
    "trade_offer": ("trade",), "trade_done": ("trade",), "trade_rejected": ("trade",),
    "trade_cancelled": ("trade", "reason"), "trade_failed": ("trade", "reason"),
    "bankrupt": ("pid", "creditor"), "clawback": ("frm", "pid", "amount"),
}

SKY = (6, 8, 9)          # Ambarkhana, Zinda Bazar, Bandar Bazar (house cost 50)
BROWN = (1, 3)           # Lama Bazar, Mira Bazar (house cost 50)


def make_game(dice_seq, players=("A", "B")):
    """Game whose dice follow dice_seq; players play in the given order (no shuffle)."""
    seq = list(dice_seq)
    g = Game(load_game_data(), rng=random.Random(1), dice=lambda: seq.pop(0))
    for name in players:
        g.add_player(name)
    g.rng.shuffle = lambda x: None           # keep turn order and card order predictable
    g.start()
    return g


def give(g, pid, tiles, houses=0):
    """Hand squares to a player directly (test set-up)."""
    for t in tiles:
        g.owner[t] = pid
        g.houses[t] = houses


def card(g, deck, cid):
    return next(c for c in g.data["cards"][deck] if c["id"] == cid)


def hold_jail_card(g, pid, deck, cid):
    """Give a player a get-out-of-jail card, taking it out of its deck (as drawing would)."""
    c = card(g, deck, cid)
    g.decks[deck] = [x for x in g.decks[deck] if x["id"] != cid]
    g.players[pid].jail_cards.append({"deck": deck, **c})


def kinds(events):
    return [e["kind"] for e in events]


def first(events, kind):
    return next(e for e in events if e["kind"] == kind)


def total_cash(g):
    return sum(p.cash for p in g.players.values())


class EngineTestCase(unittest.TestCase):
    def assertCode(self, code, fn, *args, **kwargs):
        """fn(*args) must raise GameError(code) with both a Bangla and an English message."""
        with self.assertRaises(GameError) as cm:
            fn(*args, **kwargs)
        e = cm.exception
        self.assertEqual(e.code, code)
        self.assertIn(e.code, ALL_CODES)
        self.assertTrue(e.en)
        self.assertTrue(any("ঀ" <= ch <= "৿" for ch in e.bn), f"no Bangla text for {code}: {e.bn!r}")


# ======================================================================== v1 rules
class RulesTest(EngineTestCase):
    def test_board_shape(self):
        d = load_game_data()
        self.assertEqual(len(d["tiles"]), 40)
        self.assertEqual([t["id"] for t in d["tiles"]], list(range(40)))
        self.assertEqual(sum(t["type"] == "property" for t in d["tiles"]), 22)
        self.assertEqual(len(d["cards"]["chance"]), 16)
        self.assertEqual(len(d["cards"]["community"]), 16)

    def test_data_version_2_rules(self):
        d = load_game_data()
        self.assertEqual(d["meta"]["data_version"], 2)
        expected = {"auction_enabled": True, "auction_seconds": 15, "auction_extend_seconds": 10,
                    "auction_min_increment": 10, "trade_enabled": True,
                    "house_supply": 32, "hotel_supply": 12}
        self.assertEqual({k: d["rules"][k] for k in expected}, expected)

    def test_old_data_file_gets_v2_defaults(self):
        d = load_game_data()
        for k in ("auction_enabled", "auction_min_increment", "trade_enabled", "house_supply", "hotel_supply"):
            del d["rules"][k]
        g = Game(d)
        self.assertTrue(g.rules["auction_enabled"])
        self.assertEqual(g.houses_in_bank(), 32)

    def test_buy_and_rent(self):
        g = make_game([(3, 3), (1, 2), (1, 2)])          # A: 6 = Ambarkhana (doubles)
        g.roll(1)
        self.assertEqual(g.phase, "buy")
        g.buy(1)
        self.assertEqual(g.owner[6], 1)
        self.assertEqual(g.players[1].cash, 1400)
        self.assertEqual(g.phase, "roll")                 # doubles -> roll again
        g.roll(1)                                         # 6+3 = 9 Bandar Bazar
        g.decline(1)
        g.pass_auction(1)                                 # v2: declining starts an auction;
        g.pass_auction(2)                                 #     nobody bids, the square stays unowned
        g.end_turn(1)
        g.players[2].pos = 3                              # B: 3+3 = 6 -> pays rent 6
        g.roll(2)
        self.assertEqual(g.players[2].cash, 1500 - 6)
        self.assertEqual(g.players[1].cash, 1400 + 6)

    def test_double_rent_for_full_group(self):
        g = make_game([(1, 2)])
        for t in (1, 3):
            g.owner[t] = 2
        g.players[1].pos = 0
        g.players[1].pos = 38                             # 38 + 3 = 41 -> tile 1, passes Start
        g.roll(1)
        self.assertEqual(g.players[1].cash, 1500 + 200 - 2 * 2)

    def test_landing_on_start_pays_once(self):
        g = make_game([(2, 3)])
        g.players[1].pos = 35                             # 35 + 5 = 40 -> Start exactly
        g.roll(1)
        self.assertEqual(g.players[1].pos, 0)
        self.assertEqual(g.players[1].cash, 1700)

    def test_three_doubles_go_to_jail(self):
        g = make_game([(1, 1), (2, 2), (3, 3)])
        harmless = next(c for c in g.data["cards"]["chance"] if c["id"] == "S07")
        g.decks = {"chance": [harmless], "community": [harmless]}
        for t in range(40):                               # make every square harmless
            if g.tiles[t]["type"] in ("property", "rail", "utility"):
                g.owner[t] = 1
        g.roll(1)
        g.roll(1)
        g.roll(1)
        self.assertTrue(g.players[1].in_jail)
        self.assertEqual(g.players[1].pos, 10)
        self.assertEqual(g.phase, "act")

    def test_jail_third_failed_roll_pays_bail(self):
        g = make_game([(1, 2), (1, 2), (1, 2)])
        p = g.players[1]
        g._send_to_jail(p)
        for _ in range(2):
            g.roll(1)
            self.assertTrue(p.in_jail)
            g.end_turn(1)
            g.turn_idx = 0                                # give the turn back to A
            g.phase = "roll"
        g.roll(1)                                         # third failure: pay 50 and move 3
        self.assertFalse(p.in_jail)
        self.assertEqual(p.pos, 13)
        self.assertEqual(p.cash, 1450)

    def test_build_evenly_and_mortgage_rules(self):
        g = make_game([])
        for t in (1, 3):
            g.owner[t] = 1
            g.houses[t] = 0
        g.build(1, 1)
        with self.assertRaises(GameError) as e:
            g.build(1, 1)                                 # must build on 3 first
        self.assertEqual(e.exception.code, "BUILD_EVENLY")
        with self.assertRaises(GameError):
            g.mortgage(1, 3)                              # group has houses
        g.sell_house(1, 1)
        g.mortgage(1, 3)
        self.assertEqual(g.players[1].cash, 1500 - 50 + 25 + 30)
        self.assertEqual(g.unmortgage_cost(3), 33)

    def test_not_your_turn(self):
        g = make_game([])
        with self.assertRaises(GameError) as e:
            g.roll(2)
        self.assertEqual(e.exception.code, "NOT_YOUR_TURN")

    def test_bool_is_not_a_tile_number(self):
        g = make_game([])
        give(g, 1, BROWN)
        self.assertCode("BAD_TILE", g.build, 1, True)

    def test_debt_then_bankruptcy_ends_game(self):
        g = make_game([(1, 1)])
        g.owner[39], g.houses[39] = 2, 5                  # Gulshan with hotel: rent 2000
        g.players[1].pos = 37
        g.roll(1)                                         # 37 + 2 = 39
        self.assertEqual(g.phase, "debt")
        with self.assertRaises(GameError):
            g.end_turn(1)
        g.declare_bankruptcy(1)
        self.assertEqual(g.state, "over")
        self.assertEqual(g.winner, 2)

    def test_random_draw_uses_a_fresh_index_each_time(self):
        for deck, ids in (("chance", ("S07", "S12", "S16")), ("community", ("V02", "V03", "V07"))):
            with self.subTest(deck=deck):
                g = make_game([])
                g.decks[deck] = [card(g, deck, cid) for cid in ids]
                g.rng.randrange = Mock(side_effect=[2, 1])
                for expected in (ids[2], ids[1]):
                    g._draw_card(g.players[1], deck, 7)
                    self.assertEqual(first(g._flush(), "card")["card"], expected)
                    self.assertCountEqual([c["id"] for c in g.decks[deck]], ids)
                self.assertEqual(g.rng.randrange.call_args_list, [call(3), call(3)])

    def test_random_draw_excludes_held_card_after_reload(self):
        g = make_game([])
        deck = g.decks["chance"]
        index = next(i for i, c in enumerate(deck) if c["id"] == "S08")
        g.rng.randrange = Mock(return_value=index)
        g._draw_card(g.players[1], "chance", 7)
        saved = json.loads(json.dumps(g.to_dict()))
        restored = Game.from_dict(g.data, saved)
        available = [c["id"] for c in restored.decks["chance"]]
        self.assertNotIn("S08", available)
        self.assertEqual(restored.players[1].jail_cards[0]["id"], "S08")
        restored.rng.randrange = Mock(return_value=available.index("S07"))
        restored._draw_card(restored.players[1], "chance", 7)
        restored.rng.randrange.assert_called_once_with(15)
        self.assertEqual(first(restored._flush(), "card")["card"], "S07")

    def test_nearest_rail_card_pays_double(self):
        g = make_game([(3, 4)])
        g.owner[15] = 2                                   # Mymensingh Station
        g.decks["chance"] = [c for c in g.data["cards"]["chance"] if c["id"] == "S05"]
        g.players[1].pos = 0                              # 0 + 7 = Chance at 7 -> nearest rail 15
        g.roll(1)
        self.assertEqual(g.players[1].pos, 15)
        self.assertEqual(g.players[2].cash, 1500 + 25 * 2)

    def test_timeout_auto_finish(self):
        g = make_game([(1, 2)])
        events = g.auto_finish_turn(1)                    # rolls to Mira Bazar, declines ...
        self.assertIn("auction_start", kinds(events))     # ... which starts an auction (v2)
        self.assertEqual(g.phase, "auction")              # it stops there: others may bid
        self.assertEqual(g.current_pid(), 1)
        g.close_auction()                                 # the server's auction clock
        g.auto_finish_turn(1)                             # now it ends the turn
        self.assertEqual(g.current_pid(), 2)


# ======================================================================== F1 auction
class AuctionTest(EngineTestCase):
    def auction_game(self, players=("A", "B", "C"), dice=((1, 2),)):
        g = make_game(list(dice), players)      # A: 0 + 3 = Mira Bazar (price 60), unowned
        g.roll(1)
        events = g.decline(1)
        return g, events

    def test_decline_starts_auction_for_everyone(self):
        g, events = self.auction_game()
        self.assertEqual(kinds(events), ["info", "auction_start"])
        self.assertEqual(first(events, "auction_start")["tile"], 3)
        self.assertEqual(g.phase, "auction")
        self.assertIsNone(g.pending_buy)
        self.assertEqual(g.current_pid(), 1)              # still A's turn
        self.assertEqual(g.snapshot()["auction"],
                         {"tile": 3, "high_bid": 0, "high_bidder": None, "min_next": 60,
                          "participants": [1, 2, 3], "passed": []})
        self.assertCode("WRONG_PHASE", g.end_turn, 1)     # the turn waits for the auction

    def test_bankrupt_players_do_not_take_part(self):
        g = make_game([(1, 2)], ("A", "B", "C"))
        g.declare_bankruptcy(3)
        g.roll(1)
        g.decline(1)
        self.assertEqual(g.auction["participants"], [1, 2])
        self.assertCode("NOT_PARTICIPANT", g.bid, 3, 10)

    def test_min_increment_and_bid_too_low(self):
        g, _ = self.auction_game()
        self.assertCode("BID_TOO_LOW", g.bid, 2, 59)      # first bid: at least the square's price (60)
        events = g.bid(2, 60)                             # B bids although it is A's turn
        self.assertEqual(kinds(events), ["bid"])
        self.assertEqual({k: events[0][k] for k in ("pid", "tile", "amount")}, {"pid": 2, "tile": 3, "amount": 60})
        self.assertEqual(g.snapshot()["auction"]["min_next"], 70)
        self.assertCode("BID_TOO_LOW", g.bid, 3, 69)
        g.bid(3, 75)                                      # any amount >= min_next is fine
        g.bid(3, 90)                                      # the leader may raise their own bid
        a = g.snapshot()["auction"]
        self.assertEqual((a["high_bid"], a["high_bidder"], a["min_next"]), (90, 3, 100))

    def test_bid_and_pass_errors(self):
        g = make_game([(1, 2)], ("A", "B", "C"))
        self.assertCode("NO_AUCTION", g.bid, 2, 10)
        self.assertCode("NO_AUCTION", g.pass_auction, 2)
        self.assertCode("NO_AUCTION", g.close_auction)
        g.roll(1)
        g.decline(1)
        self.assertCode("NOT_PARTICIPANT", g.bid, 99, 10)
        self.assertCode("NOT_PARTICIPANT", g.pass_auction, 99)
        for bad in (True, "50", 10.0, None, [10]):
            self.assertCode("BAD_AMOUNT", g.bid, 2, bad)
        g.players[2].cash = 70
        self.assertCode("NO_MONEY", g.bid, 2, 71)
        g.bid(2, 70)                                      # exactly all your cash is allowed
        g.pass_auction(3)
        self.assertCode("ALREADY_PASSED", g.bid, 3, 100)
        self.assertCode("ALREADY_PASSED", g.pass_auction, 3)

    def test_auto_close_when_only_the_leader_is_left(self):
        g, _ = self.auction_game()
        g.bid(2, 60)
        g.bid(3, 70)
        g.pass_auction(1)
        self.assertEqual(g.phase, "auction")              # B could still out-bid C
        events = g.pass_auction(2)
        self.assertEqual(kinds(events), ["auction_pass", "auction_won", "pay"])
        won = first(events, "auction_won")
        self.assertEqual((won["pid"], won["tile"], won["amount"]), (3, 3, 70))
        self.assertIsNone(g.auction)
        self.assertEqual(g.owner[3], 3)
        self.assertEqual(g.players[3].cash, 1430)
        self.assertEqual(g.phase, "act")                  # back to A's turn
        self.assertEqual(g.current_pid(), 1)
        self.assertEqual(g.stats["players"]["3"]["auctions_won"], 1)
        self.assertEqual(g.stats["players"]["3"]["properties_bought"], 0)

    def test_a_bid_closes_when_everybody_else_passed(self):
        g, _ = self.auction_game()
        g.pass_auction(1)
        g.pass_auction(2)
        events = g.bid(3, 60)
        self.assertEqual(kinds(events), ["bid", "auction_won", "pay"])
        self.assertEqual(g.owner[3], 3)

    def test_leader_may_pass_and_bid_stands(self):
        g, _ = self.auction_game(players=("A", "B"))
        g.bid(2, 80)
        g.pass_auction(2)                                 # B keeps the lead but stops raising
        self.assertEqual(g.phase, "auction")              # A may still out-bid
        events = g.pass_auction(1)
        self.assertEqual(first(events, "auction_won")["pid"], 2)

    def test_no_bids_square_stays_unowned(self):
        g, _ = self.auction_game()
        cash = [p.cash for p in g.players.values()]
        g.pass_auction(1)
        g.pass_auction(3)
        events = g.pass_auction(2)
        self.assertEqual(kinds(events), ["auction_pass", "auction_none"])
        self.assertEqual(first(events, "auction_none")["tile"], 3)
        self.assertNotIn(3, g.owner)
        self.assertEqual([p.cash for p in g.players.values()], cash)
        self.assertEqual(g.phase, "act")

    def test_close_auction_by_timer(self):
        g, _ = self.auction_game()
        g.bid(2, 100)
        before = total_cash(g)
        events = g.close_auction()
        self.assertEqual(kinds(events), ["auction_won", "pay"])
        self.assertEqual(g.owner[3], 2)
        self.assertEqual(g.players[2].cash, 1400)
        self.assertEqual(total_cash(g), before - 100)      # the bid goes to the bank, nowhere else
        self.assertEqual(g.phase, "act")
        self.assertCode("NO_AUCTION", g.close_auction)

    def test_close_auction_without_bids(self):
        g, _ = self.auction_game()
        self.assertEqual(kinds(g.close_auction()), ["auction_none"])
        self.assertNotIn(3, g.owner)

    def test_doubles_still_give_an_extra_roll_after_the_auction(self):
        g, _ = self.auction_game(players=("A", "B"), dice=((3, 3),))   # 6 Ambarkhana, doubles
        g.close_auction()
        self.assertEqual(g.phase, "roll")

    def test_auto_finish_turn_stops_at_auction(self):
        g = make_game([(1, 2)], ("A", "B"))
        events = g.auto_finish_turn(1)
        self.assertEqual(kinds(events)[-1], "auction_start")
        self.assertEqual(g.phase, "auction")
        self.assertEqual(g.auto_finish_turn(1), [])       # never closes an auction itself
        self.assertIsNotNone(g.auction)
        g.bid(2, 60)
        g.close_auction()
        g.auto_finish_turn(1)
        self.assertEqual(g.current_pid(), 2)
        self.assertEqual(g.owner[3], 2)

    def test_auction_disabled_behaves_like_v1(self):
        g = make_game([(1, 2)])
        g.rules["auction_enabled"] = False
        g.roll(1)
        events = g.decline(1)
        self.assertNotIn("auction_start", kinds(events))
        self.assertIsNone(g.auction)
        self.assertEqual(g.phase, "act")
        self.assertNotIn(3, g.owner)

    def test_bankrupt_bidder_leaves_and_bid_is_withdrawn(self):
        g, _ = self.auction_game()
        g.bid(2, 100)
        g.declare_bankruptcy(2)
        a = g.snapshot()["auction"]
        self.assertEqual((a["high_bid"], a["high_bidder"], a["min_next"]), (0, None, 60))
        self.assertIn(2, a["passed"])
        g.bid(3, 60)
        self.assertEqual(g.phase, "auction")              # A can still bid
        g.pass_auction(1)
        self.assertEqual(g.owner[3], 3)

    def test_current_player_bankrupt_during_auction(self):
        g, _ = self.auction_game()
        g.bid(2, 80)
        events = g.declare_bankruptcy(1)                  # A gives up while the auction runs
        self.assertEqual(kinds(events)[:3], ["bankrupt", "auction_won", "pay"])
        self.assertEqual(g.owner[3], 2)                   # the auction is settled at once ...
        self.assertIsNone(g.auction)
        self.assertEqual((g.current_pid(), g.phase), (2, "roll"))   # ... and the turn moves on

    def test_game_over_during_auction(self):
        g, _ = self.auction_game(players=("A", "B"))
        events = g.declare_bankruptcy(2)
        self.assertEqual(kinds(events), ["bankrupt", "game_over"])
        self.assertEqual((g.state, g.winner, g.phase), ("over", 1, None))
        self.assertIsNone(g.snapshot()["auction"])


# ======================================================================== F2 trading
class TradeTest(EngineTestCase):
    def trade_game(self, dice=()):
        """A: brown 1, 3 + rail 5.  B: sky 6, 8, 9.  C: rail 15."""
        g = make_game(list(dice), ("A", "B", "C"))
        give(g, 1, BROWN + (5,))
        give(g, 2, SKY)
        give(g, 3, (15,))
        return g

    def test_propose_errors(self):
        g = self.trade_game()

        def offer(pid=1, to=2, give_tiles=(5,), give_cash=0, want_tiles=(6,), want_cash=0):
            if isinstance(give_tiles, tuple):
                give_tiles = list(give_tiles)
            if isinstance(want_tiles, tuple):
                want_tiles = list(want_tiles)
            return g.propose_trade(pid, to, give_tiles, give_cash, want_tiles, want_cash)

        self.assertCode("NOT_YOUR_TURN", offer, pid=2, to=1, give_tiles=[6], want_tiles=[5])
        g.phase, g.pending_buy = "buy", 11
        self.assertCode("WRONG_PHASE", offer)
        g.phase, g.pending_buy = "roll", None
        g.rules["trade_enabled"] = False
        self.assertCode("TRADES_DISABLED", offer)
        g.rules["trade_enabled"] = True
        for bad_to in (1, 99, True, "2", None):
            self.assertCode("BAD_TARGET", offer, to=bad_to)
        for bad in ("5", [5, 5], [40], [-1], [True], [5.0], [None], {5: 1}):
            self.assertCode("BAD_TILE", offer, give_tiles=bad)
            self.assertCode("BAD_TILE", offer, want_tiles=bad)
        self.assertCode("BAD_TILE", g.propose_trade, 1, 2, (5,), 0, [6], 0)   # a tuple is not a list
        for bad in (-1, 1.5, True, None, "10"):
            self.assertCode("BAD_AMOUNT", offer, give_cash=bad)
            self.assertCode("BAD_AMOUNT", offer, want_cash=bad)
        self.assertCode("EMPTY_TRADE", offer, give_tiles=[], want_tiles=[])
        self.assertCode("NOT_OWNER", offer, give_tiles=[6])          # B's square
        self.assertCode("NOT_OWNER", offer, want_tiles=[5])          # A's own square
        self.assertCode("NOT_OWNER", offer, want_tiles=[15])         # C's square, not B's
        self.assertCode("NOT_OWNER", offer, want_tiles=[11])         # nobody's square
        g.houses[1] = 1                                              # a house on Lama Bazar ...
        self.assertCode("HAS_HOUSES", offer, give_tiles=[3])         # ... blocks the whole brown group
        g.houses[1] = 0
        g.houses[8] = 1
        self.assertCode("HAS_HOUSES", offer, want_tiles=[6])
        g.houses[8] = 0
        self.assertCode("NO_MONEY", offer, give_cash=1501)
        self.assertCode("NO_MONEY", offer, want_cash=1501)
        g.declare_bankruptcy(3)
        self.assertCode("BAD_TARGET", offer, to=3)                   # bankrupt players cannot trade
        offer()                                                      # a valid offer ...
        self.assertCode("TRADE_OPEN", offer, give_tiles=[1])         # ... blocks a second one
        self.assertEqual(g.trade["id"], 1)                           # rejected offers use no id

    def test_accept_swaps_tiles_and_cash(self):
        g = self.trade_game()
        g.mortgaged.add(5)
        events = g.propose_trade(1, 2, [5], 100, [6, 8], 30)
        expected = {"id": 1, "from": 1, "to": 2, "give_tiles": [5], "give_cash": 100,
                    "want_tiles": [6, 8], "want_cash": 30}
        self.assertEqual(kinds(events), ["trade_offer"])
        self.assertEqual(events[0]["trade"], expected)
        self.assertEqual(g.snapshot()["trade"], expected)
        before = g.players[1].cash + g.players[2].cash
        events = g.respond_trade(2, True)                 # B answers although it is A's turn
        self.assertEqual(kinds(events), ["trade_done"])
        self.assertEqual(events[0]["trade"], expected)
        self.assertEqual((g.owner[5], g.owner[6], g.owner[8], g.owner[9]), (2, 1, 1, 2))
        self.assertIn(5, g.mortgaged)                     # mortgaged status travels with the square
        self.assertEqual((g.players[1].cash, g.players[2].cash), (1430, 1570))
        self.assertEqual(g.players[1].cash + g.players[2].cash, before)   # money only moved
        self.assertEqual([g.stats["players"][k]["trades_done"] for k in "123"], [1, 1, 0])
        self.assertIsNone(g.trade)
        self.assertIsNone(g.snapshot()["trade"])
        self.assertEqual(g.phase, "roll")                 # the turn itself is unchanged

    def test_one_sided_gift_is_allowed(self):
        g = self.trade_game()
        g.propose_trade(1, 3, [], 0, [15], 0)             # asking for something for nothing
        g.respond_trade(3, True)
        self.assertEqual(g.owner[15], 1)

    def test_reject(self):
        g = self.trade_game()
        g.propose_trade(1, 2, [5], 0, [6], 0)
        events = g.respond_trade(2, False)
        self.assertEqual(kinds(events), ["trade_rejected"])
        self.assertEqual(events[0]["trade"]["id"], 1)
        self.assertEqual((g.owner[5], g.owner[6]), (1, 2))
        self.assertIsNone(g.trade)
        g.propose_trade(1, 2, [5], 0, [8], 0)             # a new offer may follow
        self.assertEqual(g.trade["id"], 2)

    def test_respond_and_cancel_errors_and_cancel(self):
        g = self.trade_game()
        self.assertCode("NO_TRADE", g.respond_trade, 2, True)
        self.assertCode("NO_TRADE", g.cancel_trade, 1)
        g.propose_trade(1, 2, [5], 0, [6], 0)
        self.assertCode("NOT_TRADE_TARGET", g.respond_trade, 3, True)
        self.assertCode("NOT_TRADE_TARGET", g.respond_trade, 1, True)   # not your own offer
        self.assertCode("NOT_TRADE_OWNER", g.cancel_trade, 2)
        events = g.cancel_trade(1)
        self.assertEqual(kinds(events), ["trade_cancelled"])
        self.assertEqual((events[0]["reason"], events[0]["trade"]["id"]), ("cancelled", 1))
        self.assertIsNone(g.trade)

    def test_auto_cancel_when_turn_ends(self):
        g = self.trade_game(dice=[(1, 2)])                # A: 0 + 3 = own Mira Bazar
        g.propose_trade(1, 2, [5], 0, [6], 0)
        g.roll(1)
        self.assertIsNotNone(g.trade)                     # still open during the turn
        events = g.end_turn(1)
        self.assertEqual(kinds(events)[:2], ["trade_cancelled", "turn"])
        self.assertEqual(events[0]["reason"], "turn_end")
        self.assertIsNone(g.trade)
        self.assertCode("NO_TRADE", g.respond_trade, 2, True)

    def test_auto_cancel_when_a_party_goes_bankrupt(self):
        g = self.trade_game()
        g.propose_trade(1, 3, [5], 0, [15], 0)
        events = g.declare_bankruptcy(3)
        self.assertEqual(kinds(events), ["bankrupt", "trade_cancelled"])
        self.assertEqual(events[1]["reason"], "bankrupt")
        self.assertIsNone(g.trade)

    def test_failed_revalidation_is_an_event_not_an_error(self):
        g = self.trade_game()
        g.propose_trade(1, 2, [1], 0, [6], 0)             # A offers Lama Bazar ...
        g.build(1, 3)                                     # ... then builds on Mira Bazar (same group)
        events = g.respond_trade(2, True)
        self.assertEqual(kinds(events), ["trade_failed"])
        self.assertEqual(events[0]["reason"], "HAS_HOUSES")
        self.assertEqual((g.owner[1], g.owner[6]), (1, 2))
        self.assertIsNone(g.trade)

    def test_failed_revalidation_no_money(self):
        g = self.trade_game()
        g.propose_trade(1, 2, [5], 0, [], 300)
        g.players[2].cash = 100                           # B spent the money meanwhile
        events = g.respond_trade(2, True)
        self.assertEqual((events[0]["kind"], events[0]["reason"]), ("trade_failed", "NO_MONEY"))
        self.assertEqual(g.owner[5], 1)

    def test_debt_proposer_recovers_through_trade(self):
        g = self.trade_game(dice=[(1, 2)])
        g.owner[39], g.houses[39] = 2, 5                  # Gulshan with a hotel: rent 2000
        g.players[1].pos = 36
        g.roll(1)                                         # 36 + 3 = 39
        self.assertEqual((g.phase, g.players[1].cash, g.creditor), ("debt", -500, {1: 2}))
        self.assertCode("NO_MONEY", g.propose_trade, 1, 2, [5], 10, [], 0)   # no cash to give
        g.propose_trade(1, 2, [5], 0, [], 600)            # sell the station to B for 600
        events = g.respond_trade(2, True)
        self.assertEqual(kinds(events), ["trade_done"])
        self.assertEqual(g.players[1].cash, 100)
        self.assertEqual(g.phase, "act")                  # out of debt
        self.assertEqual(g.creditor, {})

    def test_trade_during_auction_cannot_break_the_rules(self):
        """B accepts a trade AFTER bidding, then cannot pay the bid: B is settled like any debtor."""
        g = self.trade_game(dice=[(1, 2)])
        g.propose_trade(1, 2, list(BROWN), 0, [], 1400)
        g.players[1].pos = 10
        g.roll(1)                                         # 10 + 3 = 13 Nandi Bari, unowned
        g.decline(1)
        g.bid(2, 1500)                                    # B bids everything ...
        g.respond_trade(2, True)                          # ... then pays 1400 for A's brown squares
        g.pass_auction(1)
        events = g.pass_auction(3)                        # B wins but has only 100 left
        self.assertIn("auction_won", kinds(events))
        self.assertTrue(g.players[2].bankrupt or g.players[2].cash >= 0)
        self.assertEqual(g.phase, "act")


# ======================================================================== F3 supply
class SupplyTest(EngineTestCase):
    OTHERS = [6, 8, 9, 11, 13, 14, 16, 18, 19, 21, 23, 24, 26, 27, 29, 31, 32, 34, 37, 39]   # not brown

    def supply_game(self, dice=()):
        g = make_game(list(dice))
        give(g, 1, BROWN)
        return g

    def test_bank_starts_full(self):
        g = self.supply_game()
        self.assertEqual(g.snapshot()["bank"], {"houses": 32, "hotels": 12})

    def test_house_shortage(self):
        g = self.supply_game()
        give(g, 2, self.OTHERS[:8], houses=4)             # 8 x 4 = all 32 houses are on the board
        self.assertEqual(g.houses_in_bank(), 0)
        self.assertCode("HOUSE_SHORTAGE", g.build, 1, 1)
        g.houses[self.OTHERS[0]] = 3                      # one house returns to the bank
        g.build(1, 1)
        self.assertEqual(g.snapshot()["bank"], {"houses": 0, "hotels": 12})

    def test_hotel_shortage_and_hotel_returns_four_houses(self):
        g = self.supply_game()
        g.houses[1] = g.houses[3] = 4
        self.assertEqual(g.houses_in_bank(), 24)
        give(g, 2, self.OTHERS[:12], houses=5)            # all 12 hotels are on the board
        self.assertEqual(g.hotels_in_bank(), 0)
        self.assertCode("HOTEL_SHORTAGE", g.build, 1, 1)
        give(g, 2, self.OTHERS[:12], houses=0)
        g.build(1, 1)
        self.assertEqual(g.houses[1], 5)
        self.assertEqual((g.houses_in_bank(), g.hotels_in_bank()), (28, 11))   # 4 houses came back
        self.assertEqual(g.players[1].cash, 1450)

    def test_sell_hotel_normally(self):
        g = self.supply_game()
        g.houses[1] = g.houses[3] = 5
        events = g.sell_house(1, 1)
        self.assertEqual(g.houses[1], 4)
        self.assertEqual(first(events, "sell")["amount"], 25)
        self.assertEqual((g.houses_in_bank(), g.hotels_in_bank()), (28, 11))

    def test_sell_hotel_during_house_shortage(self):
        g = self.supply_game()
        g.houses[1] = g.houses[3] = 5
        give(g, 2, self.OTHERS[:7], houses=4)
        give(g, 2, self.OTHERS[7:8], houses=2)            # 30 houses on the board: bank has 2
        self.assertEqual(g.houses_in_bank(), 2)
        events = g.sell_house(1, 1)
        self.assertEqual(g.houses[1], 2)                  # hotel -> only 2 houses available
        self.assertEqual(g.players[1].cash, 1500 + 3 * 25)   # paid for 3 buildings
        self.assertEqual(first(events, "sell")["amount"], 75)
        self.assertIn("info", kinds(events))
        self.assertEqual((g.houses_in_bank(), g.hotels_in_bank()), (0, 11))
        g.sell_house(1, 3)                                # bank has no houses: hotel -> 0 houses
        self.assertEqual(g.houses[3], 0)
        self.assertEqual(g.players[1].cash, 1500 + 75 + 125)

    def test_auto_liquidation_uses_the_same_rule(self):
        g = make_game([(1, 1)])                           # A: 0 + 2 = Community Chest
        g.decks["community"] = [card(g, "community", "V09")]   # birthday: B must pay A 10
        give(g, 2, BROWN, houses=5)
        give(g, 1, self.OTHERS[:8], houses=4)             # no houses left in the bank
        g.players[2].cash = 0
        g.roll(1)
        self.assertEqual(g.houses[1] + g.houses[3], 5)    # one hotel sold straight down to 0
        self.assertEqual(g.players[2].cash, 125 - 10)
        self.assertFalse(g.players[2].bankrupt)


# ======================================================================== F4 creditor bankruptcy
class CreditorTest(EngineTestCase):
    def rent_debt_game(self, a_cash=1500):
        """A (current) lands on B's Gulshan hotel (rent 2000) and cannot pay."""
        g = make_game([(1, 2)], ("A", "B", "C"))
        give(g, 1, BROWN + (5,))
        give(g, 1, SKY, houses=1)
        g.mortgaged.add(1)
        hold_jail_card(g, 1, "chance", "S08")
        g.owner[39], g.houses[39] = 2, 5
        g.players[1].cash = a_cash
        g.players[1].pos = 36
        g.roll(1)                                         # 36 + 3 = 39
        return g

    def test_assets_and_cards_go_to_creditor_with_clawback(self):
        g = self.rent_debt_game()
        a, b, c = (g.players[i] for i in (1, 2, 3))
        self.assertEqual((a.cash, b.cash, g.creditor), (-500, 3500, {1: 2}))
        events = g.declare_bankruptcy(1)
        bk = first(events, "bankrupt")
        self.assertEqual((bk["pid"], bk["creditor"]), (1, 2))
        for t in BROWN + (5,) + SKY:
            self.assertEqual(g.owner[t], 2)
        self.assertIn(1, g.mortgaged)                     # mortgaged squares stay mortgaged
        self.assertEqual([g.houses[t] for t in SKY], [0, 0, 0])   # buildings were sold to the bank
        self.assertEqual([x["id"] for x in b.jail_cards], ["S08"])
        self.assertEqual((a.cash, a.jail_cards, a.bankrupt), (0, [], True))
        # Money check: B ends with its own 1500 + everything A really had (1500)
        # + the 3 house refunds (3 x 25). The rent above A's means is clawed back.
        self.assertEqual(b.cash, 1500 + 1500 + 75)
        self.assertEqual(total_cash(g), 3 * 1500 + 75)    # only the bank's house refunds are new money
        self.assertEqual(c.cash, 1500)
        self.assertEqual((g.current_pid(), g.phase), (2, "roll"))
        self.assertEqual(g.creditor, {})

    def test_positive_leftover_is_transferred(self):
        g = make_game([(1, 2)], ("A", "B", "C"))
        give(g, 1, SKY, houses=4)                         # 12 houses: 12 x 25 = 300 refund
        g.owner[39], g.houses[39] = 2, 5
        g.players[1].cash, g.players[1].pos = 1800, 36
        g.roll(1)                                         # 1800 - 2000 = -200
        g.declare_bankruptcy(1)                           # the player chose not to sell
        self.assertEqual(g.players[2].cash, 1500 + 2000 - 200 + 300)   # leftover 100 transferred

    def test_birthday_debtor_goes_bankrupt_to_current_player(self):
        g = make_game([(1, 1)], ("A", "B", "C"))          # A: 0 + 2 = Community Chest
        g.decks["community"] = [card(g, "community", "V09")]   # everybody pays A 10
        give(g, 2, (11,))
        g.mortgaged.add(11)                               # B has nothing left to sell
        g.players[2].cash = 4
        before = total_cash(g)
        events = g.roll(1)
        self.assertEqual(first(events, "bankrupt")["creditor"], 1)
        self.assertTrue(g.players[2].bankrupt)
        self.assertEqual(g.owner[11], 1)
        self.assertIn(11, g.mortgaged)
        self.assertEqual(g.players[1].cash, 1500 + 4 + 10)   # all of B's 4 + C's 10
        self.assertEqual(total_cash(g), before)           # clawback: no money created

    def test_clawback_never_makes_the_creditor_negative(self):
        g = self.rent_debt_game()
        g.players[2].cash = 100                           # pretend B spent the rent meanwhile
        g.declare_bankruptcy(1)
        self.assertEqual(g.players[2].cash, 0)

    # DH-20: every balance change in a bankruptcy is announced and the rent statistics follow it
    def test_clawback_is_announced_with_its_amount(self):
        g = self.rent_debt_game()                         # 1500 of the 2000 rent was real, 75 comes from houses
        events = g.declare_bankruptcy(1)
        self.assertEqual(kinds(events)[:3], ["collect", "clawback", "bankrupt"])
        refund, claw = events[:2]
        self.assertEqual((refund["to"], refund["amount"]), (1, 75))
        self.assertEqual((claw["frm"], claw["pid"], claw["amount"]), (2, 1, 425))
        self.assertEqual(g.players[2].cash, 3500 - claw["amount"])

    def test_clawback_event_reports_what_was_really_taken(self):
        g = self.rent_debt_game()
        g.players[2].cash = 100                           # B spent the rent meanwhile
        events = g.declare_bankruptcy(1)
        self.assertEqual(first(events, "clawback")["amount"], 100)
        g = self.rent_debt_game()
        g.players[2].cash = 0
        self.assertNotIn("clawback", kinds(g.declare_bankruptcy(1)))   # nothing taken, nothing announced

    def test_rent_statistics_exclude_the_unpaid_part(self):
        g = self.rent_debt_game()
        self.assertEqual(g.stats["players"]["1"]["rent_paid"], 2000)
        g.declare_bankruptcy(1)
        self.assertEqual(g.stats["players"]["1"]["rent_paid"], 1575)
        self.assertEqual(g.stats["players"]["2"]["rent_received"], 1575)

    def test_leftover_cash_is_announced(self):
        g = make_game([(1, 2)], ("A", "B", "C"))
        give(g, 1, SKY, houses=4)                         # refund 300 covers the debt of 200
        g.owner[39], g.houses[39] = 2, 5
        g.players[1].cash, g.players[1].pos = 1800, 36
        g.roll(1)
        events = g.declare_bankruptcy(1)
        self.assertNotIn("clawback", kinds(events))
        pay = first(events, "pay")
        self.assertEqual((pay["frm"], pay["to"], pay["amount"]), (1, 2, 100))
        self.assertEqual(g.stats["players"]["2"]["rent_received"], 2000)   # paid in full after all

    def test_several_creditors_are_each_told(self):
        g = make_game([(3, 4)], ("A", "B", "C"))
        g.decks["chance"] = [card(g, "chance", "S15")]
        give(g, 1, (1,))
        g.players[1].cash = 0
        g.roll(1)                                         # B and C are each credited 50
        self.assertEqual([g.players[i].cash for i in (1, 2, 3)], [-100, 1550, 1550])
        g.mortgage(1, 1)                                  # +30 repays part of the earliest charge
        events = g.declare_bankruptcy(1)
        claws = {e["frm"]: e["amount"] for e in events if e["kind"] == "clawback"}
        self.assertEqual(claws, {2: 20, 3: 50})
        self.assertEqual([g.players[i].cash for i in (2, 3)], [1530, 1500])
        self.assertEqual(g.stats["players"]["1"]["rent_paid"], 0)   # a card payment is not rent

    def test_claims_from_an_older_save_still_settle(self):
        g = self.rent_debt_game()
        saved = json.loads(json.dumps(g.to_dict()))
        saved["unfunded"] = {"1": [[2, 500]]}             # before DH-20 a claim was [recipient, amount]
        g2 = Game.from_dict(load_game_data(), saved)
        events = g2.declare_bankruptcy(1)
        self.assertEqual(first(events, "clawback")["amount"], 425)
        self.assertEqual(g2.players[2].cash, 3075)

    def test_debt_to_bank_frees_the_squares(self):
        g = make_game([(2, 2)], ("A", "B", "C"))          # A: 0 + 4 = Income Tax (200)
        give(g, 1, BROWN)
        g.mortgaged.add(1)
        give(g, 1, SKY, houses=2)
        hold_jail_card(g, 1, "community", "V05")
        g.players[1].cash = 100
        g.roll(1)
        self.assertEqual((g.players[1].cash, g.creditor), (-100, {1: None}))
        events = g.declare_bankruptcy(1)
        self.assertIsNone(first(events, "bankrupt")["creditor"])
        for t in BROWN + SKY:
            self.assertNotIn(t, g.owner)
            self.assertEqual(g.houses.get(t, 0), 0)
        self.assertEqual(g.mortgaged, set())
        self.assertEqual(g.decks["community"][-1]["id"], "V05")   # card back in its deck
        self.assertEqual(g.players[2].cash + g.players[3].cash, 3000)

    def test_voluntary_bankruptcy_with_cash_goes_to_bank(self):
        g = make_game([], ("A", "B", "C"))
        give(g, 1, (5,))
        g.creditor[1] = 2                                 # a stale entry must not matter
        events = g.declare_bankruptcy(1)
        self.assertIsNone(first(events, "bankrupt")["creditor"])
        self.assertNotIn(5, g.owner)
        self.assertEqual(g.players[2].cash, 1500)

    def test_creditor_forgotten_after_recovery(self):
        g = self.rent_debt_game(a_cash=1950)              # -50 after the rent
        self.assertEqual(g.creditor, {1: 2})
        g.mortgage(1, 5)                                  # +100
        self.assertEqual((g.phase, g.creditor), ("act", {}))


# ======================================================================== F5 save / load
class SaveLoadTest(EngineTestCase):
    def roundtrip(self, g):
        saved = json.loads(json.dumps(g.to_dict()))
        self.assertEqual(saved, g.to_dict())              # pure JSON: unchanged by a round trip
        g2 = Game.from_dict(load_game_data(), saved, dice=g._dice)
        self.assertEqual(g2.to_dict(), g.to_dict())
        return g2

    def test_contract_keys(self):
        d = make_game([]).to_dict()
        for key in ("schema", "players", "order", "next_pid", "owner", "houses", "mortgaged", "turn_idx",
                    "phase", "pending_buy", "last_dice", "doubles", "extra_roll", "round", "winner",
                    "max_rounds", "decks", "auction", "trade", "trade_seq", "stats", "creditor"):
            self.assertIn(key, d)
        self.assertEqual(d["schema"], 1)
        self.assertTrue(all(isinstance(c, str) for c in d["decks"]["chance"]))   # cards by id

    def test_round_limit_reports_last_played_round(self):
        g = make_game([])
        g.max_rounds = 1
        for pid in (1, 2):
            g.phase = "act"
            g.end_turn(pid)
        self.assertEqual((g.state, g.round), ("over", 1))

    def test_multi_recipient_shortfall_survives_resume(self):
        g = make_game([], ("A", "B", "C"))
        g.players[1].cash = 10
        g.rules["auction_seconds"] = 7
        for recipient in (2, 3):
            g._pay(g.players[1], g.players[recipient], 50, "", "")
        g._after_action(g.players[1])
        saved = json.loads(json.dumps(g.to_dict()))
        game = Game.from_dict(load_game_data(), saved)
        self.assertEqual(game.rules["auction_seconds"], 7)
        game.declare_bankruptcy(1)
        self.assertEqual([game.players[i].cash for i in (1, 2, 3)], [0, 1510, 1500])

    def test_lobby_roundtrip(self):
        g = Game(load_game_data(), rng=random.Random(5))
        g.add_player("রহিম")
        g.add_player("Karim")
        g2 = self.roundtrip(g)
        self.assertEqual(g2.state, "lobby")
        g2.add_player("Mitu")
        self.assertEqual(g2.next_pid, 4)

    def test_midgame_roundtrip(self):
        g = make_game([(3, 3), (1, 2), (2, 3)], ("A", "B", "C"))
        g.roll(1)                                         # A: 6 Ambarkhana (doubles)
        g.buy(1)
        g.roll(1)                                         # A: 9 Bandar Bazar
        g.buy(1)
        give(g, 1, (8, 5))
        g.build(1, 6)                                     # A owns the whole sky group now
        g.mortgage(1, 5)
        hold_jail_card(g, 2, "chance", "S08")
        g.players[3].in_jail, g.players[3].jail_turns, g.players[3].pos = True, 1, 10
        g2 = self.roundtrip(g)
        snap = g.snapshot()
        for p in snap["players"]:
            p["connected"] = False
        self.assertEqual(g2.snapshot(), snap)
        g.end_turn(1)
        g2.end_turn(1)                                    # both games continue identically
        self.assertEqual(g.to_dict(), g2.to_dict())

    def test_everyone_disconnected_after_load(self):
        g = make_game([])
        g2 = self.roundtrip(g)
        self.assertEqual([p.connected for p in g2.players.values()], [False, False])
        g2.set_connected(1, True)
        self.assertTrue(g2.players[1].connected)

    def test_mid_auction_roundtrip(self):
        g = make_game([(1, 2)], ("A", "B", "C"))
        g.roll(1)
        g.decline(1)
        g.bid(2, 70)
        g.pass_auction(3)
        g2 = self.roundtrip(g)
        self.assertEqual(g2.phase, "auction")
        self.assertEqual(g2.snapshot()["auction"], g.snapshot()["auction"])
        for game in (g, g2):
            game.bid(1, 80)
            events = game.pass_auction(2)
            self.assertEqual(first(events, "auction_won")["pid"], 1)
        self.assertEqual(g.to_dict(), g2.to_dict())

    def test_mid_trade_roundtrip(self):
        g = make_game([], ("A", "B"))
        give(g, 1, (5,))
        give(g, 2, (15,))
        g.propose_trade(1, 2, [5], 50, [15], 0)
        g2 = self.roundtrip(g)
        self.assertEqual(g2.snapshot()["trade"], g.snapshot()["trade"])
        for game in (g, g2):
            self.assertEqual(kinds(game.respond_trade(2, True)), ["trade_done"])
        self.assertEqual(g.to_dict(), g2.to_dict())
        self.assertEqual(g2.trade_seq, 1)

    def test_jail_card_and_debt_survive_roundtrip(self):
        g = make_game([(1, 2)], ("A", "B", "C"))
        hold_jail_card(g, 1, "community", "V05")
        g.owner[39], g.houses[39] = 2, 5
        g.players[1].pos = 36
        g.roll(1)                                         # A is now in debt to B
        g2 = self.roundtrip(g)
        self.assertEqual((g2.phase, g2.creditor), ("debt", {1: 2}))
        self.assertEqual(g2.players[1].jail_cards[0]["action"], "jail_free")   # full card rebuilt
        g2.declare_bankruptcy(1)
        self.assertEqual(g2.players[2].jail_cards[0]["id"], "V05")

    def test_game_over_roundtrip(self):
        g = make_game([])
        g.declare_bankruptcy(2)
        g2 = self.roundtrip(g)
        self.assertEqual((g2.state, g2.winner), ("over", 1))

    def test_bad_schema(self):
        d = make_game([]).to_dict()
        d["schema"] = 99
        with self.assertRaises(ValueError):
            Game.from_dict(load_game_data(), d)


# ======================================================================== F6 statistics
class StatsTest(EngineTestCase):
    def test_shape(self):
        g = make_game([])
        st = g.snapshot()["stats"]
        self.assertEqual(set(st["players"]), {"1", "2"})
        contract = {"rent_paid", "rent_received", "properties_bought", "auctions_won", "trades_done",
                    "jail_visits", "passed_go", "cards_drawn", "taxes_paid"}
        self.assertEqual(set(STAT_KEYS), contract)
        for counters in st["players"].values():
            self.assertEqual(counters, dict.fromkeys(contract, 0))
        self.assertEqual(st["landings"], [0] * 40)

    def test_card_move_counts_both_squares(self):
        g = make_game([(3, 4)])
        g.decks["chance"] = [card(g, "chance", "S01")]    # Chance: advance to Start
        g.roll(1)                                         # 0 + 7 = Chance -> Start
        st = g.snapshot()["stats"]
        self.assertEqual((st["landings"][7], st["landings"][0], sum(st["landings"])), (1, 1, 2))
        self.assertEqual(st["players"]["1"]["cards_drawn"], 1)
        self.assertEqual(st["players"]["1"]["passed_go"], 1)
        self.assertEqual(g.players[1].cash, 1700)

    def test_tax_and_jail(self):
        g = make_game([(1, 3), (2, 3)])
        g.roll(1)                                         # 0 + 4 = Income Tax (200)
        g.end_turn(1)
        g.players[2].pos = 25
        g.roll(2)                                         # 25 + 5 = Go to Jail -> jail (10)
        st = g.stats
        self.assertEqual(st["players"]["1"]["taxes_paid"], 200)
        self.assertEqual(st["players"]["2"]["jail_visits"], 1)
        self.assertEqual((st["landings"][4], st["landings"][30], st["landings"][10]), (1, 1, 1))

    def test_buy_auction_rent_trade_counters(self):
        g = make_game([(3, 3), (1, 2), (1, 2)])
        g.roll(1)                                         # A: 6 Ambarkhana
        g.buy(1)
        g.roll(1)                                         # A: 9 Bandar Bazar -> auction
        g.decline(1)
        g.bid(2, 120)                                     # the opening bid is the price (120)
        g.pass_auction(1)                                 # B wins
        g.end_turn(1)
        g.players[2].pos = 3
        g.roll(2)                                         # B: 6 -> rent 6 to A
        g.propose_trade(2, 1, [9], 0, [6], 0)
        g.respond_trade(1, True)
        pa, pb = g.stats["players"]["1"], g.stats["players"]["2"]
        self.assertEqual((pa["properties_bought"], pb["auctions_won"]), (1, 1))
        self.assertEqual((pb["rent_paid"], pa["rent_received"]), (6, 6))
        self.assertEqual((pa["trades_done"], pb["trades_done"]), (1, 1))


# ======================================================================== random games
def _bank_flow(events) -> int:
    """Money the players got from (+) or gave to (-) the bank, according to the events."""
    flow = 0
    for e in events:
        k = e["kind"]
        if k == "pay" and "to" not in e:
            flow -= e["amount"]
        elif k == "collect":
            flow += e["amount"]
        elif k in ("buy", "build", "unmortgage"):
            flow -= e["amount"]
        elif k in ("sell", "mortgage"):
            flow += e["amount"]
    return flow


def _cash_flow(events) -> Counter:
    """Each player's balance change, according to the events."""
    flow = Counter()
    for e in events:
        k = e["kind"]
        if k == "pay":
            flow[e["frm"]] -= e["amount"]
            flow[e.get("to")] += e["amount"]
        elif k == "collect":
            flow[e["to"]] += e["amount"]
        elif k == "clawback":
            flow[e["frm"]] -= e["amount"]
        elif k in ("buy", "build", "unmortgage"):
            flow[e["pid"]] -= e["amount"]
        elif k in ("sell", "mortgage"):
            flow[e["pid"]] += e["amount"]
        elif k == "trade_done":
            t = e["trade"]
            net = t["want_cash"] - t["give_cash"]
            flow[t["from"]] += net
            flow[t["to"]] -= net
    return flow


class RandomGameTest(EngineTestCase):
    """Plays many random games with random (often illegal) commands from every
    player and checks the invariants after each command."""

    # (starting cash, house supply, hotel supply): normal, poor (lots of debt),
    # rich with a tiny bank (lots of building and shortages)
    VARIANTS = ((1500, 32, 12), (500, 32, 12), (8000, 10, 3))

    def check_invariants(self, g):
        self.assertTrue(0 <= g.houses_in_bank() <= g.rules["house_supply"])
        self.assertTrue(0 <= g.hotels_in_bank() <= g.rules["hotel_supply"])
        cur = g.current_pid()
        for p in g.players.values():
            if p.bankrupt:
                self.assertEqual((p.cash, p.jail_cards), (0, []))
                self.assertNotIn(p.id, g.owner.values())
            elif p.id != cur:
                self.assertGreaterEqual(p.cash, 0)        # only the current player can be in debt
        for t, h in g.houses.items():
            if h:
                self.assertIn(t, g.owner)
                self.assertNotIn(t, g.mortgaged)          # built groups are never mortgaged
        for t in g.mortgaged:
            self.assertIn(t, g.owner)
        if g.state == "playing":
            self.assertEqual(g.phase == "auction", g.auction is not None)
        else:
            self.assertIsNone(g.auction)
            self.assertIsNone(g.trade)
        if g.trade is not None:
            self.assertEqual(g.trade["from"], cur)
            self.assertFalse(g.players[g.trade["to"]].bankrupt)
        held = [c["id"] for p in g.players.values() for c in p.jail_cards]
        in_decks = [c["id"] for d in g.decks.values() for c in d]
        self.assertEqual(sorted(held + in_decks), self.all_cards)   # every card exactly once

    def random_command(self, g, rng):
        pids = list(g.players)
        cur = g.current_pid()
        anyone = rng.choice(pids)
        mine = [t for t, o in g.owner.items() if o == cur] or [rng.randrange(40)]
        theirs = [t for t, o in g.owner.items() if o == anyone]
        full_groups = [t for t in mine if g.tiles[t]["type"] == "property"
                       and g.owns_group(cur, g.tiles[t]["group"])] or mine

        def some(tiles):
            return rng.sample(tiles, rng.randint(0, min(2, len(tiles))))

        if g.auction is not None and rng.random() < 0.85:
            who = rng.choice(g.auction["participants"])
            r = rng.random()
            if r < 0.5:
                return lambda: g.bid(who, g.snapshot()["auction"]["min_next"] + rng.choice([0, 0, 10, 90]))
            if r < 0.95:
                return lambda: g.pass_auction(who)
            return g.close_auction
        if g.trade is not None and rng.random() < 0.5:
            to = g.trade["to"] if rng.random() < 0.9 else anyone
            return lambda: g.respond_trade(to, rng.random() < 0.7)
        menu = [
            (8 if g.phase == "roll" else 1, lambda: g.roll(cur)),
            (4 if g.phase == "buy" else 1, lambda: g.buy(cur)),
            (3 if g.phase == "buy" else 1, lambda: g.decline(cur)),
            (5 if g.phase == "act" else 1, lambda: g.end_turn(cur)),
            (4, lambda: g.build(cur, rng.choice(full_groups))),
            (1, lambda: g.sell_house(cur, rng.choice(full_groups))),
            (3 if g.phase == "debt" else 1, lambda: g.mortgage(cur, rng.choice(mine))),
            (1, lambda: g.unmortgage(cur, rng.choice(mine))),
            (1, lambda: g.pay_bail(cur)),
            (1, lambda: g.use_card(cur)),
            (1.5, lambda: g.propose_trade(cur, anyone, some(mine), rng.choice([0, 0, 50, 5000]),
                                          some(theirs), rng.choice([0, 0, 100]))),
            (0.5, lambda: g.cancel_trade(anyone)),
            (0.5, lambda: g.respond_trade(anyone, True)),
            (3 if g.phase == "debt" else 0.3, lambda: g.auto_finish_turn(cur)),
            (0.5, lambda: g.bid(anyone, rng.choice([5, 10, 60]))),
            (0.3, lambda: g.pass_auction(anyone)),
            (0.2, g.close_auction),
            (0.03, lambda: g.declare_bankruptcy(anyone)),
        ]
        return rng.choices([m[1] for m in menu], weights=[m[0] for m in menu])[0]

    def test_random_games_keep_invariants_and_round_trip(self):
        self.all_cards = sorted(c["id"] for deck in load_game_data()["cards"].values() for c in deck)
        seen = set()
        for seed in range(15):
            rng = random.Random(seed)
            data = load_game_data()
            rules = data["rules"]
            rules["starting_cash"], rules["house_supply"], rules["hotel_supply"] = self.VARIANTS[seed % 3]
            g = Game(data, rng=random.Random(seed + 100), max_rounds=25)
            for name in ("A", "B", "C", "D")[: 2 + seed % 3]:
                g.add_player(name)
            g.start()
            for step in range(2500):
                if g.state != "playing":
                    break
                before = g.to_dict()
                cash_before = total_cash(g)
                cash_each = {p.id: p.cash for p in g.players.values()}
                try:
                    events = self.random_command(g, rng)()
                except GameError as e:
                    self.assertIn(e.code, ALL_CODES)
                    self.assertTrue(e.en and e.bn)
                    self.assertEqual(g.to_dict(), before, f"{e.code} changed the state")   # errors change nothing
                    self.assertEqual(g._events, [])
                    continue
                for ev in events:
                    self.assertIn(ev["kind"], EVENT_FIELDS)
                    for f in ("bn", "en") + EVENT_FIELDS[ev["kind"]]:
                        self.assertIn(f, ev, ev["kind"])
                    seen.add(ev["kind"])
                json.dumps(events)                        # events must be JSON-serialisable
                messy = any(ev["kind"] == "bankrupt" or "auto-liquidated" in ev["en"] for ev in events)
                if not messy:                             # money is conserved apart from the bank
                    self.assertEqual(total_cash(g) - cash_before, _bank_flow(events), kinds(events))
                explained = _cash_flow(events)
                for p in g.players.values():
                    if not p.bankrupt and not any("auto-liquidated" in ev["en"] and ev.get("pid") == p.id
                                                  for ev in events):
                        self.assertEqual(p.cash - cash_each[p.id], explained[p.id], (p.name, events))
                self.check_invariants(g)
                snap = json.dumps(g.snapshot(), ensure_ascii=False).encode("utf-8")
                self.assertLess(len(snap), 32 * 1024)     # PLAN section 9: STATE must stay small
                if step % 10 == 0:
                    g2 = Game.from_dict(data, json.loads(json.dumps(g.to_dict())))
                    self.assertEqual(g2.to_dict(), g.to_dict())
        for kind in ("auction_won", "auction_none", "trade_done", "trade_rejected", "trade_cancelled",
                     "bankrupt", "debt", "build", "sell", "game_over"):
            self.assertIn(kind, seen)                     # the random games really used the features


class UnmortgageCostTest(EngineTestCase):
    """Regression (Lead, 2026-12-15): math.ceil(100 * 1.1) gave 111, charging 1 taka too much."""

    def test_exact_ten_percent(self):
        from engine import Game
        import json, os
        here = os.path.dirname(os.path.abspath(__file__))
        data = json.load(open(os.path.join(here, "..", "data", "game_data.json"), encoding="utf-8"))
        g = Game(data)
        for tid, t in enumerate(g.tiles):
            if "price" not in t or t.get("type") not in ("property", "rail", "utility"):
                continue
            value = int(t["price"] * g.rules["mortgage_ratio"])
            self.assertEqual(g.unmortgage_cost(tid), value + (value + 9) // 10, t["en"])
        rail = next(i for i, t in enumerate(g.tiles) if t.get("type") == "rail")
        self.assertEqual(g.unmortgage_cost(rail), 110)            # 100 mortgage -> 110, not 111


if __name__ == "__main__":
    unittest.main()
