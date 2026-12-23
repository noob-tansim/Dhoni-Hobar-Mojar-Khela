"""
engine.py - the rules of ধনী হবার মজার খেলা (pure game logic, NO networking).

The server owns exactly one Game object and is the only thing that changes it
("authoritative server"). Clients never compute results themselves; they send
commands, and the server answers with events + a full state snapshot.

Every public action method:
  * checks that the action is legal (raises GameError otherwise)
  * changes the state
  * returns a list of events: {"kind", "bn", "en", ...} that the server broadcasts

Turn phases for the current player
  roll    -> must roll the dice (in jail: may also pay bail / use card first)
  buy     -> landed on an unowned property: BUY or DECLINE
  auction -> the declined square is auctioned (নিলাম); ANY player may BID or PASS
  debt    -> cash is negative: SELL_HOUSE / MORTGAGE / trade until cash >= 0, or BANKRUPT
  act     -> may BUILD / SELL / MORTGAGE / UNMORTGAGE, then END_TURN

Version 2 adds: auctions, trading (লেনদেন), a limited supply of houses/hotels,
bankruptcy to a creditor, save/load (to_dict / from_dict) and statistics.

The engine is deliberately NOT thread-safe and knows nothing about sockets:
the server calls it while holding one lock, so only one command runs at a time.
"""
from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field

from common import bn_digits, taka

PURCHASABLE = ("property", "rail", "utility")
BOARD_SIZE = 40
SAVE_SCHEMA = 1                     # version of the to_dict() format

# Rules added in data_version 2. An older data file lacks them, so these
# defaults are used; values in data/game_data.json always win.
RULE_DEFAULTS_V2 = {
    "auction_enabled": True, "auction_seconds": 15, "auction_extend_seconds": 6,
    "auction_min_increment": 10, "trade_enabled": True,
    "house_supply": 32, "hotel_supply": 12,
}

# Per-player statistics. rent_paid, rent_received and taxes_paid are amounts
# of money; all the others are counts.
STAT_KEYS = ("rent_paid", "rent_received", "properties_bought", "auctions_won",
             "trades_done", "jail_visits", "passed_go", "cards_drawn", "taxes_paid")


class GameError(Exception):
    def __init__(self, code: str, en: str, bn: str = ""):
        super().__init__(en)
        self.code, self.en, self.bn = code, en, bn or en


def _is_int(x) -> bool:
    """True for real integers. (bool is a subclass of int in Python, but True is not a number of taka.)"""
    return isinstance(x, int) and not isinstance(x, bool)


@dataclass
class Player:
    id: int
    name: str
    token: int                    # index into data["tokens"]
    cash: int = 0
    pos: int = 0
    in_jail: bool = False
    jail_turns: int = 0
    jail_cards: list = field(default_factory=list)   # card dicts kept by the player
    bankrupt: bool = False
    connected: bool = True


class Game:
    def __init__(self, data: dict, rng: random.Random | None = None, dice=None,
                 max_rounds: int = 0):
        self.data = data
        self.rules = {**RULE_DEFAULTS_V2, **data["rules"]}
        self.tiles = data["tiles"]
        self.groups = data["groups"]
        self.rng = rng or random.Random()
        self._dice = dice or (lambda: (self.rng.randint(1, 6), self.rng.randint(1, 6)))
        self.max_rounds = max_rounds          # 0 = play until one player is left

        self.state = "lobby"                  # lobby | playing | over
        self.players: dict[int, Player] = {}
        self.order: list[int] = []            # turn order (player ids)
        self.next_pid = 1
        self.owner: dict[int, int] = {}       # tile id -> player id
        self.houses: dict[int, int] = {}      # tile id -> 0..5 (5 = hotel)
        self.mortgaged: set[int] = set()
        self.turn_idx = 0
        self.phase = None
        self.pending_buy: int | None = None
        self.last_dice: tuple[int, int] | None = None
        self.doubles = 0
        self.extra_roll = False
        self.round = 1
        self.roll_no = 0
        # Portions of payments credited in advance: debtor id -> [(recipient, amount, is rent)].
        # A card can pay several people.
        self.unfunded: dict[int, list[tuple[int | None, int, bool]]] = {}
        self.winner: int | None = None
        self.decks = {name: list(cards) for name, cards in data["cards"].items()}
        for deck in self.decks.values():
            self.rng.shuffle(deck)
        # ---- version 2 state
        self.auction: dict | None = None      # the open auction, see _start_auction()
        self.trade: dict | None = None        # the open trade offer, see propose_trade()
        self.trade_seq = 0                    # id of the last trade offer
        self.creditor: dict[int, int | None] = {}   # debtor id -> who they owe (None = bank)
        self.stats = {"players": {}, "landings": [0] * BOARD_SIZE}
        self._events: list[dict] = []

    # ------------------------------------------------------------------ helpers
    def _emit(self, kind: str, bn: str, en: str, **extra):
        self._events.append({"kind": kind, "bn": bn, "en": en, **extra})

    def _flush(self) -> list[dict]:
        ev, self._events = self._events, []
        return ev

    def current_pid(self) -> int | None:
        if self.state != "playing" or not self.order:
            return None
        return self.order[self.turn_idx]

    def _p(self, pid: int) -> Player:
        if pid not in self.players:
            raise GameError("NO_PLAYER", "Unknown player", "খেলোয়াড় পাওয়া যায়নি")
        return self.players[pid]

    def _require_turn(self, pid: int, phases: tuple = ()) -> Player:
        if self.state != "playing":
            raise GameError("NOT_PLAYING", "The game is not running", "খেলা চলছে না")
        if pid != self.current_pid():
            raise GameError("NOT_YOUR_TURN", "It is not your turn", "এখন আপনার চাল নয়")
        if phases and self.phase not in phases:
            raise GameError("WRONG_PHASE", f"Not allowed now (phase: {self.phase})",
                            f"এখন এটি করা যাবে না (ধাপ: {self.phase})")
        return self.players[pid]

    def _tile(self, tid: int) -> dict:
        if not _is_int(tid) or not 0 <= tid < BOARD_SIZE:
            raise GameError("BAD_TILE", "Invalid square number", "ভুল ঘর নম্বর")
        return self.tiles[tid]

    def active_players(self) -> list[Player]:
        return [self.players[i] for i in self.order if not self.players[i].bankrupt]

    def group_tiles(self, group: str) -> list[int]:
        return [t["id"] for t in self.tiles if t.get("group") == group]

    def owns_group(self, pid: int, group: str) -> bool:
        return all(self.owner.get(t) == pid for t in self.group_tiles(group))

    def _group_has_buildings(self, tid: int) -> bool:
        t = self.tiles[tid]
        return t["type"] == "property" and any(self.houses.get(g, 0) for g in self.group_tiles(t["group"]))

    def net_worth(self, pid: int) -> int:
        p = self.players[pid]
        total = p.cash
        for tid, owner in self.owner.items():
            if owner != pid:
                continue
            t = self.tiles[tid]
            total += t["price"] // 2 if tid in self.mortgaged else t["price"]
            if t["type"] == "property":
                total += self.houses.get(tid, 0) * self.groups[t["group"]]["house_cost"]
        return total

    def _stat(self, pid: int, key: str, n: int = 1):
        self.stats["players"][str(pid)][key] += n

    # ------------------------------------------------------------------ lobby
    def add_player(self, name: str) -> int:
        if self.state != "lobby":
            raise GameError("GAME_STARTED", "Game already started", "খেলা ইতিমধ্যে শুরু হয়েছে")
        if len(self.players) >= self.rules["max_players"]:
            raise GameError("ROOM_FULL", "Room is full", "রুম পূর্ণ")
        used = {p.token for p in self.players.values()}
        token = next(i for i in range(len(self.data["tokens"])) if i not in used)
        pid = self.next_pid
        self.next_pid += 1
        self.players[pid] = Player(pid, name, token, cash=self.rules["starting_cash"])
        self.order.append(pid)
        self.stats["players"][str(pid)] = dict.fromkeys(STAT_KEYS, 0)
        return pid

    def remove_player(self, pid: int):
        if self.state == "lobby" and pid in self.players:
            del self.players[pid]
            self.order.remove(pid)
            self.stats["players"].pop(str(pid), None)

    def start(self) -> list[dict]:
        if self.state != "lobby":
            raise GameError("GAME_STARTED", "Game already started", "খেলা ইতিমধ্যে শুরু হয়েছে")
        if len(self.players) < self.rules["min_players"]:
            raise GameError("NOT_ENOUGH_PLAYERS", "Need at least 2 players",
                            "কমপক্ষে ২ জন খেলোয়াড় প্রয়োজন")
        self.rng.shuffle(self.order)
        self.state, self.turn_idx, self.phase = "playing", 0, "roll"
        names = ", ".join(self.players[i].name for i in self.order)
        self._emit("start", f"খেলা শুরু! চালের ক্রম: {names}", f"Game started! Turn order: {names}")
        self._announce_turn()
        return self._flush()

    def set_connected(self, pid: int, connected: bool):
        if pid in self.players:
            self.players[pid].connected = connected

    # ------------------------------------------------------------------ money
    def _pay(self, p: Player, to: Player | None, amount: int, why_bn: str, why_en: str, rent=False):
        """Move money. `to=None` means the bank. Cash may go negative (debt)."""
        if amount <= 0:
            return
        was_solvent = p.cash >= 0
        shortfall = max(0, amount - max(0, p.cash))
        if shortfall:
            self.unfunded.setdefault(p.id, []).append((to.id if to else None, shortfall, rent))
        p.cash -= amount
        if to is not None:
            to.cash += amount
            self._emit("pay", f"{p.name} {to.name}-কে {taka(amount)} দিলেন ({why_bn})",
                       f"{p.name} paid {taka(amount, 'en')} to {to.name} ({why_en})",
                       frm=p.id, to=to.id, amount=amount)
        else:
            self._emit("pay", f"{p.name} ব্যাংককে {taka(amount)} দিলেন ({why_bn})",
                       f"{p.name} paid {taka(amount, 'en')} to the bank ({why_en})",
                       frm=p.id, amount=amount)
        if was_solvent and p.cash < 0:
            # The receiver got the FULL amount, but the payer could not really
            # afford it. Remember the creditor: if the payer goes bankrupt, the
            # creditor takes their assets and gives back the shortfall (clawback).
            self.creditor[p.id] = to.id if to is not None else None
        if p.cash < 0 and p.id != self.current_pid():
            # Someone paying outside their own turn (e.g. birthday card): settle automatically.
            self._auto_liquidate(p)
            if p.cash < 0:
                self._bankrupt(p)

    def _receive(self, p: Player, amount: int, why_bn: str, why_en: str):
        p.cash += amount
        self._emit("collect", f"{p.name} ব্যাংক থেকে {taka(amount)} পেলেন ({why_bn})",
                   f"{p.name} received {taka(amount, 'en')} from the bank ({why_en})",
                   to=p.id, amount=amount)

    # ------------------------------------------------------------------ movement
    def _arrive(self, p: Player):
        """Statistics: the token ended a movement on p.pos (dice, card or jail move)."""
        self.stats["landings"][p.pos] += 1

    def _collect_go(self, p: Player):
        self._stat(p.id, "passed_go")
        self._receive(p, self.rules["go_salary"], "যাত্রা শুরু পার হওয়ার ভাতা", "passed Start")

    def _move_by(self, p: Player, steps: int, dice_total: int):
        old = p.pos
        p.pos = (p.pos + steps) % BOARD_SIZE
        self._emit("move", f"{p.name} {bn_digits(steps)} ঘর এগিয়ে '{self.tiles[p.pos]['bn']}'-এ গেলেন",
                   f"{p.name} moved {steps} squares to {self.tiles[p.pos]['en']}",
                   pid=p.id, frm=old, to=p.pos)
        self._arrive(p)
        if old + steps >= BOARD_SIZE:          # passed or landed on Start
            self._collect_go(p)
        self._land(p, dice_total)

    def _move_to(self, p: Player, target: int, dice_total: int, collect_go=True, **land_kw):
        old = p.pos
        p.pos = target
        self._emit("move", f"{p.name} '{self.tiles[target]['bn']}'-এ গেলেন",
                   f"{p.name} moved to {self.tiles[target]['en']}", pid=p.id, frm=old, to=target)
        self._arrive(p)
        if collect_go and target < old:        # wrapped around the board
            self._collect_go(p)
        self._land(p, dice_total, **land_kw)

    def _send_to_jail(self, p: Player):
        p.pos, p.in_jail, p.jail_turns = self.rules["jail_index"], True, 0
        self.extra_roll, self.doubles = False, 0
        self._stat(p.id, "jail_visits")
        self._arrive(p)
        self._emit("jail", f"{p.name} জেলখানায় গেলেন!", f"{p.name} was sent to jail!", pid=p.id)

    # ------------------------------------------------------------------ landing
    def rent_for(self, tid: int, dice_total: int, util_mult: int | None = None) -> int:
        t = self.tiles[tid]
        owner = self.owner[tid]
        if t["type"] == "property":
            h = self.houses.get(tid, 0)
            if h == 0:
                base = t["rent"][0]
                if self.rules["double_rent_on_full_group"] and self.owns_group(owner, t["group"]):
                    base *= 2
                return base
            return t["rent"][h]
        if t["type"] == "rail":
            n = sum(1 for x in self.tiles if x["type"] == "rail" and self.owner.get(x["id"]) == owner)
            return self.rules["rail_rent"][n - 1]
        if t["type"] == "utility":
            n = sum(1 for x in self.tiles if x["type"] == "utility" and self.owner.get(x["id"]) == owner)
            mult = util_mult or self.rules["utility_multiplier"][n - 1]
            return dice_total * mult
        return 0

    def _land(self, p: Player, dice_total: int, rent_mult: int = 1, util_mult: int | None = None):
        t = self.tiles[p.pos]
        kind = t["type"]
        if kind in PURCHASABLE:
            owner = self.owner.get(t["id"])
            if owner is None:
                self.pending_buy = t["id"]
                self._emit("offer", f"'{t['bn']}' কারো নয় — দাম {taka(t['price'])}। কিনবেন?",
                           f"{t['en']} is unowned — price {taka(t['price'], 'en')}. Buy it?",
                           pid=p.id, tile=t["id"])
            elif owner == p.id:
                self._emit("info", f"'{t['bn']}' আপনার নিজের জমি", f"{t['en']} is your own property")
            elif t["id"] in self.mortgaged:
                self._emit("info", f"'{t['bn']}' বন্ধক রাখা — ভাড়া লাগবে না",
                           f"{t['en']} is mortgaged — no rent")
            else:
                if util_mult:  # card: roll again and pay 10x
                    d = self._dice()
                    dice_total = d[0] + d[1]
                    self._emit("dice", f"সেবার ভাড়ার জন্য ছক্কা: {bn_digits(d[0])} + {bn_digits(d[1])}",
                               f"Dice for utility rent: {d[0]} + {d[1]}", dice=list(d))
                rent = self.rent_for(t["id"], dice_total, util_mult) * rent_mult
                self._stat(p.id, "rent_paid", rent)
                self._stat(owner, "rent_received", rent)
                self._pay(p, self.players[owner], rent, f"'{t['bn']}'-এর ভাড়া", f"rent for {t['en']}",
                          rent=True)
        elif kind == "tax":
            self._stat(p.id, "taxes_paid", t["amount"])
            self._pay(p, None, t["amount"], t["bn"], t["en"])
        elif kind in ("chance", "community"):
            self._draw_card(p, kind, dice_total)
        elif kind == "gotojail":
            self._send_to_jail(p)
        elif kind == "jail":
            self._emit("info", f"{p.name} জেলখানা দেখতে এসেছেন", f"{p.name} is just visiting the jail")
        elif kind == "parking":
            self._emit("info", f"{p.name} বিশ্রামাগারে বিশ্রাম নিচ্ছেন", f"{p.name} rests at the Rest House")

    # ------------------------------------------------------------------ cards
    def _draw_card(self, p: Player, deck_name: str, dice_total: int):
        deck = self.decks[deck_name]
        # Choose on the server at draw time, even when resuming a saved deck.
        card = deck.pop(self.rng.randrange(len(deck)))
        self._stat(p.id, "cards_drawn")
        deck_bn = "সুযোগ গ্রহণ" if deck_name == "chance" else "ভাগ্য পরীক্ষা"
        self._emit("card", f"{deck_bn}: {card['bn']}", f"{deck_name.title()}: {card['en']}",
                   pid=p.id, card=card["id"], deck=deck_name)
        a = card["action"]
        if a == "jail_free":
            p.jail_cards.append({"deck": deck_name, **card})    # leaves the deck until used
            return
        deck.append(card)                                        # eligible for the next draw
        if a == "advance_to":
            self._move_to(p, card["target"], dice_total)
        elif a == "nearest_rail":
            self._move_to(p, self._nearest(p.pos, "rail"), dice_total, rent_mult=2)
        elif a == "nearest_utility":
            self._move_to(p, self._nearest(p.pos, "utility"), dice_total, util_mult=10)
        elif a == "move_back":
            old = p.pos
            p.pos = (p.pos - card["steps"]) % BOARD_SIZE
            self._emit("move", f"{p.name} '{self.tiles[p.pos]['bn']}'-এ পিছিয়ে গেলেন",
                       f"{p.name} moved back to {self.tiles[p.pos]['en']}", pid=p.id, frm=old, to=p.pos)
            self._arrive(p)
            self._land(p, dice_total)
        elif a == "go_to_jail":
            self._send_to_jail(p)
        elif a == "collect":
            self._receive(p, card["amount"], "কার্ড", "card")
        elif a == "pay":
            self._pay(p, None, card["amount"], "কার্ড", "card")
        elif a == "repairs":
            n_house = sum(h for t, h in self.houses.items() if self.owner.get(t) == p.id and h < 5)
            n_hotel = sum(1 for t, h in self.houses.items() if self.owner.get(t) == p.id and h == 5)
            self._pay(p, None, n_house * card["per_house"] + n_hotel * card["per_hotel"],
                      "মেরামত", "repairs")
        elif a == "pay_each":
            for q in self.active_players():
                if q.id != p.id:
                    self._pay(p, q, card["amount"], "কার্ড", "card")
        elif a == "collect_each":
            for q in self.active_players():
                if q.id != p.id:
                    self._pay(q, p, card["amount"], "কার্ড", "card")

    def _nearest(self, pos: int, kind: str) -> int:
        for step in range(1, BOARD_SIZE + 1):
            tid = (pos + step) % BOARD_SIZE
            if self.tiles[tid]["type"] == kind:
                return tid
        raise RuntimeError("board has no " + kind)

    # ------------------------------------------------------------------ turn flow
    def _after_action(self, p: Player):
        """Decide the next phase for the current player."""
        if self.state != "playing" or p.bankrupt:
            return
        if p.cash >= 0:
            self.unfunded.pop(p.id, None)
            self.creditor.pop(p.id, None)     # debt is paid off: nobody to give assets to
        if self.pending_buy is not None:
            self.phase = "buy"
        elif p.cash < 0:
            self.phase = "debt"
            self._emit("debt", f"{p.name}-এর টাকা ঋণাত্মক ({taka(p.cash)})। বাড়ি বিক্রি বা জমি বন্ধক দিন।",
                       f"{p.name} is in debt ({taka(p.cash, 'en')}). Sell houses or mortgage.", pid=p.id)
        elif self.extra_roll and not p.in_jail:
            self.phase = "roll"
            self._emit("info", f"{p.name} জোড়া পেয়েছেন — আবার চালুন!", f"{p.name} rolled doubles — roll again!")
        else:
            self.phase = "act"

    def _announce_turn(self):
        p = self.players[self.current_pid()]
        self._emit("turn", f"এখন {p.name}-এর চাল (রাউন্ড {bn_digits(self.round)})",
                   f"It is {p.name}'s turn (round {self.round})", pid=p.id)

    def _next_turn(self):
        self._cancel_trade("turn_end")         # an offer is only valid during the proposer's turn
        self.doubles, self.extra_roll, self.pending_buy = 0, False, None
        if self._check_game_over():
            return
        n = len(self.order)
        for _ in range(n):
            self.turn_idx = (self.turn_idx + 1) % n
            if self.turn_idx == 0:
                if self.max_rounds and self.round >= self.max_rounds:
                    self._finish_by_net_worth()
                    return
                self.round += 1
            if not self.players[self.order[self.turn_idx]].bankrupt:
                break
        self.phase = "roll"
        self._announce_turn()

    def _close_open_offers(self):
        """The game has ended: an open auction or trade can no longer happen."""
        self.auction = None
        self.pending_buy = None
        self._cancel_trade("game_over")

    def _check_game_over(self) -> bool:
        alive = self.active_players()
        if len(alive) <= 1 and self.state == "playing":
            self._close_open_offers()
            self.state, self.phase = "over", None
            self.winner = alive[0].id if alive else None
            if alive:
                self._emit("game_over", f"খেলা শেষ! বিজয়ী: {alive[0].name}",
                           f"Game over! Winner: {alive[0].name}", winner=self.winner)
            return True
        return False

    def _finish_by_net_worth(self):
        self._close_open_offers()
        best = max(self.active_players(), key=lambda q: self.net_worth(q.id))
        self.state, self.phase, self.winner = "over", None, best.id
        self._emit("game_over",
                   f"রাউন্ড শেষ! সবচেয়ে বেশি সম্পদ: {best.name} ({taka(self.net_worth(best.id))}) — বিজয়ী!",
                   f"Round limit reached. Richest player {best.name} "
                   f"({taka(self.net_worth(best.id), 'en')}) wins!", winner=best.id)

    # ------------------------------------------------------------------ public actions
    def roll(self, pid: int) -> list[dict]:
        p = self._require_turn(pid, ("roll",))
        d1, d2 = self._dice()
        self.roll_no += 1
        self.last_dice = (d1, d2)
        doubles = d1 == d2
        self._emit("dice", f"{p.name} ছক্কা চাললেন: {bn_digits(d1)} + {bn_digits(d2)}"
                           + (" (জোড়া!)" if doubles else ""),
                   f"{p.name} rolled {d1} + {d2}" + (" (doubles!)" if doubles else ""),
                   pid=pid, dice=[d1, d2])
        if p.in_jail:
            self.extra_roll = False          # leaving jail never gives an extra roll
            if doubles:
                p.in_jail, p.jail_turns = False, 0
                self._emit("info", f"{p.name} জোড়া পেয়ে জেল থেকে মুক্ত!", f"{p.name} rolled doubles and leaves jail!")
            else:
                p.jail_turns += 1
                if p.jail_turns >= self.rules["max_jail_turns"]:
                    self._pay(p, None, self.rules["jail_bail"], "জামিন", "bail")
                    p.in_jail, p.jail_turns = False, 0
                else:
                    self._emit("info", f"{p.name} জেলেই থাকলেন", f"{p.name} stays in jail")
                    self.phase = "act"
                    return self._flush()
        else:
            if doubles:
                self.doubles += 1
                if self.doubles >= self.rules["max_doubles_before_jail"]:
                    self._emit("info", "পরপর ৩ বার জোড়া!", "Three doubles in a row!")
                    self._send_to_jail(p)
                    self.phase = "act"
                    return self._flush()
            self.extra_roll = doubles
        self._move_by(p, d1 + d2, d1 + d2)
        self._after_action(p)
        return self._flush()

    def buy(self, pid: int) -> list[dict]:
        p = self._require_turn(pid, ("buy",))
        t = self.tiles[self.pending_buy]
        if p.cash < t["price"]:
            raise GameError("NO_MONEY", "Not enough cash", "যথেষ্ট টাকা নেই")
        p.cash -= t["price"]
        self.owner[t["id"]] = pid
        self.houses.setdefault(t["id"], 0)
        self.pending_buy = None
        self._stat(pid, "properties_bought")
        self._emit("buy", f"{p.name} '{t['bn']}' কিনলেন {taka(t['price'])} দিয়ে",
                   f"{p.name} bought {t['en']} for {taka(t['price'], 'en')}",
                   pid=pid, tile=t["id"], amount=t["price"])
        self._after_action(p)
        return self._flush()

    def decline(self, pid: int) -> list[dict]:
        p = self._require_turn(pid, ("buy",))
        t = self.tiles[self.pending_buy]
        self.pending_buy = None
        self._emit("info", f"{p.name} '{t['bn']}' কিনলেন না", f"{p.name} declined {t['en']}")
        if self.rules["auction_enabled"]:
            self._start_auction(p, t["id"])   # the square is not wasted: everyone may bid
        else:
            self._after_action(p)             # v1 rule: the square simply stays unowned
        return self._flush()

    def end_turn(self, pid: int) -> list[dict]:
        self._require_turn(pid, ("act",))
        self._next_turn()
        return self._flush()

    def pay_bail(self, pid: int) -> list[dict]:
        p = self._require_turn(pid, ("roll",))
        if not p.in_jail:
            raise GameError("NOT_IN_JAIL", "You are not in jail", "আপনি জেলে নেই")
        if p.cash < self.rules["jail_bail"]:
            raise GameError("NO_MONEY", "Not enough cash", "যথেষ্ট টাকা নেই")
        self._pay(p, None, self.rules["jail_bail"], "জামিন", "bail")
        p.in_jail, p.jail_turns = False, 0
        return self._flush()

    def use_card(self, pid: int) -> list[dict]:
        p = self._require_turn(pid, ("roll",))
        if not p.in_jail or not p.jail_cards:
            raise GameError("NO_CARD", "No jail card to use", "জেলমুক্তি কার্ড নেই")
        card = p.jail_cards.pop()
        self.decks[card["deck"]].append({k: v for k, v in card.items() if k != "deck"})
        p.in_jail, p.jail_turns = False, 0
        self._emit("info", f"{p.name} জেলমুক্তি কার্ড ব্যবহার করলেন", f"{p.name} used a get-out-of-jail card")
        return self._flush()

    def _own_property(self, pid: int, tid: int) -> dict:
        t = self._tile(tid)
        if self.owner.get(tid) != pid:
            raise GameError("NOT_OWNER", "You do not own that square", "এই জমি আপনার নয়")
        return t

    # ------------------------------------------------------------------ buildings (F3 supply)
    def houses_in_bank(self) -> int:
        """Houses the bank still has. DERIVED from the board, never stored, so it cannot drift."""
        return self.rules["house_supply"] - sum(h for h in self.houses.values() if 1 <= h <= 4)

    def hotels_in_bank(self) -> int:
        return self.rules["hotel_supply"] - sum(1 for h in self.houses.values() if h == 5)

    def build(self, pid: int, tid: int) -> list[dict]:
        p = self._require_turn(pid, ("roll", "act"))
        t = self._own_property(pid, tid)
        if t["type"] != "property":
            raise GameError("NOT_BUILDABLE", "Cannot build here", "এখানে বাড়ি বানানো যায় না")
        group = self.group_tiles(t["group"])
        if not self.owns_group(pid, t["group"]):
            raise GameError("NEED_GROUP", "You must own the whole colour group",
                            "পুরো রঙের সব জমি আপনার থাকতে হবে")
        if any(g in self.mortgaged for g in group):
            raise GameError("GROUP_MORTGAGED", "A square in this group is mortgaged",
                            "এই রঙের কোনো জমি বন্ধক রাখা আছে")
        h = self.houses.get(tid, 0)
        if h >= 5:
            raise GameError("MAX_BUILT", "Already has a hotel", "ইতিমধ্যে হোটেল আছে")
        if h > min(self.houses.get(g, 0) for g in group):
            raise GameError("BUILD_EVENLY", "Build evenly across the group",
                            "সমানভাবে বাড়ি বানাতে হবে (আগে অন্য জমিতে)")
        # The bank owns a limited number of buildings (32 houses, 12 hotels).
        if h < 4 and self.houses_in_bank() < 1:
            raise GameError("HOUSE_SHORTAGE", "The bank has no houses left", "ব্যাংকে আর কোনো বাড়ি নেই")
        if h == 4 and self.hotels_in_bank() < 1:
            raise GameError("HOTEL_SHORTAGE", "The bank has no hotels left", "ব্যাংকে আর কোনো হোটেল নেই")
        cost = self.groups[t["group"]]["house_cost"]
        if p.cash < cost:
            raise GameError("NO_MONEY", "Not enough cash", "যথেষ্ট টাকা নেই")
        p.cash -= cost
        self.houses[tid] = h + 1     # 4 -> 5: the 4 houses go back to the bank automatically
        what_bn, what_en = ("হোটেল", "a hotel") if h + 1 == 5 else ("বাড়ি", "a house")
        self._emit("build", f"{p.name} '{t['bn']}'-এ {what_bn} বানালেন ({taka(cost)})",
                   f"{p.name} built {what_en} on {t['en']} ({taka(cost, 'en')})",
                   pid=pid, tile=tid, amount=cost)
        return self._flush()

    def _sell_one(self, tid: int) -> int:
        """Sell ONE building on `tid` to the bank, pay the owner, return the refund.

        Used by sell_house, auto-liquidation and bankruptcy. Selling a hotel
        means swapping it for 4 houses from the bank. If the bank has only k < 4
        houses, the square drops to k houses and the owner is paid for all
        5 - k buildings that leave the board."""
        t = self.tiles[tid]
        per_building = int(self.groups[t["group"]]["house_cost"] * self.rules["house_sell_ratio"])
        h = self.houses[tid]
        if h == 5:
            keep = max(0, min(self.rules["houses_per_hotel"], self.houses_in_bank()))
        else:
            keep = h - 1
        self.houses[tid] = keep
        refund = per_building * (h - keep)
        self.players[self.owner[tid]].cash += refund
        return refund

    def sell_house(self, pid: int, tid: int) -> list[dict]:
        p = self._require_turn(pid, ("roll", "act", "debt"))
        t = self._own_property(pid, tid)
        h = self.houses.get(tid, 0)
        if t["type"] != "property" or h == 0:
            raise GameError("NO_HOUSE", "No house to sell", "বিক্রি করার মতো বাড়ি নেই")
        if h < max(self.houses.get(g, 0) for g in self.group_tiles(t["group"])):
            raise GameError("SELL_EVENLY", "Sell evenly across the group", "সমানভাবে বাড়ি বিক্রি করতে হবে")
        refund = self._sell_one(tid)
        self._emit("sell", f"{p.name} '{t['bn']}'-এর একটি বাড়ি বিক্রি করলেন (+{taka(refund)})",
                   f"{p.name} sold a building on {t['en']} (+{taka(refund, 'en')})",
                   pid=pid, tile=tid, amount=refund)
        if self.houses[tid] < h - 1:          # a hotel was sold while houses were short
            self._emit("info", f"ব্যাংকে বাড়ি কম, তাই '{t['bn']}'-এ {bn_digits(self.houses[tid])}টি বাড়ি থাকল",
                       f"The bank was short of houses, so {t['en']} keeps {self.houses[tid]} houses")
        if self.phase == "debt":
            self._after_action(p)
        return self._flush()

    def mortgage(self, pid: int, tid: int) -> list[dict]:
        p = self._require_turn(pid, ("roll", "act", "debt"))
        t = self._own_property(pid, tid)
        if tid in self.mortgaged:
            raise GameError("ALREADY_MORTGAGED", "Already mortgaged", "ইতিমধ্যে বন্ধক রাখা")
        if self._group_has_buildings(tid):
            raise GameError("HAS_HOUSES", "Sell all houses in this group first",
                            "আগে এই রঙের সব বাড়ি বিক্রি করুন")
        value = int(t["price"] * self.rules["mortgage_ratio"])
        self.mortgaged.add(tid)
        p.cash += value
        self._emit("mortgage", f"{p.name} '{t['bn']}' বন্ধক রাখলেন (+{taka(value)})",
                   f"{p.name} mortgaged {t['en']} (+{taka(value, 'en')})", pid=pid, tile=tid, amount=value)
        if self.phase == "debt":
            self._after_action(p)
        return self._flush()

    def unmortgage_cost(self, tid: int) -> int:
        value = int(self.tiles[tid]["price"] * self.rules["mortgage_ratio"])
        # integer maths: math.ceil(100 * 1.1) is 111 because of float error
        pct = round(self.rules["unmortgage_interest"] * 100)
        return value + (value * pct + 99) // 100

    def unmortgage(self, pid: int, tid: int) -> list[dict]:
        p = self._require_turn(pid, ("roll", "act"))
        t = self._own_property(pid, tid)
        if tid not in self.mortgaged:
            raise GameError("NOT_MORTGAGED", "Not mortgaged", "বন্ধক রাখা নেই")
        cost = self.unmortgage_cost(tid)
        if p.cash < cost:
            raise GameError("NO_MONEY", "Not enough cash", "যথেষ্ট টাকা নেই")
        p.cash -= cost
        self.mortgaged.discard(tid)
        self._emit("unmortgage", f"{p.name} '{t['bn']}' বন্ধক ছাড়ালেন ({taka(cost)})",
                   f"{p.name} unmortgaged {t['en']} ({taka(cost, 'en')})", pid=pid, tile=tid, amount=cost)
        return self._flush()

    def declare_bankruptcy(self, pid: int) -> list[dict]:
        p = self._p(pid)
        if self.state != "playing" or p.bankrupt:
            raise GameError("NOT_PLAYING", "Not allowed now", "এখন এটি করা যাবে না")
        was_current = pid == self.current_pid()
        self._bankrupt(p)
        if was_current and self.state == "playing":
            self._next_turn()
        else:
            self._check_game_over()
        return self._flush()

    # ------------------------------------------------------------------ F1 auction (নিলাম)
    # When the current player declines a square, ALL active players (the decliner
    # too) may bid, in any order and outside their turn. The server runs the
    # auction clock and calls close_auction() when it expires.
    def _min_next_bid(self) -> int:
        """The opening bid is the square's own price; after that, beat the leader by the increment."""
        a, step = self.auction, self.rules["auction_min_increment"]
        if a["high_bidder"] is None:
            return self.tiles[a["tile"]]["price"]
        return a["high_bid"] + step

    def _start_auction(self, p: Player, tid: int):
        self.auction = {"tile": tid, "high_bid": 0, "high_bidder": None,
                        "participants": [q.id for q in self.active_players()], "passed": []}
        self.phase = "auction"
        t, low = self.tiles[tid], self._min_next_bid()
        self._emit("auction_start",
                   f"নিলাম শুরু: '{t['bn']}' (দাম {taka(t['price'])})। সবাই ডাক দিতে পারেন — সর্বনিম্ন {taka(low)}",
                   f"Auction for {t['en']} (price {taka(t['price'], 'en')}). Everyone may bid — "
                   f"minimum {taka(low, 'en')}", pid=p.id, tile=tid)

    def _auction_bidder(self, pid: int) -> Player:
        """Checks shared by bid() and pass_auction()."""
        a = self.auction
        if a is None:
            raise GameError("NO_AUCTION", "No auction is running", "এখন কোনো নিলাম চলছে না")
        if pid not in a["participants"]:
            raise GameError("NOT_PARTICIPANT", "You are not in this auction", "আপনি এই নিলামে অংশ নিচ্ছেন না")
        if pid in a["passed"]:
            raise GameError("ALREADY_PASSED", "You already passed in this auction",
                            "আপনি এই নিলামে ইতিমধ্যে পাস করেছেন")
        return self.players[pid]

    def bid(self, pid: int, amount: int) -> list[dict]:
        p = self._auction_bidder(pid)
        if not _is_int(amount):
            raise GameError("BAD_AMOUNT", "The bid must be a whole number", "ডাকের পরিমাণ পূর্ণ সংখ্যা হতে হবে")
        low = self._min_next_bid()
        if amount < low:
            raise GameError("BID_TOO_LOW", f"Bid at least {taka(low, 'en')}", f"কমপক্ষে {taka(low)} ডাকতে হবে")
        if amount > p.cash:
            raise GameError("NO_MONEY", "You do not have that much cash", "এত টাকা আপনার নেই")
        a = self.auction
        a["high_bid"], a["high_bidder"] = amount, pid     # the leader may also raise their own bid
        t = self.tiles[a["tile"]]
        self._emit("bid", f"{p.name} '{t['bn']}'-এর জন্য {taka(amount)} ডাকলেন",
                   f"{p.name} bid {taka(amount, 'en')} for {t['en']}", pid=pid, tile=t["id"], amount=amount)
        self._auction_check_close()
        return self._flush()

    def pass_auction(self, pid: int) -> list[dict]:
        p = self._auction_bidder(pid)
        self.auction["passed"].append(pid)
        self._emit("auction_pass", f"{p.name} নিলামে পাস করলেন", f"{p.name} passed in the auction",
                   pid=pid, tile=self.auction["tile"])
        self._auction_check_close()
        return self._flush()

    def close_auction(self) -> list[dict]:
        """Called by the server when the auction clock runs out."""
        if self.auction is None:
            raise GameError("NO_AUCTION", "No auction is running", "এখন কোনো নিলাম চলছে না")
        self._close_auction()
        return self._flush()

    def _auction_check_close(self):
        """Close at once when nobody is left who could still change the result."""
        a = self.auction
        active = [q for q in a["participants"] if q not in a["passed"]]
        if not active or (len(active) == 1 and active[0] == a["high_bidder"]):
            self._close_auction()

    def _close_auction(self):
        a, self.auction = self.auction, None
        t = self.tiles[a["tile"]]
        if a["high_bidder"] is None:
            self._emit("auction_none", f"'{t['bn']}'-এর জন্য কেউ ডাক দেননি — জমিটি ব্যাংকেই থাকল",
                       f"Nobody bid for {t['en']} — it stays with the bank", tile=t["id"])
        else:
            w = self.players[a["high_bidder"]]
            self.owner[t["id"]] = w.id
            self.houses.setdefault(t["id"], 0)
            self._stat(w.id, "auctions_won")
            self._emit("auction_won", f"{w.name} নিলামে '{t['bn']}' জিতলেন {taka(a['high_bid'])} দিয়ে",
                       f"{w.name} won {t['en']} at auction for {taka(a['high_bid'], 'en')}",
                       pid=w.id, tile=t["id"], amount=a["high_bid"])
            # Normally the winner can afford the bid (checked in bid()). _pay also
            # covers the rare case where a trade took their cash in the meantime.
            self._pay(w, None, a["high_bid"], "নিলাম", "auction")
        cur = self.current_pid()
        if cur is not None:
            self._after_action(self.players[cur])   # back to the turn: roll again, debt or act

    def _auction_drop(self, p: Player):
        """A player who goes bankrupt leaves the auction and their bid is withdrawn."""
        a = self.auction
        if p.id in a["participants"] and p.id not in a["passed"]:
            a["passed"].append(p.id)
        if a["high_bidder"] == p.id:
            a["high_bid"], a["high_bidder"] = 0, None
        if p.id == self.current_pid():
            self._close_auction()            # the turn is about to move on, so finish it now
        else:
            self._auction_check_close()

    # ------------------------------------------------------------------ F2 trading (লেনদেন)
    # Only the current player proposes, to ONE other player, who may answer at
    # any time during that turn. Everything is checked again on acceptance,
    # because the board may have changed while the offer was open.
    def propose_trade(self, pid: int, to: int, give_tiles: list, give_cash: int,
                      want_tiles: list, want_cash: int) -> list[dict]:
        p = self._require_turn(pid, ("roll", "act", "debt"))
        if not self.rules["trade_enabled"]:
            raise GameError("TRADES_DISABLED", "Trading is turned off in this game", "এই খেলায় লেনদেন বন্ধ")
        if self.trade is not None:
            raise GameError("TRADE_OPEN", "Another trade offer is already open",
                            "আরেকটি লেনদেনের প্রস্তাব এখনো খোলা আছে")
        if not _is_int(to) or to == pid or to not in self.players or self.players[to].bankrupt:
            raise GameError("BAD_TARGET", "Choose another active player to trade with",
                            "লেনদেনের জন্য অন্য একজন সক্রিয় খেলোয়াড় বেছে নিন")
        for tiles in (give_tiles, want_tiles):
            if (not isinstance(tiles, list)
                    or not all(_is_int(t) and 0 <= t < BOARD_SIZE for t in tiles)
                    or len(set(tiles)) != len(tiles)):
                raise GameError("BAD_TILE", "Tile lists must hold distinct square numbers 0-39",
                                "ঘরের তালিকায় ভুল নম্বর বা একই ঘর একাধিকবার আছে")
        for cash in (give_cash, want_cash):
            if not _is_int(cash) or cash < 0:
                raise GameError("BAD_AMOUNT", "Cash must be a whole number, 0 or more",
                                "টাকার পরিমাণ ০ বা তার বেশি পূর্ণ সংখ্যা হতে হবে")
        if not (give_tiles or want_tiles or give_cash or want_cash):
            raise GameError("EMPTY_TRADE", "The offer is empty", "প্রস্তাবে কিছুই নেই")
        offer = {"from": pid, "to": to, "give_tiles": list(give_tiles), "give_cash": give_cash,
                 "want_tiles": list(want_tiles), "want_cash": want_cash}
        self._validate_trade(offer)
        self.trade_seq += 1
        self.trade = {"id": self.trade_seq, **offer}
        q = self.players[to]
        bn, en = self._trade_text(self.trade)
        self._emit("trade_offer", f"{p.name} → {q.name}: লেনদেনের প্রস্তাব — {bn}",
                   f"{p.name} offers {q.name} a trade: {en}", pid=pid, trade=self._trade_view())
        return self._flush()

    def _validate_trade(self, tr: dict):
        """Ownership, building and cash rules (raises GameError). Run on offer AND on accept."""
        a, b = self.players[tr["from"]], self.players[tr["to"]]
        if a.bankrupt or b.bankrupt:
            raise GameError("BAD_TARGET", "A trade partner is bankrupt", "লেনদেনের একজন দেউলিয়া")
        for tid in tr["give_tiles"]:
            if self.owner.get(tid) != a.id:
                raise GameError("NOT_OWNER", f"{a.name} does not own {self.tiles[tid]['en']}",
                                f"'{self.tiles[tid]['bn']}' {a.name}-এর নয়")
        for tid in tr["want_tiles"]:
            if self.owner.get(tid) != b.id:
                raise GameError("NOT_OWNER", f"{b.name} does not own {self.tiles[tid]['en']}",
                                f"'{self.tiles[tid]['bn']}' {b.name}-এর নয়")
        # Buildings must be sold first (as in standard Monopoly), so a trade
        # never moves houses and the even-building rule cannot break.
        if any(self._group_has_buildings(tid) for tid in tr["give_tiles"] + tr["want_tiles"]):
            raise GameError("HAS_HOUSES", "Sell the buildings in that colour group before trading",
                            "লেনদেনের আগে ওই রঙের সব বাড়ি বিক্রি করুন")
        # max(cash, 0): a player in debt can still offer tiles, just no cash.
        if tr["give_cash"] > max(a.cash, 0) or tr["want_cash"] > max(b.cash, 0):
            raise GameError("NO_MONEY", "Not enough cash for this trade", "এই লেনদেনের জন্য যথেষ্ট টাকা নেই")

    def _open_trade(self) -> dict:
        if self.trade is None:
            raise GameError("NO_TRADE", "There is no open trade offer", "কোনো খোলা লেনদেনের প্রস্তাব নেই")
        return self.trade

    def respond_trade(self, pid: int, accept: bool) -> list[dict]:
        tr = self._open_trade()
        if pid != tr["to"]:
            raise GameError("NOT_TRADE_TARGET", "This offer is not for you", "এই প্রস্তাব আপনার জন্য নয়")
        a, b = self.players[tr["from"]], self.players[tr["to"]]
        view = self._trade_view()
        self.trade = None
        if not accept:
            self._emit("trade_rejected", f"{b.name} {a.name}-এর লেনদেনের প্রস্তাব প্রত্যাখ্যান করলেন",
                       f"{b.name} rejected {a.name}'s trade offer", pid=pid, trade=view)
            return self._flush()
        try:
            self._validate_trade(tr)
        except GameError as e:                # the board changed since the offer: not an error
            self._emit("trade_failed", f"লেনদেন করা গেল না: {e.bn}", f"Trade failed: {e.en}",
                       pid=pid, trade=view, reason=e.code)
            return self._flush()
        for tid in tr["give_tiles"]:
            self.owner[tid] = b.id            # a mortgaged square stays mortgaged
        for tid in tr["want_tiles"]:
            self.owner[tid] = a.id
        a.cash += tr["want_cash"] - tr["give_cash"]
        b.cash += tr["give_cash"] - tr["want_cash"]
        self._stat(a.id, "trades_done")
        self._stat(b.id, "trades_done")
        self._emit("trade_done", f"লেনদেন সম্পন্ন: {a.name} ও {b.name}",
                   f"Trade completed between {a.name} and {b.name}", pid=pid, trade=view)
        if a.id == self.current_pid() and self.phase == "debt" and a.cash >= 0:
            self._after_action(a)             # the trade paid off the proposer's debt
        return self._flush()

    def cancel_trade(self, pid: int) -> list[dict]:
        tr = self._open_trade()
        if pid != tr["from"]:
            raise GameError("NOT_TRADE_OWNER", "Only the proposer can cancel this offer",
                            "শুধু প্রস্তাবদাতা এই প্রস্তাব বাতিল করতে পারেন")
        self._cancel_trade("cancelled", pid=pid)
        return self._flush()

    _CANCEL_TEXT = {   # reason -> (bn, en)
        "cancelled": ("প্রস্তাবদাতা লেনদেনের প্রস্তাব বাতিল করলেন", "The proposer cancelled the trade offer"),
        "turn_end": ("চাল শেষ, তাই লেনদেনের প্রস্তাব বাতিল হলো", "The turn ended, so the trade offer was cancelled"),
        "bankrupt": ("একজন দেউলিয়া হওয়ায় লেনদেনের প্রস্তাব বাতিল হলো",
                     "A trade partner went bankrupt, so the offer was cancelled"),
        "game_over": ("খেলা শেষ, তাই লেনদেনের প্রস্তাব বাতিল হলো", "The game ended, so the trade offer was cancelled"),
    }

    def _cancel_trade(self, reason: str, **extra):
        if self.trade is None:
            return
        view = self._trade_view()
        self.trade = None
        bn, en = self._CANCEL_TEXT[reason]
        self._emit("trade_cancelled", bn, en, trade=view, reason=reason, **extra)

    def _trade_view(self) -> dict | None:
        """A copy of the open offer (safe to put in events and snapshots)."""
        if self.trade is None:
            return None
        return {**self.trade, "give_tiles": list(self.trade["give_tiles"]),
                "want_tiles": list(self.trade["want_tiles"])}

    def _trade_text(self, tr: dict) -> tuple[str, str]:
        """'gives X, Tk 50; wants Y' in Bangla and English."""
        def side(tiles, cash, lang):
            items = [self.tiles[t][lang] for t in tiles] + ([taka(cash, lang)] if cash else [])
            return ", ".join(items) or ("কিছু না" if lang == "bn" else "nothing")
        bn = (f"দেবেন: {side(tr['give_tiles'], tr['give_cash'], 'bn')}; "
              f"চান: {side(tr['want_tiles'], tr['want_cash'], 'bn')}")
        en = (f"gives {side(tr['give_tiles'], tr['give_cash'], 'en')}; "
              f"wants {side(tr['want_tiles'], tr['want_cash'], 'en')}")
        return bn, en

    # ------------------------------------------------------------------ bankruptcy / timeouts
    def _auto_liquidate(self, p: Player):
        """Sell buildings, then mortgage, cheapest first, until cash >= 0."""
        mine = sorted((t for t, o in self.owner.items() if o == p.id), key=lambda t: self.tiles[t]["price"])
        while p.cash < 0:
            built = [t for t in mine if self.houses.get(t, 0) > 0]
            if not built:
                break
            self._sell_one(max(built, key=lambda x: self.houses[x]))   # keep the group even
        for t in mine:
            if p.cash >= 0:
                break
            if t not in self.mortgaged:
                self.mortgaged.add(t)
                p.cash += int(self.tiles[t]["price"] * self.rules["mortgage_ratio"])
        if p.cash >= 0:
            self.unfunded.pop(p.id, None)
            self.creditor.pop(p.id, None)
        self._emit("info", f"{p.name}-এর সম্পত্তি স্বয়ংক্রিয়ভাবে বিক্রি/বন্ধক হলো",
                   f"{p.name}'s assets were auto-liquidated (cash now {taka(p.cash, 'en')})", pid=p.id)

    def _bankrupt(self, p: Player):
        # Only a player who still owes money has a creditor; a voluntary
        # bankruptcy with cash >= 0 goes to the bank.
        owed_to = self.creditor.pop(p.id, None)
        heir = self.players.get(owed_to) if p.cash < 0 and owed_to is not None else None
        if heir is not None and heir.bankrupt:
            heir = None
        mine = [t for t, o in self.owner.items() if o == p.id]
        refund = 0
        for tid in mine:                       # 1. all buildings go back to the bank
            while self.houses.get(tid, 0) > 0:
                refund += self._sell_one(tid)
        if refund:
            self._emit("collect", f"{p.name}-এর সব বাড়ি বিক্রি করে ব্যাংক থেকে {taka(refund)} পাওয়া গেল",
                       f"{p.name}'s buildings were sold to the bank for {taka(refund, 'en')}",
                       to=p.id, amount=refund)
        # Repay the earliest charges first. Reverse only the unpaid part of each
        # later credit, capped by the cash that recipient still has.
        remaining = max(0, -p.cash)
        claims = self.unfunded.pop(p.id, [(owed_to, remaining, False)])  # older saves
        taken: dict[int, int] = {}             # recipient id -> amount taken back
        for recipient, amount, rent in reversed(claims):
            unpaid = min(remaining, amount)
            remaining -= unpaid
            if rent:
                self._stat(p.id, "rent_paid", -unpaid)
            q = self.players.get(recipient)
            if q and not q.bankrupt:
                back = min(unpaid, max(q.cash, 0))
                q.cash -= back
                taken[q.id] = taken.get(q.id, 0) + back
                if rent:
                    self._stat(q.id, "rent_received", -back)
        for qid, back in taken.items():
            if back:
                q = self.players[qid]
                self._emit("clawback", f"{p.name} পুরো টাকা দিতে পারেননি — {q.name}-এর থেকে {taka(back)} ফেরত গেল",
                           f"{p.name} could not pay in full - {q.name} gives back {taka(back, 'en')}",
                           frm=q.id, pid=p.id, amount=back)
        if heir is not None:
            # 2. The creditor takes everything. Leftover cash is transferred.
            if p.cash > 0:
                heir.cash += p.cash
                self._emit("pay", f"{p.name}-এর অবশিষ্ট {taka(p.cash)} {heir.name} পেলেন",
                           f"{heir.name} receives {p.name}'s remaining {taka(p.cash, 'en')}",
                           frm=p.id, to=heir.id, amount=p.cash)
            for tid in mine:
                self.owner[tid] = heir.id     # mortgaged squares stay mortgaged
            heir.jail_cards.extend(p.jail_cards)
            self._emit("bankrupt", f"{p.name} দেউলিয়া হয়ে গেলেন! তাঁর সব সম্পত্তি {heir.name} পেলেন।",
                       f"{p.name} is bankrupt! {heir.name} receives all their assets.",
                       pid=p.id, creditor=heir.id)
        else:
            # 3. Owed to the bank (or voluntary): the squares become free again.
            for tid in mine:
                del self.owner[tid]
                self.houses[tid] = 0
                self.mortgaged.discard(tid)
            for card in p.jail_cards:
                self.decks[card["deck"]].append({k: v for k, v in card.items() if k != "deck"})
            self._emit("bankrupt", f"{p.name} দেউলিয়া হয়ে গেলেন! তাঁর জমি ব্যাংকে ফেরত গেল।",
                       f"{p.name} is bankrupt! Their properties return to the bank.",
                       pid=p.id, creditor=None)
        p.jail_cards, p.bankrupt, p.cash, p.in_jail = [], True, 0, False
        if self.trade is not None and p.id in (self.trade["from"], self.trade["to"]):
            self._cancel_trade("bankrupt")
        if self.auction is not None:
            self._auction_drop(p)
        if self.current_pid() != p.id:
            self._check_game_over()

    def auto_finish_turn(self, pid: int) -> list[dict]:
        """Used by the server when a turn times out: play it safely to the end.

        It stops when an auction starts: the other players must get their
        chance to bid, and the server's auction clock closes it."""
        events = []
        for _ in range(12):
            if self.state != "playing" or self.current_pid() != pid or self.phase == "auction":
                break
            p = self.players[pid]
            if self.phase == "roll":
                events += self.roll(pid)
            elif self.phase == "buy":
                events += self.decline(pid)
            elif self.phase == "debt":
                self._auto_liquidate(p)
                if p.cash < 0:
                    events += self.declare_bankruptcy(pid)
                else:
                    self._after_action(p)
                    events += self._flush()
            elif self.phase == "act":
                events += self.end_turn(pid)
        return events

    # ------------------------------------------------------------------ snapshot
    def _auction_view(self) -> dict | None:
        a = self.auction
        if a is None:
            return None
        return {"tile": a["tile"], "high_bid": a["high_bid"], "high_bidder": a["high_bidder"],
                "min_next": self._min_next_bid(),
                "participants": list(a["participants"]), "passed": list(a["passed"])}

    def snapshot(self) -> dict:
        """Everything a client needs to draw the game. Sent after every change."""
        return {
            "state": self.state,
            "phase": self.phase,
            "round": self.round,
            "roll_no": self.roll_no,
            "current": self.current_pid(),
            "pending_buy": self.pending_buy,
            "last_dice": list(self.last_dice) if self.last_dice else None,
            "extra_roll": self.extra_roll,
            "winner": self.winner,
            "players": [
                {"id": p.id, "name": p.name, "token": p.token, "cash": p.cash, "pos": p.pos,
                 "in_jail": p.in_jail, "jail_turns": p.jail_turns, "jail_cards": len(p.jail_cards),
                 "bankrupt": p.bankrupt, "connected": p.connected,
                 "net_worth": self.net_worth(p.id) if self.state != "lobby" else p.cash}
                for p in (self.players[i] for i in self.order)
            ],
            "tiles": {str(t): {"owner": o, "houses": self.houses.get(t, 0), "mortgaged": t in self.mortgaged}
                      for t, o in self.owner.items()},
            "auction": self._auction_view(),
            "trade": self._trade_view(),
            "bank": {"houses": self.houses_in_bank(), "hotels": self.hotels_in_bank()},
            "stats": copy.deepcopy(self.stats),
        }

    # ------------------------------------------------------------------ F5 save / load
    def to_dict(self) -> dict:
        """The complete game as plain JSON data (for the server's --save file).

        Cards are stored by id and rebuilt from data["cards"] on load. Dict keys
        are strings, so the result is unchanged by a JSON round trip.
        `connected` is not saved: after a restart nobody is connected yet."""
        return {
            "schema": SAVE_SCHEMA,
            "rules": dict(self.rules),
            "unfunded": {str(k): [list(c) for c in v] for k, v in self.unfunded.items()},
            "state": self.state,
            "players": [
                {"id": p.id, "name": p.name, "token": p.token, "cash": p.cash, "pos": p.pos,
                 "in_jail": p.in_jail, "jail_turns": p.jail_turns,
                 "jail_cards": [{"deck": c["deck"], "id": c["id"]} for c in p.jail_cards],
                 "bankrupt": p.bankrupt}
                for p in self.players.values()
            ],
            "order": list(self.order),
            "next_pid": self.next_pid,
            "owner": {str(t): o for t, o in self.owner.items()},
            "houses": {str(t): h for t, h in self.houses.items()},
            "mortgaged": sorted(self.mortgaged),
            "turn_idx": self.turn_idx,
            "phase": self.phase,
            "pending_buy": self.pending_buy,
            "last_dice": list(self.last_dice) if self.last_dice else None,
            "doubles": self.doubles,
            "extra_roll": self.extra_roll,
            "round": self.round,
            "roll_no": self.roll_no,
            "winner": self.winner,
            "max_rounds": self.max_rounds,
            "decks": {name: [c["id"] for c in deck] for name, deck in self.decks.items()},
            "auction": copy.deepcopy(self.auction),
            "trade": copy.deepcopy(self.trade),
            "trade_seq": self.trade_seq,
            "stats": copy.deepcopy(self.stats),
            "creditor": {str(pid): c for pid, c in self.creditor.items()},
        }

    @classmethod
    def from_dict(cls, data: dict, saved: dict, rng: random.Random | None = None, dice=None) -> Game:
        """Rebuild a game saved by to_dict(). Every player starts disconnected."""
        if saved.get("schema") != SAVE_SCHEMA:
            raise ValueError(f"unsupported save schema {saved.get('schema')!r} (expected {SAVE_SCHEMA})")
        g = cls(data, rng=rng, dice=dice, max_rounds=saved["max_rounds"])
        cards = {deck: {c["id"]: c for c in deck_cards} for deck, deck_cards in data["cards"].items()}
        g.state = saved["state"]
        g.players = {}
        for d in saved["players"]:
            held = [{"deck": c["deck"], **cards[c["deck"]][c["id"]]} for c in d["jail_cards"]]
            g.players[d["id"]] = Player(d["id"], d["name"], d["token"], cash=d["cash"], pos=d["pos"],
                                        in_jail=d["in_jail"], jail_turns=d["jail_turns"], jail_cards=held,
                                        bankrupt=d["bankrupt"], connected=False)
        g.order = list(saved["order"])
        g.next_pid = saved["next_pid"]
        g.owner = {int(t): o for t, o in saved["owner"].items()}
        g.houses = {int(t): h for t, h in saved["houses"].items()}
        g.mortgaged = set(saved["mortgaged"])
        g.turn_idx = saved["turn_idx"]
        g.phase = saved["phase"]
        g.pending_buy = saved["pending_buy"]
        g.last_dice = tuple(saved["last_dice"]) if saved["last_dice"] else None
        g.doubles = saved["doubles"]
        g.extra_roll = saved["extra_roll"]
        g.round = saved["round"]
        g.rules.update(saved.get("rules", {}))
        g.roll_no = saved.get("roll_no", 0)
        # Saves made before the rent flag was added hold [recipient, amount].
        g.unfunded = {int(k): [(c[0], c[1], len(c) > 2 and c[2]) for c in v]
                      for k, v in saved.get("unfunded", {}).items()}
        g.winner = saved["winner"]
        g.decks = {name: [cards[name][cid] for cid in ids] for name, ids in saved["decks"].items()}
        g.auction = copy.deepcopy(saved["auction"])
        g.trade = copy.deepcopy(saved["trade"])
        g.trade_seq = saved["trade_seq"]
        g.stats = copy.deepcopy(saved["stats"])
        g.creditor = {int(pid): c for pid, c in saved["creditor"].items()}
        return g
