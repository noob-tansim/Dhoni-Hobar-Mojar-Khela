"""
client_console.py - text client for ধনী হবার মজার খেলা (also has a --bot mode).

    python client_console.py --host 192.168.0.105 --port 5050 --name Rahim
    python client_console.py --discover --name Karim          (find a LAN server)
    python client_console.py --host 192.168.0.105 --name Bot1 --bot
    python client_console.py --host 192.168.0.105 --name Rahim --password dhoni123
    python client_console.py --host 192.168.0.105 --name Dadu --spectate   (watch only)

Type `help` in the game for the list of commands.

The bot is written as PURE functions (bot_decide, bot_reply, bot_observe) that
never touch the network, so tests/test_console.py can check every decision
with hand-made states. The ConsoleClient class only glues them to the socket.
"""
from __future__ import annotations

import argparse
import random
import sys
import threading
import time

from common import DEFAULT_PORT, DISCOVERY_PORT, bn_digits, make_logger, setup_console_utf8, taka
from common import action_data
from net_client import NetworkClient, discover_servers

HELP_BN = """
  খেলা
  r  / roll           ছক্কা চালুন
  b  / buy            জমি কিনুন
  n  / skip           কিনবেন না (তখন জমিটি নিলামে উঠবে)
  e  / end            চাল শেষ
  build <ঘর>         বাড়ি/হোটেল বানান            যেমন: build 6
  sell <ঘর>          বাড়ি বিক্রি করুন
  mort <ঘর>          বন্ধক রাখুন
  unmort <ঘর>        বন্ধক ছাড়ান
  bail                জামিন দিন (৳৫০)
  card                জেলমুক্তি কার্ড ব্যবহার
  bankrupt            দেউলিয়া ঘোষণা (খেলা ছেড়ে দিন)
  start               খেলা শুরু (শুধু হোস্ট)
  নিলাম
  bid <টাকা>         ডাক দিন; শুধু 'bid' = সর্বনিম্ন ডাক   যেমন: bid 120
  pass                নিলাম থেকে সরে যান
  লেনদেন
  trade <খেলোয়াড়#> [give=1,3] [gcash=100] [want=6] [wcash=0]
                      give = যে ঘর দেবেন, gcash = যে টাকা দেবেন,
                      want = যে ঘর চান,  wcash = যে টাকা চান
                      যেমন: trade 2 give=1 want=6 wcash=50
  accept / reject     আসা প্রস্তাব গ্রহণ / প্রত্যাখ্যান
  cancel              আপনার পাঠানো প্রস্তাব বাতিল
  তথ্য
  s / status          সবার অবস্থা (নিলাম, লেনদেন, ব্যাংক)
  board               পুরো বোর্ড ও মালিকানা
  mine                আমার জমি
  t <ঘর>             একটি ঘরের দলিল দেখুন
  stats               পরিসংখ্যান (ভাড়া, নিলাম, লেনদেন, বেশি থামা ঘর)
  net                 নেটওয়ার্ক: বার্তা, বাইট, RTT, ন্যায্য ছক্কা
  say <লেখা>         চ্যাট (দর্শকরাও পারেন)
  quit                বের হয়ে যান
"""

HELP_EN = """
  Game
  r  / roll           roll the dice
  b  / buy            buy the square
  n  / skip           decline (the square goes to auction)
  e  / end            end your turn
  build <sq>          build a house/hotel            e.g. build 6
  sell <sq>           sell a building
  mort <sq>           mortgage
  unmort <sq>         unmortgage
  bail                pay bail (Tk 50)
  card                use a get-out-of-jail card
  bankrupt            declare bankruptcy (resign)
  start               start the game (host only)
  Auction
  bid <amount>        place a bid; plain 'bid' = minimum bid   e.g. bid 120
  pass                leave the auction
  Trade
  trade <player#> [give=1,3] [gcash=100] [want=6] [wcash=0]
                      give = squares you give, gcash = cash you give,
                      want = squares you want, wcash = cash you want
                      e.g. trade 2 give=1 want=6 wcash=50
  accept / reject     answer an offer made to you
  cancel              cancel your own open offer
  Info
  s / status          everybody's status (auction, trade, bank)
  board               the whole board with owners
  mine                my squares
  t <sq>              show one title deed
  stats               statistics (rent, auctions, trades, most-landed squares)
  net                 network: messages, bytes, RTT, fair dice
  say <text>          chat (spectators too)
  quit                leave
"""

# Errors after which the server closes the connection: stop instead of retrying.
FATAL_CODES = {"GAME_STARTED", "BAD_VERSION", "ROOM_FULL", "SERVER_FULL", "BAD_NAME", "BAD_PASSWORD"}

STAT_COLUMNS = [  # (key in stats.players[pid], Bangla label, English label, is money)
    ("rent_paid", "ভাড়া দিলেন", "rent paid", True),
    ("rent_received", "ভাড়া পেলেন", "rent received", True),
    ("properties_bought", "কিনলেন", "bought", False),
    ("auctions_won", "নিলামে জয়", "auctions won", False),
    ("trades_done", "লেনদেন", "trades", False),
    ("jail_visits", "জেলে", "jail", False),
    ("passed_go", "শুরু পার", "passed GO", False),
    ("cards_drawn", "কার্ড", "cards", False),
    ("taxes_paid", "কর", "tax", True),
]


# =============================================================================
# 1. Pure helpers: command parsing and text formatting (unit-tested)
# =============================================================================
class CommandError(ValueError):
    """A typed command is invalid. Carries a Bangla and an English message."""

    def __init__(self, en: str, bn: str):
        super().__init__(en)
        self.en, self.bn = en, bn


_BN_TO_ASCII = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


def normalize_digits(text: str) -> str:
    """Let players type Bangla digits: '১২০' -> '120'."""
    return text.translate(_BN_TO_ASCII)


def parse_amount(text: str) -> int:
    """'120' / '১২০' -> 120. Raises CommandError for anything that is not a whole number >= 0."""
    t = normalize_digits(text.strip())
    if not (t.isascii() and t.isdigit()):
        raise CommandError(f"'{text.strip()}' is not a whole amount", f"'{text.strip()}' সঠিক টাকার অঙ্ক নয়")
    return int(t)


def _parse_tiles(value: str, key: str) -> list[int]:
    if value.strip() == "":
        return []
    tiles = []
    for part in value.split(","):
        p = normalize_digits(part.strip())
        if not (p.isascii() and p.isdigit()) or not 0 <= int(p) < 40:
            raise CommandError(f"{key}: '{part.strip()}' is not a square number 0-39",
                               f"{key}: '{part.strip()}' সঠিক ঘর নম্বর (০-৩৯) নয়")
        if int(p) in tiles:
            raise CommandError(f"{key}: square {p} is listed twice", f"{key}: ঘর {bn_digits(p)} দুবার লেখা হয়েছে")
        tiles.append(int(p))
    return tiles


_TRADE_KEYS = {"give": "give_tiles", "gcash": "give_cash", "want": "want_tiles", "wcash": "want_cash"}


def parse_trade_args(rest: str, my_id: int | None = None) -> dict:
    """Parse `trade <pid> [give=1,3] [gcash=100] [want=6] [wcash=0]` (the text after 'trade').

    Returns the TRADE_OFFER data {to, give_tiles, give_cash, want_tiles, want_cash}.
    Raises CommandError with a Bangla + English explanation when the input is wrong.
    (Ownership and cash are checked by the server; this only checks the syntax.)
    """
    words = rest.split()
    usage_en = "usage: trade <player#> [give=1,3] [gcash=100] [want=6] [wcash=0]"
    usage_bn = "লিখুন: trade <খেলোয়াড়#> [give=1,3] [gcash=100] [want=6] [wcash=0]"
    if not words:
        raise CommandError(usage_en, usage_bn)
    target = normalize_digits(words[0].lstrip("#"))
    if not (target.isascii() and target.isdigit()):
        raise CommandError(f"'{words[0]}' is not a player number; {usage_en}",
                           f"'{words[0]}' খেলোয়াড় নম্বর নয়; {usage_bn}")
    data = {"to": int(target), "give_tiles": [], "give_cash": 0, "want_tiles": [], "want_cash": 0}
    if my_id is not None and data["to"] == my_id:
        raise CommandError("You cannot trade with yourself", "নিজের সাথে লেনদেন করা যায় না")
    seen = set()
    for word in words[1:]:
        key, eq, value = word.partition("=")
        key = key.lower()
        if not eq or key not in _TRADE_KEYS:
            raise CommandError(f"unknown part '{word}'; {usage_en}", f"অজানা অংশ '{word}'; {usage_bn}")
        if key in seen:
            raise CommandError(f"'{key}' given twice", f"'{key}' দুবার দেওয়া হয়েছে")
        seen.add(key)
        if key in ("give", "want"):
            data[_TRADE_KEYS[key]] = _parse_tiles(value, key)
        else:
            data[_TRADE_KEYS[key]] = parse_amount(value)
    if not (data["give_tiles"] or data["give_cash"] or data["want_tiles"] or data["want_cash"]):
        raise CommandError("The offer is empty: give or want something", "প্রস্তাব খালি: কিছু দিন বা চান")
    if set(data["give_tiles"]) & set(data["want_tiles"]):
        raise CommandError("A square cannot be both given and wanted", "একই ঘর দেওয়া ও চাওয়া যায় না")
    return data


def tile_label(board: dict, tid: int, lang: str = "bn") -> str:
    tile = board["tiles"][tid]
    return tile["bn"] if lang == "bn" else tile["en"]


def player_name(state: dict | None, pid) -> str:
    for p in (state or {}).get("players", []):
        if p["id"] == pid:
            return p["name"]
    return f"#{pid}"


def describe_trade(trade: dict, state: dict | None, board: dict, lang: str = "bn",
                   my_id: int | None = None) -> str:
    """One readable line for a trade, told from the receiver's side when the offer is for me."""
    tiles_state = (state or {}).get("tiles", {})

    def side(tiles, cash):
        parts = []
        for t in tiles:
            mort = tiles_state.get(str(t), {}).get("mortgaged")
            parts.append(f"'{tile_label(board, t, lang)}'"
                         + (((" (বন্ধক)" if lang == "bn" else " (mortgaged)")) if mort else ""))
        if cash:
            parts.append(taka(cash, lang))
        return ", ".join(parts) or ("কিছু না" if lang == "bn" else "nothing")

    frm, to = player_name(state, trade.get("from")), player_name(state, trade.get("to"))
    give = side(trade.get("give_tiles", []), trade.get("give_cash", 0))
    want = side(trade.get("want_tiles", []), trade.get("want_cash", 0))
    if my_id is not None and trade.get("to") == my_id:
        if lang == "bn":
            return f"{frm} আপনাকে লেনদেনের প্রস্তাব দিয়েছেন — আপনি পাবেন: {give} | আপনি দেবেন: {want}"
        return f"{frm} offers you a trade - you get: {give} | you give: {want}"
    if lang == "bn":
        return f"লেনদেন #{trade.get('id', '?')}: {frm} → {to} — {frm} দেবেন: {give} | {frm} চান: {want}"
    return f"Trade #{trade.get('id', '?')}: {frm} -> {to} - {frm} gives: {give} | {frm} wants: {want}"


TRADE_REASONS = {  # trade_cancelled.reason values + common trade_failed GameError codes
    "cancelled": ("প্রস্তাবক বাতিল করেছেন", "cancelled by the proposer"),
    "turn_end": ("চাল শেষ হয়ে গেছে", "the turn ended"),
    "bankrupt": ("একজন দেউলিয়া হয়েছেন", "a player went bankrupt"),
    "game_over": ("খেলা শেষ", "the game is over"),
    "HAS_HOUSES": ("রঙের গ্রুপে বাড়ি আছে", "the colour group has buildings"),
    "NOT_OWNER": ("জমির মালিকানা বদলে গেছে", "ownership changed"),
    "NO_MONEY": ("যথেষ্ট টাকা নেই", "not enough cash"),
}


def trade_reason_text(reason: str, lang: str = "bn") -> str:
    bn, en = TRADE_REASONS.get(reason, (reason, reason))
    return bn if lang == "bn" else en


def fair_dice_line(event: dict, lang: str = "bn") -> str:
    """Text for a dice_proof event, after net_client has set event['verified']."""
    ok = event.get("verified")
    if ok is True:
        return "✔ ন্যায্য ছক্কা যাচাই হয়েছে" if lang == "bn" else "✔ Fair dice verified"
    if ok is False:
        return "✖ যাচাই ব্যর্থ" if lang == "bn" else "✖ Fair dice verification FAILED"
    return event.get("bn" if lang == "bn" else "en", "")


def format_stats(state: dict | None, board: dict, lang: str = "bn", top: int = 5) -> list[str]:
    """Lines of the statistics view (per-player counters + most-landed squares)."""
    stats = (state or {}).get("stats")
    if not stats:
        return ["পরিসংখ্যান এখনো নেই।" if lang == "bn" else "No statistics yet."]
    num = bn_digits if lang == "bn" else str
    lines = ["-- পরিসংখ্যান --" if lang == "bn" else "-- statistics --"]
    per = stats.get("players", {})
    for p in state.get("players", []):
        row = per.get(str(p["id"]), {})
        cells = []
        for key, bn, en, money in STAT_COLUMNS:
            v = row.get(key, 0)
            cells.append(f"{bn if lang == 'bn' else en} {taka(v, lang) if money else num(v)}")
        worth = taka(p.get("net_worth", p["cash"]), lang)
        lines.append(f"   #{p['id']} {p['name']}: " + " · ".join(cells)
                     + (f" · সম্পদ {worth}" if lang == "bn" else f" · net worth {worth}"))
    landings = stats.get("landings") or []
    ranked = sorted(((n, tid) for tid, n in enumerate(landings) if n), key=lambda x: (-x[0], x[1]))
    if ranked:
        best = ", ".join(f"'{tile_label(board, tid, lang)}' ×{num(n)}" for n, tid in ranked[:top])
        lines.append(("   সবচেয়ে বেশি থামা ঘর: " if lang == "bn" else "   most landed: ") + best)
    return lines


# =============================================================================
# 2. The bot: pure decision functions (no network, no clock, no printing)
# =============================================================================
# `memory` is a plain dict owned by one bot. bot_decide reads and updates it:
#   sent / failed   version -> [commands]  (never the same command twice per version)
#   awaiting        the one command still waiting for its OK/ERROR
#   hold            after an OK: wait for a newer STATE before deciding again
#   auction         {"key", "valuation"}  valuation chosen ONCE per auction
#   proposed        (round, my_id) of the turn in which we already proposed a trade
#   trade_seen      {"id", "t"} the open trade and when we first saw it
#   now             monotonic time supplied by the caller (0 in tests unless set)
BOT_RESERVE = 100          # auction: keep at least this much cash after a bid
BOT_BUY_MARGIN = 150       # buy only if this much cash is left afterwards
BOT_BUILD_MARGIN = 300     # build only if more than this is left afterwards
BOT_UNMORTGAGE_MARGIN = 500
BOT_PROPOSE_KEEP = 200     # trade offers never spend the last 200
TRADE_ACCEPT_NUM, TRADE_ACCEPT_DEN = 11, 10   # accept when received >= 1.1 x given
TRADE_WAIT_S = 6.0         # a proposer waits this long for an answer, then cancels
AWAIT_TIMEOUT_S = 15.0     # stop waiting for a lost OK/ERROR (net_client retransmits anyway)
HOLD_TIMEOUT_S = 5.0       # safety valve if the STATE that follows an OK never comes
VERSIONS_KEPT = 50


def new_bot_memory(autostart: int = 0) -> dict:
    return {"autostart": autostart, "sent": {}, "failed": {}, "awaiting": None, "hold": None,
            "auction": None, "proposed": None, "trade_seen": None, "seen_version": None, "now": 0.0}


def _mem(memory: dict) -> dict:
    """Fill in missing keys, so a test may pass {} as memory."""
    for k, v in new_bot_memory().items():
        memory.setdefault(k, {} if isinstance(v, dict) else v)
    return memory


def bot_observe(memory: dict, state: dict) -> None:
    """Call for EVERY received STATE (even while the bot is busy): remembers the newest version."""
    _mem(memory)
    v = state.get("version")
    if not isinstance(v, int):
        return
    seen = memory["seen_version"]
    if seen is not None and v < seen:
        # Versions only grow on one TCP stream, so a smaller one means the server was
        # restarted (crash recovery with --load): forget the old version bookkeeping.
        memory["sent"], memory["failed"], memory["hold"] = {}, {}, None
        seen = None
    if seen is None or v > seen:
        memory["seen_version"] = v


def bot_reply(memory: dict, mtype: str, data: dict | None, ref: int | None = None) -> str | None:
    """Feed an OK/ERROR into the bot memory. Returns the bot command it answered, else None.

    OK    -> the STATE caused by our command follows right after the OK (the server
             always publishes after acknowledging), so hold decisions until a newer
             version arrives. Otherwise we could act twice on a half-updated view.
    ERROR -> remember the failure: the next bot_decide at the same version picks a
             safe fallback (END_TURN instead of BUILD, PASS_AUCTION instead of BID...).
    """
    _mem(memory)
    aw = memory.get("awaiting")
    data = data or {}
    if not aw:
        return None
    same_seq = ref is not None and aw.get("seq") is not None and ref == aw["seq"]
    same_cmd = data.get("cmd") == aw["cmd"]
    if not (same_seq or same_cmd):
        return None
    memory["awaiting"] = None
    if mtype == "ERROR":
        memory["failed"].setdefault(aw["version"], []).append(aw["cmd"])
    else:
        seen = memory.get("seen_version")
        upto = aw["version"] if seen is None or aw["version"] is None else max(seen, aw["version"])
        memory["hold"] = {"upto": upto, "t": memory.get("now", 0.0)}
    return aw["cmd"]


def _me(state: dict, my_id: int) -> dict | None:
    return next((p for p in state.get("players", []) if p["id"] == my_id), None)


def _tile_info(state: dict, tid: int) -> dict:
    return state.get("tiles", {}).get(str(tid)) or {}


def trade_tile_value(state: dict, board: dict, tid: int) -> int:
    """Bot valuation of one square: its price, or half of it when mortgaged."""
    price = board["tiles"][tid].get("price", 0)
    return price // 2 if _tile_info(state, tid).get("mortgaged") else price


def trade_side_value(state: dict, board: dict, tiles, cash) -> int:
    return sum(trade_tile_value(state, board, t) for t in tiles or []) + int(cash or 0)


def _auction_key(state: dict):
    a = state.get("auction")
    return (a.get("tile"), state.get("round"), state.get("current")) if a else None


def _housekeeping(state: dict, memory: dict) -> None:
    bot_observe(memory, state)
    if memory["auction"] and memory["auction"]["key"] != _auction_key(state):
        memory["auction"] = None                      # auction over (or a new one): forget valuation
    tr = state.get("trade")
    seen = memory["trade_seen"]
    if tr and (not seen or seen["id"] != tr.get("id")):
        memory["trade_seen"] = {"id": tr.get("id"), "t": memory.get("now", 0.0)}
    elif not tr:
        memory["trade_seen"] = None
    for book in (memory["sent"], memory["failed"]):  # keep the memory small in long games
        ints = sorted(v for v in book if isinstance(v, int))
        for v in ints[:-VERSIONS_KEPT]:
            del book[v]


def _auction_options(state, board, my_id, me, rng, memory) -> list:
    a = state.get("auction")
    if not a or my_id not in a.get("participants", []) or my_id in a.get("passed", []):
        return []
    if a.get("high_bidder") == my_id:
        return []                                     # never outbid ourselves
    if memory["auction"] is None:                     # valuation is chosen once per auction
        price = board["tiles"][a["tile"]].get("price", 0)
        memory["auction"] = {"key": _auction_key(state), "valuation": int(price * rng.uniform(0.8, 1.25))}
    valuation = memory["auction"]["valuation"]
    amount = a.get("min_next", 0)
    if amount <= valuation and me["cash"] - amount >= BOT_RESERVE:
        return [("BID", {"amount": amount}), ("PASS_AUCTION", None)]
    return [("PASS_AUCTION", None)]


def _trade_reply_options(state, board, my_id) -> list:
    tr = state.get("trade")
    if not tr or tr.get("to") != my_id:
        return []
    received = trade_side_value(state, board, tr.get("give_tiles"), tr.get("give_cash"))
    given = trade_side_value(state, board, tr.get("want_tiles"), tr.get("want_cash"))
    if received * TRADE_ACCEPT_DEN >= given * TRADE_ACCEPT_NUM:       # integer form of ">= 1.1 x"
        return [("TRADE_ACCEPT", None), ("TRADE_REJECT", None)]
    return [("TRADE_REJECT", None)]


def _trade_proposal(state, board, my_id, me) -> tuple | None:
    """Offer cash for the one square that would complete one of our colour groups."""
    if not board.get("rules", {}).get("trade_enabled", True) or state.get("trade"):
        return None
    alive = {p["id"]: p for p in state.get("players", []) if not p.get("bankrupt")}
    groups: dict[str, list[int]] = {}
    for t in board["tiles"]:
        if t["type"] == "property":
            groups.setdefault(t["group"], []).append(t["id"])
    best = None
    for ids in groups.values():
        owners = {tid: _tile_info(state, tid).get("owner") for tid in ids}
        missing = [tid for tid in ids if owners[tid] != my_id]
        if len(missing) != 1:
            continue
        tid = missing[0]
        other = owners[tid]
        if other is None or other not in alive or not alive[other].get("connected", True):
            continue
        if any(_tile_info(state, g).get("houses", 0) for g in ids):
            continue                                  # buildings block trades (HAS_HOUSES)
        price = board["tiles"][tid]["price"]
        offer = min(price * 3 // 2, me["cash"] - BOT_PROPOSE_KEEP)
        if offer < price:
            continue
        cand = (price, tid, other, offer)
        if best is None or cand < best:
            best = cand
    if not best:
        return None
    _, tid, other, offer = best
    return ("TRADE_OFFER", {"to": other, "give_tiles": [], "give_cash": offer,
                            "want_tiles": [tid], "want_cash": 0})


def _debt_options(state, board, my_id) -> list:
    tiles = board["tiles"]
    mine = {int(t): v for t, v in state.get("tiles", {}).items() if v.get("owner") == my_id}
    opts = []
    built = [t for t, v in mine.items() if v.get("houses", 0) > 0]
    if built:   # the most-built square first keeps the group even (SELL_EVENLY)
        opts.append(("SELL_HOUSE", {"tile": max(built, key=lambda t: (mine[t]["houses"], -t))}))

    def group_has_houses(tid):
        g = tiles[tid].get("group")
        return g is not None and any(_tile_info(state, x["id"]).get("houses", 0)
                                     for x in tiles if x.get("group") == g)
    free = [t for t, v in mine.items() if not v.get("mortgaged") and not group_has_houses(t)]
    if free:
        opts.append(("MORTGAGE", {"tile": min(free, key=lambda t: (tiles[t]["price"], t))}))
    if not opts:
        opts.append(("BANKRUPT", None))               # nothing left to sell or mortgage
    return opts


def _build_options(state, board, my_id, me) -> list:
    tiles, groups = board["tiles"], board["groups"]
    rules = board.get("rules", {})
    bank = state.get("bank") or {}
    mine = {int(t): v for t, v in state.get("tiles", {}).items() if v.get("owner") == my_id}
    opts = []
    for tid, v in sorted(mine.items()):
        t = tiles[tid]
        if t["type"] != "property" or v.get("houses", 0) >= 5:
            continue
        group = [x["id"] for x in tiles if x.get("group") == t["group"]]
        if not all(_tile_info(state, g).get("owner") == my_id and not _tile_info(state, g).get("mortgaged")
                   for g in group):
            continue
        level = min(_tile_info(state, g).get("houses", 0) for g in group)
        cost = groups[t["group"]]["house_cost"]
        h = v.get("houses", 0)
        supply_ok = (bank.get("houses", rules.get("house_supply", 32)) >= 1 if h < 4
                     else bank.get("hotels", rules.get("hotel_supply", 12)) >= 1)
        if h == level and supply_ok and me["cash"] - cost > BOT_BUILD_MARGIN:
            opts.append(("BUILD", {"tile": tid}))
            break
    for tid in sorted((t for t, v in mine.items() if v.get("mortgaged")), key=lambda t: tiles[t]["price"]):
        value = int(tiles[tid]["price"] * rules.get("mortgage_ratio", 0.5))
        cost = -(-value * 11 // 10)                    # ceil(value * 1.1), like the engine
        if me["cash"] - cost > BOT_UNMORTGAGE_MARGIN:
            opts.append(("UNMORTGAGE", {"tile": tid}))
            break
    return opts


def _turn_options(state, board, my_id, me, memory) -> list:
    phase = state.get("phase")
    if phase == "roll":
        if me.get("in_jail") and me.get("jail_cards"):
            return [("USE_CARD", None), ("ROLL", None)]
        if me.get("in_jail") and me["cash"] > 400:
            return [("PAY_BAIL", None), ("ROLL", None)]
        return [("ROLL", None)]
    if phase == "buy":
        tid = state.get("pending_buy")
        if tid is None:
            return []
        if me["cash"] - board["tiles"][tid].get("price", 0) >= BOT_BUY_MARGIN:
            return [("BUY", None), ("DECLINE", None)]
        return [("DECLINE", None)]
    if phase == "debt":
        return _debt_options(state, board, my_id)
    if phase == "act":
        tr = state.get("trade")
        if tr and tr.get("from") == my_id:            # our offer is open: wait for the answer
            seen = memory.get("trade_seen") or {}
            if memory.get("now", 0.0) - seen.get("t", 0.0) >= TRADE_WAIT_S:
                return [("TRADE_CANCEL", None)]
            return []
        opts = []
        if memory.get("proposed") != (state.get("round"), my_id):    # at most one offer per turn
            prop = _trade_proposal(state, board, my_id, me)
            if prop:
                opts.append(prop)
        return opts + _build_options(state, board, my_id, me) + [("END_TURN", None)]
    return []                                         # e.g. auction phase: nothing for the turn owner


def _bot_options(state, board, my_id, rng, memory) -> list:
    """Every acceptable command right now, best first (later ones are fallbacks after an ERROR)."""
    if state.get("state") == "lobby":
        n = memory.get("autostart", 0)
        if n and n > 0 and state.get("host_id") == my_id and len(state.get("players", [])) >= n:
            return [("START", None)]
        return []
    if state.get("state") != "playing":
        return []
    me = _me(state, my_id)
    if not me or me.get("bankrupt"):
        return []
    opts = _auction_options(state, board, my_id, me, rng, memory)      # any player, any turn
    if opts:
        return opts
    opts = _trade_reply_options(state, board, my_id)                   # the target, any turn
    if opts:
        return opts
    if state.get("current") == my_id:
        return _turn_options(state, board, my_id, me, memory)
    return []


def bot_decide(state: dict, board: dict, my_id: int | None, rng, memory: dict):
    """Pick the bot's next command for this state: (cmd, data) or None.

    Pure: no network and no clock (time comes from memory["now"]). Guarantees:
      * at most one command in flight (memory["awaiting"]);
      * never the same command twice for the same state["version"];
      * after an ERROR at a version, the next option is a safe fallback.
    """
    if not state or not board or my_id is None:
        return None
    _mem(memory)
    _housekeeping(state, memory)
    now = memory.get("now", 0.0)
    aw = memory["awaiting"]
    if aw:
        if now - aw.get("t", now) < AWAIT_TIMEOUT_S:
            return None
        memory["awaiting"] = None                     # the reply got lost: stop waiting
    hold = memory["hold"]
    if hold:
        newer = (isinstance(state.get("version"), int) and isinstance(hold["upto"], int)
                 and state["version"] > hold["upto"])
        if not newer and now - hold["t"] < HOLD_TIMEOUT_S:
            return None
        memory["hold"] = None
    ver = state.get("version")
    sent = memory["sent"].get(ver, [])
    failed = memory["failed"].get(ver, [])
    if any(c not in failed for c in sent):
        return None                                   # we already acted on this version
    for cmd, data in _bot_options(state, board, my_id, rng, memory):
        if cmd in sent:
            continue
        memory["sent"].setdefault(ver, []).append(cmd)
        memory["awaiting"] = {"cmd": cmd, "version": ver, "t": now, "seq": None}
        if cmd == "TRADE_OFFER":
            memory["proposed"] = (state.get("round"), my_id)
        return cmd, data
    return None


# =============================================================================
# 3. The console client (network glue + printing)
# =============================================================================
BOT_TICK_S = 0.5           # the bot re-checks at least this often (timers, lost replies)
BOT_MIN_GAP_S = 0.1        # at most 10 commands/s: half of the server's rate limit
BOT_AUCTION_JITTER_S = 0.4 # random think time in auctions, so bots do not all bid at the
                           # same instant (only one of such simultaneous bids can succeed)


def wants_to_bid(state: dict | None, my_id) -> bool:
    """True when an auction is running in which this bot may still outbid someone."""
    a = (state or {}).get("auction")
    if not a:
        return False
    active = my_id in a.get("participants", []) and my_id not in a.get("passed", [])
    return active and a.get("high_bidder") != my_id


class ConsoleClient:
    def __init__(self, args, log):
        self.args, self.log, self.lang = args, log, args.lang
        self.board = None
        self.state = None
        self.my_id = None
        self.spectator = bool(args.spectate)
        self.fatal_code = None
        self.done = threading.Event()
        self.welcomed = threading.Event()
        self.print_lock = threading.Lock()
        self.prompted_auction = None
        self.prompted_trade = None
        # Bot: decisions run in the main thread (bot_loop), never in the network reader,
        # so a slow decision or --bot-delay can never delay PING/PONG handling.
        self.memory = new_bot_memory(args.autostart)
        self.bot_lock = threading.Lock()
        self.wake = threading.Event()
        self.rng = random.Random()
        self.bot_sent = 0
        self.bot_errors = 0
        self.net = NetworkClient(args.host, args.port, args.name, log, self.on_message, self.on_status,
                                 password=args.password, spectate=args.spectate)

    # -------------------------------------------------------------- output helpers
    def out(self, text: str = ""):
        with self.print_lock:
            print(text, flush=True)

    def t(self, bn: str, en: str) -> str:
        return bn if self.lang == "bn" else en

    def money(self, amount: int) -> str:
        return taka(amount, self.lang)

    def num(self, n) -> str:
        return bn_digits(n) if self.lang == "bn" else str(n)

    def tile_name(self, tid: int) -> str:
        return tile_label(self.board, tid, self.lang)

    def player(self, pid):
        return next((p for p in self.state["players"] if p["id"] == pid), None) if self.state else None

    def stop(self):
        self.done.set()
        self.wake.set()

    # -------------------------------------------------------------- network callbacks
    def on_status(self, text, level="info"):
        if text == "disconnected":
            self.out(self.t("!! সার্ভারের সাথে সংযোগ বিচ্ছিন্ন।", "!! Lost the server."))
            self.stop()

    def on_message(self, msg):
        mtype, d = msg["type"], msg.get("data") or {}
        if mtype == "WELCOME":
            self.on_welcome(d)
        elif mtype == "EVENT":
            for e in d.get("events", []):
                self.show_event(e)
        elif mtype == "STATE":
            prev = self.state
            self.state = d
            if self.args.bot:
                with self.bot_lock:
                    bot_observe(self.memory, d)
                self.wake.set()
            else:
                self.after_state(prev)
        elif mtype == "CHAT":
            self.out(f"  [{d.get('name')}] {d.get('text')}")
        elif mtype == "ERROR":
            self.on_error(msg, d)
        elif mtype == "OK":
            if self.args.bot:
                with self.bot_lock:
                    self.memory["now"] = time.monotonic()
                    bot_reply(self.memory, "OK", d, msg.get("ref"))
        elif mtype == "GAME_OVER":
            self.out(self.t(f"\n*** খেলা শেষ! বিজয়ী: {d.get('name')} ***", f"\n*** Game over! Winner: {d.get('name')} ***"))
            if self.board:
                for line in format_stats(self.state, self.board, self.lang):
                    self.out(line)
            if self.args.bot:
                self.log.info(f"BOT    summary: {self.bot_sent} commands sent, {self.bot_errors} rejected")
            if self.args.bot or self.args.exit_on_end:
                self.stop()
            else:
                self.out(self.t("    বের হতে quit লিখুন।", "    Type quit to leave."))
        elif mtype == "KICK":
            self.out(f"  !! {d.get('bn') if self.lang == 'bn' else d.get('en')}")
            if d.get("resumable"):
                # e.g. server shutdown before a --load restart: net_client reconnects with our token
                self.out(self.t("  .. আবার যুক্ত হওয়ার চেষ্টা চলছে…", "  .. trying to reconnect..."))
                return
            self.stop()

    def on_welcome(self, d):
        self.my_id, self.board = d.get("player_id"), d["board"]
        self.spectator = bool(d.get("spectator")) or self.my_id is None
        if self.spectator:
            self.out(self.t(
                f"\n*** '{d.get('server_name')}' রুমে আপনি দর্শক (spectator)। খেলা দেখবেন ও চ্যাট করবেন"
                " (say <লেখা>), কিন্তু খেলার কোনো কমান্ড দিতে পারবেন না। ***",
                f"\n*** Watching '{d.get('server_name')}' as a SPECTATOR: you can follow the game and chat"
                " (say <text>) but not play. ***"))
        else:
            again = self.t(" (আগের আসন ফিরে পেয়েছেন)", " (seat resumed)") if d.get("reconnected") else ""
            self.out(self.t(f"\n*** '{d.get('server_name')}' রুমে স্বাগতম! আপনি খেলোয়াড় #{d['player_id']}{again}",
                            f"\n*** Welcome to '{d.get('server_name')}'! You are player #{d['player_id']}{again}"))
        if d.get("locked"):
            self.out(self.t("    (এই রুম পাসওয়ার্ড দিয়ে সুরক্ষিত)", "    (this room is password protected)"))
        if not self.args.bot:
            self.out(self.t("    সাহায্যের জন্য 'help' লিখুন।", "    Type 'help' for commands."))
        self.welcomed.set()
        self.wake.set()

    def on_error(self, msg, d):
        code = d.get("code")
        if code == "BAD_PASSWORD":
            self.out(self.t("!! ভুল পাসওয়ার্ড — সার্ভার সংযোগ ফিরিয়ে দিয়েছে। সঠিক পাসওয়ার্ড দিয়ে আবার চেষ্টা করুন:"
                            " --password <পাসওয়ার্ড>",
                            "!! Wrong password - the server refused the connection. Try again with the right"
                            " --password <password>."))
        else:
            self.out(f"  !! {d.get('bn') if self.lang == 'bn' else d.get('en')}")
        if code in FATAL_CODES:
            self.fatal_code = code
            self.stop()
            return
        if self.args.bot:
            with self.bot_lock:
                self.memory["now"] = time.monotonic()
                cmd = bot_reply(self.memory, "ERROR", d, msg.get("ref"))
            if cmd:
                self.bot_errors += 1
                self.log.info(f"BOT    {cmd} rejected ({code}) - choosing a fallback")
            self.wake.set()

    def show_event(self, e: dict):
        kind = e.get("kind", "")
        if kind == "dice_proof":
            text = fair_dice_line(e, self.lang)
        else:
            text = e.get("bn") if self.lang == "bn" else e.get("en")
        if kind in ("trade_cancelled", "trade_failed") and e.get("reason"):
            text = f"{text} ({self.t('কারণ', 'reason')}: {trade_reason_text(e['reason'], self.lang)})"
        tag =f"[{kind}] " if self.args.bot else ""        # bot output is grepped by event kind
        self.out(f"  • {tag}{text}")

    def after_state(self, prev):
        s = self.state
        if self.spectator or not self.board:
            return
        a = s.get("auction")
        if a:
            key = _auction_key(s)
            if key != self.prompted_auction:
                self.prompted_auction = key
                self.out(self.auction_prompt(a, s))
        else:
            self.prompted_auction = None
        tr = s.get("trade")
        if tr and tr.get("to") == self.my_id and tr.get("id") != self.prompted_trade:
            self.prompted_trade = tr.get("id")
            self.out("\n>>> " + describe_trade(tr, s, self.board, self.lang, self.my_id))
            self.out(self.t("    গ্রহণ করতে: accept   |   প্রত্যাখ্যান করতে: reject",
                            "    accept to take it   |   reject to refuse"))
        mine = s.get("current") == self.my_id and s.get("state") == "playing"
        changed = not prev or prev.get("phase") != s.get("phase") or prev.get("current") != s.get("current")
        if mine and changed and s.get("phase") != "auction":
            self.out(self.prompt_line())

    def auction_prompt(self, a: dict, s: dict) -> str:
        tile = self.board["tiles"][a["tile"]]
        secs = s.get("auction_seconds_left")
        secs_txt = self.t(f", বাকি সময় {self.num(secs)} সেকেন্ড", f", {secs}s left") if secs is not None else ""
        can = self.my_id in a.get("participants", []) and self.my_id not in a.get("passed", [])
        hint = self.t(" ডাক দিন: bid <টাকা> | সরে যান: pass", " bid <amount> | pass") if can else ""
        return self.t(f"\n>>> নিলাম শুরু! '{tile['bn']}' (দাম {self.money(tile.get('price', 0))}) — "
                      f"সর্বনিম্ন ডাক {self.money(a.get('min_next', 0))}{secs_txt}।{hint}",
                      f"\n>>> Auction! {tile['en']} (price {self.money(tile.get('price', 0))}) - "
                      f"minimum bid {self.money(a.get('min_next', 0))}{secs_txt}.{hint}")

    def prompt_line(self) -> str:
        s, me = self.state, self.player(self.my_id)
        hints = {
            "roll": self.t("ছক্কা চালুন: r", "roll: r") + (self.t(" | জামিন: bail | কার্ড: card", " | bail | card") if me and me["in_jail"] else ""),
            "buy": self.t(f"'{self.tile_name(s['pending_buy'])}' কিনবেন? b = হ্যাঁ, n = না (নিলাম হবে)",
                          f"Buy {self.tile_name(s['pending_buy'])}? b = yes, n = no (auction)") if s.get("pending_buy") is not None else "",
            "debt": self.t("ঋণ শোধ করুন: sell <ঘর> / mort <ঘর> / trade ... / bankrupt", "pay your debt: sell / mort / trade / bankrupt"),
            "act": self.t("বাড়ি: build <ঘর> | লেনদেন: trade <খেলোয়াড়#> ... | চাল শেষ: e", "build <tile> | trade <player#> ... | end turn: e"),
        }
        cash = self.money(me["cash"]) if me else "?"
        return self.t(f"\n>>> আপনার চাল! নগদ {cash}. {hints.get(s['phase'], '')}",
                      f"\n>>> Your turn! Cash {cash}. {hints.get(s['phase'], '')}")

    # -------------------------------------------------------------- views
    def show_status(self):
        s = self.state
        if not s or not self.board:
            return
        self.out(self.t(f"\n-- অবস্থা: {s['state']} | রাউন্ড {bn_digits(s['round'])} | ধাপ {s['phase']}",
                        f"\n-- state: {s['state']} | round {s['round']} | phase {s['phase']}"))
        for p in s["players"]:
            flags = []
            if p["id"] == s["current"]:
                flags.append(self.t("চাল", "TURN"))
            if p["in_jail"]:
                flags.append(self.t("জেলে", "JAIL"))
            if p["bankrupt"]:
                flags.append(self.t("দেউলিয়া", "BANKRUPT"))
            if not p["connected"]:
                flags.append(self.t("সংযোগ নেই", "OFFLINE"))
            if p["id"] == s.get("host_id"):
                flags.append(self.t("হোস্ট", "host"))
            me = " <- " + self.t("আপনি", "you") if p["id"] == self.my_id else ""
            token = self.board["tokens"][p["token"]]
            self.out(f"   #{p['id']} {p['name']:<10} {token['bn' if self.lang == 'bn' else 'en']:<8} "
                     f"{self.money(p['cash']):>10}  @{self.tile_name(p['pos'])}  [{', '.join(flags)}]{me}")
        bank = s.get("bank")
        if bank:
            self.out(self.t(f"   ব্যাংকে বাড়ি {bn_digits(bank.get('houses'))} · হোটেল {bn_digits(bank.get('hotels'))}",
                            f"   bank: {bank.get('houses')} houses · {bank.get('hotels')} hotels"))
        if s.get("spectators"):
            self.out(self.t(f"   দর্শক: {bn_digits(s['spectators'])} জন", f"   spectators: {s['spectators']}"))
        a = s.get("auction")
        if a:
            hb = player_name(s, a["high_bidder"]) if a.get("high_bidder") is not None else self.t("কেউ না", "nobody")
            secs = s.get("auction_seconds_left")
            self.out(self.t(f"   নিলাম: '{self.tile_name(a['tile'])}' সর্বোচ্চ ডাক {self.money(a.get('high_bid') or 0)} ({hb}),"
                            f" পরের সর্বনিম্ন {self.money(a.get('min_next', 0))}"
                            + (f", বাকি {bn_digits(secs)} সেকেন্ড" if secs is not None else ""),
                            f"   auction: {self.tile_name(a['tile'])} high bid {self.money(a.get('high_bid') or 0)} ({hb}),"
                            f" next minimum {self.money(a.get('min_next', 0))}"
                            + (f", {secs}s left" if secs is not None else "")))
        tr = s.get("trade")
        if tr:
            self.out("   " + describe_trade(tr, s, self.board, self.lang))

    def show_board(self, only_mine=False):
        s = self.state or {"tiles": {}}
        for tile in self.board["tiles"]:
            info = s["tiles"].get(str(tile["id"]))
            if only_mine and (not info or info["owner"] != self.my_id):
                continue
            price = self.money(tile["price"]) if "price" in tile else ""
            owner = ""
            if info:
                op = self.player(info["owner"])
                owner = f"-> {op['name'] if op else '?'}"
                if info["houses"]:
                    owner += self.t(" হোটেল" if info["houses"] == 5 else f" {bn_digits(info['houses'])} বাড়ি",
                                    " HOTEL" if info["houses"] == 5 else f" {info['houses']} house(s)")
                if info["mortgaged"]:
                    owner += self.t(" (বন্ধক)", " (mortgaged)")
            here = [p["name"] for p in s.get("players", []) if p["pos"] == tile["id"] and not p["bankrupt"]]
            group = tile.get("group", tile["type"])
            self.out(f"  {tile['id']:>2} {self.tile_name(tile['id']):<20} {group:<9} {price:>8} {owner}"
                     f"{'   * ' + ', '.join(here) if here else ''}")

    def show_tile(self, tid: int):
        tile = self.board["tiles"][tid]
        self.out(f"\n  [{tid}] {tile['bn']} / {tile['en']}  ({tile['type']})")
        if tile["type"] == "property":
            g = self.board["groups"][tile["group"]]
            r = tile["rent"]
            self.out(self.t(f"    দাম {self.money(tile['price'])}, রঙ {g['bn']}, বাড়ির খরচ {self.money(g['house_cost'])}",
                            f"    price {self.money(tile['price'])}, group {g['en']}, house {self.money(g['house_cost'])}"))
            labels = self.t("ভাড়া|১ বাড়ি|২ বাড়ি|৩ বাড়ি|৪ বাড়ি|হোটেল", "rent|1 house|2 houses|3 houses|4 houses|hotel").split("|")
            self.out("    " + "  ".join(f"{lab}: {self.money(v)}" for lab, v in zip(labels, r)))
            self.out(self.t(f"    বন্ধক মূল্য {self.money(tile['price'] // 2)}", f"    mortgage {self.money(tile['price'] // 2)}"))
        elif "price" in tile:
            self.out(self.t(f"    দাম {self.money(tile['price'])}", f"    price {self.money(tile['price'])}"))

    def show_net(self):
        st = getattr(self.net, "stats", None)
        st = (st() if callable(st) else st) or {}
        fair = getattr(self.net, "fair", None) or {}
        rtt = st.get("rtt_ms", getattr(self.net, "rtt_ms", None))
        rtt_txt = f"{rtt:.1f} ms" if isinstance(rtt, (int, float)) else "-"
        conn = self.t("যুক্ত", "connected") if self.net.connected else self.t("বিচ্ছিন্ন", "disconnected")
        self.out(self.t(f"\n-- নেটওয়ার্ক: {self.args.host}:{self.args.port} ({conn}), RTT {rtt_txt}",
                        f"\n-- network: {self.args.host}:{self.args.port} ({conn}), RTT {rtt_txt}"))
        self.out(self.t(f"   বার্তা পাঠানো {st.get('msgs_sent', '-')} / পাওয়া {st.get('msgs_recv', '-')}"
                        f"   বাইট পাঠানো {st.get('bytes_sent', '-')} / পাওয়া {st.get('bytes_recv', '-')}",
                        f"   messages sent {st.get('msgs_sent', '-')} / received {st.get('msgs_recv', '-')}"
                        f"   bytes sent {st.get('bytes_sent', '-')} / received {st.get('bytes_recv', '-')}"))
        self.out(self.t(f"   পুনঃসংযোগ {st.get('reconnects', '-')}   দেরিতে ACK {st.get('acks_late', '-')}",
                        f"   reconnects {st.get('reconnects', '-')}   late ACKs {st.get('acks_late', '-')}"))
        last_txt = {True: "✔", False: "✖"}.get(fair.get("last_ok"), "-")
        commit = (fair.get("commit") or "-")[:16]
        self.out(self.t(f"   ন্যায্য ছক্কা: যাচাই সফল {fair.get('verified', '-')}, ব্যর্থ {fair.get('failed', '-')},"
                        f" শেষ ফল {last_txt}, পরের commit {commit}…",
                        f"   fair dice: verified {fair.get('verified', '-')}, failed {fair.get('failed', '-')},"
                        f" last {last_txt}, next commit {commit}..."))

    # -------------------------------------------------------------- run
    def run(self) -> int:
        """Returns the process exit code: 0 ok, 1 cannot connect, 2 refused by the server."""
        if not self.net.connect():
            self.out(self.t("সার্ভারে যুক্ত হওয়া গেল না। IP/পোর্ট ও ফায়ারওয়াল দেখুন।",
                            "Could not connect. Check IP/port and the firewall."))
            return 1
        # wait for WELCOME, or for a fatal refusal such as BAD_PASSWORD
        end = time.monotonic() + 10
        while not self.welcomed.is_set() and not self.done.is_set() and time.monotonic() < end:
            time.sleep(0.05)
        if self.fatal_code:
            self.net.close()
            return 2
        if not self.welcomed.is_set():
            self.out(self.t("সার্ভার সাড়া দিচ্ছে না।", "The server did not answer HELLO."))
        try:
            if self.args.bot:
                self.bot_loop()
            else:
                self.input_loop()
        except KeyboardInterrupt:
            pass
        self.net.close()
        return 2 if self.fatal_code else 0

    def input_loop(self):
        cmds = {"r": "ROLL", "roll": "ROLL", "b": "BUY", "buy": "BUY", "n": "DECLINE", "skip": "DECLINE",
                "e": "END_TURN", "end": "END_TURN", "bail": "PAY_BAIL", "card": "USE_CARD",
                "bankrupt": "BANKRUPT", "start": "START", "pass": "PASS_AUCTION",
                "accept": "TRADE_ACCEPT", "reject": "TRADE_REJECT", "cancel": "TRADE_CANCEL"}
        tile_cmds = {"build": "BUILD", "sell": "SELL_HOUSE", "mort": "MORTGAGE", "unmort": "UNMORTGAGE"}
        interactive = bool(sys.stdin) and sys.stdin.isatty()
        while not self.done.is_set():
            try:
                line = input().strip()
            except EOFError:
                if not interactive:      # stdin redirected/closed: keep watching until the end
                    while not self.done.wait(0.5):
                        pass
                break
            if not line:
                continue
            word, _, rest = line.partition(" ")
            word = word.lower()
            if word in ("quit", "exit", "q"):
                break
            try:
                self.handle_command(word, rest.strip(), cmds, tile_cmds)
            except CommandError as e:
                self.out("  !! " + (e.bn if self.lang == "bn" else e.en))

    def send_game(self, cmd: str, data: dict | None = None):
        if self.spectator:
            self.out(self.t("  !! আপনি দর্শক — খেলার কমান্ড দেওয়া যাবে না (চ্যাট করতে পারেন: say <লেখা>)।",
                            "  !! You are a spectator - game commands are not allowed (chat with: say <text>)."))
            return
        self.net.send(cmd, action_data(cmd, data, self.state))

    def handle_command(self, word, rest, cmds, tile_cmds):
        if word == "help":
            self.out(HELP_BN if self.lang == "bn" else HELP_EN)
        elif word in ("s", "status"):
            self.show_status()
        elif word == "board" and self.board:
            self.show_board()
        elif word == "mine" and self.board:
            self.show_board(only_mine=True)
        elif word == "t" and normalize_digits(rest).isdigit() and self.board:
            self.show_tile(int(normalize_digits(rest)) % 40)
        elif word == "stats" and self.board:
            for line in format_stats(self.state, self.board, self.lang):
                self.out(line)
        elif word == "net":
            self.show_net()
        elif word == "say":
            self.net.send("CHAT", {"text": rest})
        elif word == "bid":
            a = (self.state or {}).get("auction")
            if rest:
                amount = parse_amount(rest)
            elif a:
                amount = a.get("min_next", 0)            # plain 'bid' = the minimum allowed bid
            else:
                raise CommandError("No auction is running", "এখন কোনো নিলাম চলছে না")
            self.send_game("BID", {"amount": amount})
        elif word == "trade":
            data = parse_trade_args(rest, self.my_id)
            if self.board and not self.spectator:
                preview = dict(data, id="?")
                preview["from"] = self.my_id
                self.out("  -> " + describe_trade(preview, self.state, self.board, self.lang))
            self.send_game("TRADE_OFFER", data)
        elif word in cmds:
            self.send_game(cmds[word])
        elif word in tile_cmds and normalize_digits(rest).isdigit():
            self.send_game(tile_cmds[word], {"tile": int(normalize_digits(rest))})
        else:
            self.out(self.t("অজানা কমান্ড। 'help' লিখুন।", "Unknown command. Type 'help'."))

    # -------------------------------------------------------------- bot loop
    def bot_loop(self):
        """Decide on the LATEST state; states that arrive meanwhile are simply coalesced."""
        last_send = 0.0
        while not self.done.is_set():
            woke = self.wake.wait(BOT_TICK_S)
            self.wake.clear()
            if self.done.is_set():
                break
            if woke and self.args.bot_delay > 0:
                if self.done.wait(self.args.bot_delay):
                    break
            if woke and wants_to_bid(self.state, self.my_id):
                time.sleep(self.rng.uniform(0, BOT_AUCTION_JITTER_S))
            gap = BOT_MIN_GAP_S - (time.monotonic() - last_send)
            if gap > 0:
                time.sleep(gap)
            ready = getattr(self.args, "presentation_ready", None)
            if ready is not None and not (self.state or {}).get("auction"):
                ready.wait(timeout=35)  # Allow camera travel and two chained draws before a local bot acts.
            # Decide AND send while holding bot_lock: the reader thread cannot process
            # the reply before the request's seq number is stored in memory["awaiting"].
            if self.done.is_set():
                break
            with self.bot_lock:
                state = self.state
                if state is None or self.board is None or self.spectator:
                    continue
                self.memory["now"] = time.monotonic()
                choice = bot_decide(state, self.board, self.my_id, self.rng, self.memory)
                if not choice:
                    continue
                cmd, data = choice
                self.log.info(f"BOT    v{state.get('version')} phase={state.get('phase')} -> {cmd}"
                              f"{' ' + str(data) if data else ''}")
                seq = self.net.send(cmd, action_data(cmd, data, state))
                if self.memory.get("awaiting"):
                    self.memory["awaiting"]["seq"] = seq
                self.bot_sent += 1
                last_send = time.monotonic()


def main():
    setup_console_utf8()
    ap = argparse.ArgumentParser(description="ধনী হবার মজার খেলা - console client")
    ap.add_argument("--host", help="server IP address (e.g. 192.168.0.105)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--discovery-port", type=int, default=DISCOVERY_PORT, help="UDP port for LAN discovery")
    ap.add_argument("--name", required=True, help="your player name")
    ap.add_argument("--password", default=None, help="room password (when the server runs with --password)")
    ap.add_argument("--spectate", action="store_true", help="join as a spectator: watch and chat only")
    ap.add_argument("--discover", action="store_true", help="find a server on the LAN by UDP broadcast")
    ap.add_argument("--lang", choices=["bn", "en"], default="bn", help="game text language")
    ap.add_argument("--bot", action="store_true", help="play automatically (for testing)")
    ap.add_argument("--bot-delay", type=float, default=0.4, help="seconds a bot waits before acting")
    ap.add_argument("--autostart", type=int, default=0, help="bot host starts the game when N players joined")
    ap.add_argument("--exit-on-end", action="store_true", help="exit when the game is over")
    ap.add_argument("-v", "--verbose", action="store_true", help="also log heartbeats and ACK timings")
    args = ap.parse_args()
    if not (1 <= args.port <= 65535 and 1 <= args.discovery_port <= 65535):
        ap.error("TCP and discovery ports must be in 1..65535")
    log = make_logger("CLIENT", verbose=args.verbose, logfile_tag=args.name)

    if args.discover or not args.host:
        servers = discover_servers(log, port=args.discovery_port)
        if not servers:
            print("No server found on this LAN. Use --host <server-ip>.")
            sys.exit(1)
        for i, sv in enumerate(servers):
            lock = "  (পাসওয়ার্ড / locked)" if sv.get("locked") else ""
            print(f"  [{i}] {sv['name']}  {sv['ip']}:{sv['port']}  players {sv['players']}/{sv['max']}"
                  f"  ({sv['state']}){lock}")
        choice = 0
        if len(servers) > 1:
            try:
                choice = int(input("Choose server number: "))
            except (ValueError, EOFError):
                ap.error("Expected a server number")
            if not 0 <= choice < len(servers):
                ap.error("Choose a server number from the list")
        args.host, args.port = servers[choice]["ip"], servers[choice]["port"]

    sys.exit(ConsoleClient(args, log).run())


if __name__ == "__main__":
    main()
