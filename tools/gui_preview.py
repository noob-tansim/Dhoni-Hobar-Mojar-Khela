"""
tools/gui_preview.py - show the Tkinter GUI with synthetic game states (no server, no network).

    python tools/gui_preview.py                              # open the "midgame" scenario to look at
    python tools/gui_preview.py --scenario auction           # one scenario, interactive
    python tools/gui_preview.py --list                       # list the scenarios
    python tools/gui_preview.py --shot shots                 # save shots/<scenario>.png for every scenario
    python tools/gui_preview.py --shot shots --screen 1366x768   # lay the window out for a 1366x768 laptop
    python tools/gui_preview.py --selftest                   # check the token animation rules

How it works: client_gui.GameWindow is created with net=StubNet(), so no socket is
opened. The preview then puts WELCOME / EVENT / STATE messages into the window's
inbox queue - exactly as net_client would - and they follow protocol v2 (PLAN.md
section 4.2 and 4.4), so the screenshots show what a real game looks like.

Screenshots need Pillow (PIL.ImageGrab). With Windows display scaling (e.g. 125 %)
Tk works in logical pixels while the screen grab has physical pixels, so the
window rectangle is multiplied by  factor = grab_width / root.winfo_screenwidth().
"""
from __future__ import annotations

import argparse
import logging
import random
import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import client_gui as cg                                   # noqa: E402  (needs the sys.path line above)
from common import PROTOCOL_VERSION, load_game_data   # noqa: E402

LOG = logging.getLogger("gui_preview")
COMMIT = "9f2c4be17a0d58e3c6b1f4a29d7e05c8b3a6f1d2e4c7b9a0f5e3d1c2b4a69788"
NAMES = ["রহিম", "করিম", "সালমা", "নাদিয়া", "তানভীর", "মিতু"]


class StubNet:
    """Stands in for net_client.NetworkClient: the same attributes, and send() only records."""

    def __init__(self, player_id=1, spectator=False):
        self.player_id, self.spectator = player_id, spectator
        self.token = None if spectator else "preview-token"
        self.connected = True
        self.rtt_ms = 3.4
        self.stats = {"msgs_sent": 152, "msgs_recv": 418, "bytes_sent": 14230, "bytes_recv": 389120,
                      "reconnects": 1, "acks_late": 0, "rtt_ms": 3.4}
        self.fair = {"commit": COMMIT, "verified": 23, "failed": 0, "last_ok": True}
        self.sent: list[tuple[str, dict | None]] = []
        self._seq = 0

    def connect(self):
        return True

    def send(self, mtype, data=None):
        self._seq += 1
        self.sent.append((mtype, data))
        LOG.info(f"(stub) SEND {mtype} {data or ''}")
        return self._seq

    def close(self):
        self.connected = False


# ----------------------------------------------------------------------------- v2 message builders
_seq = [0]


def envelope(mtype, data):
    _seq[0] += 1
    return {"v": PROTOCOL_VERSION, "type": mtype, "seq": _seq[0], "ts": round(time.time(), 3), "data": data}


def welcome(data, pid, spectator=False, server_name="CSE-3111 ল্যাব রুম", locked=False):
    return envelope("WELCOME", {
        "player_id": pid, "spectator": spectator, "token": None if spectator else "preview-token",
        "reconnected": False, "host_id": 1, "server_name": server_name, "heartbeat": 5.0, "locked": locked,
        "board": {k: data[k] for k in ("tiles", "groups", "rules", "tokens", "meta")}})


def ev(kind, bn, en="", **extra):
    return {"kind": kind, "bn": bn, "en": en or kind, **extra}


def events(*evs):
    return envelope("EVENT", {"events": list(evs)})


def chat(name, text):
    return envelope("CHAT", {"name": name, "text": text})


def proof(ok=True):
    """A dice_proof event as NetworkClient hands it to the GUI (with 'verified' already set)."""
    return ev("dice_proof", "ন্যায্য ছক্কা: বীজ প্রকাশ করা হলো", "Fair dice: seed revealed", commit=COMMIT,
              seed="4be1" * 16, nonce="a3f09c2d11e8b7c4", rolls=[[4, 5]], verified=ok)


def player(pid, cash, pos, token=None, **kw):
    p = {"id": pid, "name": NAMES[pid - 1], "token": pid - 1 if token is None else token, "cash": cash, "pos": pos,
         "in_jail": False, "jail_turns": 0, "jail_cards": 0, "bankrupt": False, "connected": True}
    p.update(kw)
    return p


def make_stats(players, seed=7):
    rng = random.Random(seed)
    st = {str(p["id"]): {"rent_paid": rng.randrange(80, 900, 10), "rent_received": rng.randrange(60, 1200, 10),
                         "properties_bought": rng.randint(2, 8), "auctions_won": rng.randint(0, 3),
                         "trades_done": rng.randint(0, 2), "jail_visits": rng.randint(0, 3),
                         "passed_go": rng.randint(3, 9), "cards_drawn": rng.randint(2, 9),
                         "taxes_paid": rng.randrange(0, 400, 100)} for p in players}
    landings = [rng.randint(1, 9) for _ in range(40)]
    landings[10], landings[24], landings[0], landings[30] = 31, 18, 16, 0
    return {"players": st, "landings": landings}


def make_state(data, players, owners, *, state="playing", phase="roll", current=1, rnd=7, last_dice=None,
               pending_buy=None, auction=None, trade=None, winner=None, host_id=1, version=57, turn_left=None,
               auction_left=None, spectators=0, locked=False, stats=None):
    """A STATE message exactly like server._state(): engine snapshot v2 + the server-added fields."""
    tiles = {str(t): {"owner": o, "houses": h, "mortgaged": m} for t, (o, h, m) in owners.items()}
    groups = data["groups"]
    for p in players:                                      # net worth like the engine: cash + assets
        worth = p["cash"]
        for t, info in tiles.items():
            if info["owner"] == p["id"]:
                tile = data["tiles"][int(t)]
                worth += tile["price"] // 2 if info["mortgaged"] else tile["price"]
                if info["houses"]:
                    worth += info["houses"] * groups[tile["group"]]["house_cost"]
        p["net_worth"] = 0 if p["bankrupt"] else worth
    used_houses = sum(v["houses"] for v in tiles.values() if 1 <= v["houses"] <= 4)
    used_hotels = sum(1 for v in tiles.values() if v["houses"] == 5)
    return envelope("STATE", {
        "state": state, "phase": phase if state == "playing" else None, "round": rnd,
        "current": current, "pending_buy": pending_buy, "last_dice": last_dice, "extra_roll": False,
        "winner": winner, "players": players, "tiles": tiles,
        "auction": auction, "trade": trade,
        "bank": {"houses": data["rules"].get("house_supply", 32) - used_houses,
                 "hotels": data["rules"].get("hotel_supply", 12) - used_hotels},
        "stats": stats or make_stats(players),
        "host_id": host_id, "version": version, "turn_seconds_left": turn_left,
        "auction_seconds_left": auction_left, "dice_commit": COMMIT, "spectators": spectators, "locked": locked})


# Ownership used by most scenarios: tile -> (owner, houses, mortgaged)
OWNERS = {1: (1, 2, False), 3: (1, 2, False), 5: (1, 0, False), 12: (1, 0, False),
          6: (2, 3, False), 8: (2, 3, False), 9: (2, 4, False), 15: (2, 0, False),
          11: (3, 0, True), 13: (3, 0, False), 14: (3, 0, False), 16: (3, 0, False), 18: (3, 0, False),
          21: (4, 4, False), 23: (4, 4, False), 24: (4, 5, False), 25: (4, 0, False), 37: (4, 0, True),
          39: (4, 0, False)}


def history():
    """Log lines that make the event box look like a game in progress."""
    return [
        events(ev("join", "করিম রুমে যোগ দিয়েছেন"), ev("join", "সালমা রুমে যোগ দিয়েছেন"),
               ev("join", "নাদিয়া রুমে যোগ দিয়েছেন")),
        events(ev("start", "খেলা শুরু! চালের ক্রম: রহিম, করিম, সালমা, নাদিয়া")),
        events(ev("auction_won", "নিলাম শেষ: করিম 'ময়মনসিংহ স্টেশন' জিতলেন ৳১৭০ দিয়ে", pid=2, tile=15, amount=170)),
        events(ev("build", "নাদিয়া 'মেহেদী বাগ'-এ হোটেল বানালেন (৳১৫০)", pid=4)),
        chat("করিম", "এবার আমার ভাগ্য খুলবে!"),
        events(ev("disconnect", "নাদিয়া-এর সংযোগ বিচ্ছিন্ন — ১৮০ সেকেন্ড অপেক্ষা")),
    ]


def midgame_players():
    return [player(1, 640, 13), player(2, 1210, 10, in_jail=True, jail_turns=1),
            player(3, 455, 24, jail_cards=1), player(4, 980, 31, connected=False)]


def my_turn_batch():
    """The animated batch: রহিম rolls 4 + 5, walks 9 squares to নন্দী বাড়ী and pays rent."""
    return events(ev("turn", "এখন রহিম-এর চাল (রাউন্ড ৭)", pid=1),
                  ev("dice", "রহিম ছক্কা চাললেন: ৪ + ৫", pid=1, dice=[4, 5]),
                  ev("move", "রহিম ৯ ঘর এগিয়ে 'নন্দী বাড়ী'-এ গেলেন", pid=1, frm=4, to=13),
                  ev("pay", "রহিম সালমা-কে ৳২০ দিলেন ('নন্দী বাড়ী'-এর ভাড়া)", frm=1, to=3, amount=20),
                  proof(True))


def auction_state(data, me_spectating=False, **kw):
    players = [player(1, 640, 13), player(2, 1210, 10), player(3, 455, 24, jail_cards=1), player(4, 980, 26)]
    owners = dict(OWNERS)
    a = {"tile": 26, "high_bid": 180, "high_bidder": 2, "min_next": 190, "participants": [1, 2, 3, 4],
         "passed": [3]}
    return make_state(data, players, owners, phase="auction", current=4, last_dice=[2, 3], auction=a,
                      auction_left=7, spectators=2 if me_spectating else 1, **kw)


def auction_events():
    return events(ev("dice", "নাদিয়া ছক্কা চাললেন: ২ + ৩", pid=4, dice=[2, 3]),
                  ev("move", "নাদিয়া ৫ ঘর এগিয়ে 'লালদীঘির ময়দান'-এ গেলেন", pid=4, frm=21, to=26),
                  ev("offer", "'লালদীঘির ময়দান' কারো নয় — দাম ৳২৬০। কিনবেন?", pid=4),
                  ev("auction_start", "নাদিয়া কিনলেন না — 'লালদীঘির ময়দান' নিলামে উঠল!", tile=26),
                  ev("bid", "করিম ৳১২০ ডাক দিলেন", pid=2, tile=26, amount=120),
                  ev("bid", "রহিম ৳১৫০ ডাক দিলেন", pid=1, tile=26, amount=150),
                  ev("auction_pass", "সালমা নিলামে পাস দিলেন", pid=3),
                  ev("bid", "করিম ৳১৮০ ডাক দিলেন", pid=2, tile=26, amount=180),
                  proof(True))


# ----------------------------------------------------------------------------- scenarios
def new_window(root, args, pid=1, spectator=False, name="রহিম"):
    net = StubNet(pid, spectator)
    win = cg.GameWindow(root, name, "192.168.0.105", 5050, spectate=spectator, mute=True, net=net, log=LOG,
                        screen=args.screen)
    win.inbox.put(("status", ("connected", "info")))     # what net_client reports after the handshake
    root.preview_windows = getattr(root, "preview_windows", []) + [win]
    return win


def feed(win, *msgs):
    for m in msgs:
        win.inbox.put(("msg", m))           # the same path net_client uses (poll() picks them up)


def sc_connect(root, data, args):
    cw = cg.ConnectWindow(root, {"name": "রহিম", "host": "192.168.0.105", "port": 5050, "password": "secret"},
                          lambda *a: None)
    cw.show_servers([
        {"name": "CSE-3111 ল্যাব রুম", "ip": "192.168.0.105", "port": 5050, "version": 2, "state": "lobby",
         "players": 3, "max": 6, "locked": True},
        {"name": "Hall-B Monopoly", "ip": "192.168.0.112", "port": 5050, "version": 2, "state": "playing",
         "players": 4, "max": 6, "locked": False}])
    cw.found.selection_set(0)
    return [("connect", root)]


def sc_lobby(root, data, args):
    win = new_window(root, args)
    players = [player(1, 1500, 0), player(2, 1500, 0), player(3, 1500, 0)]
    feed(win, welcome(data, 1, locked=True),
         events(ev("join", "রহিম রুমে যোগ দিয়েছেন")), events(ev("join", "করিম রুমে যোগ দিয়েছেন")),
         events(ev("join", "সালমা রুমে যোগ দিয়েছেন")), chat("সালমা", "সবাই এসে গেলে শুরু করুন!"),
         make_state(data, players, {}, state="lobby", current=None, rnd=0, spectators=1, locked=True,
                    stats={"players": {str(p["id"]): {} for p in players}, "landings": [0] * 40}))
    pump(root, 0.6)
    if win.guide:
        win.guide.skip.invoke()
    return [("lobby", root)]


def sc_guide(root, data, args):
    sc_lobby(root, data, args)
    root.preview_windows[-1].show_rules()
    pump(root, .2)
    return [("guide", root)]


def _midgame(root, data, args, animate=True):
    """রহিম's turn in round 7: he rolled 4 + 5, walked to নন্দী বাড়ী and paid সালমা ৳২০ rent."""
    win = new_window(root, args)
    feed(win, welcome(data, 1), *history())
    feed(win, make_state(data, midgame_players(), OWNERS, phase="roll", current=1, last_dice=[3, 3],
                         turn_left=55, version=56))
    if animate:
        feed(win, my_turn_batch())
    feed(win, make_state(data, midgame_players(), OWNERS, phase="act", current=1, last_dice=[4, 5],
                         turn_left=48, version=57))
    pump(root, 0.3)
    return win


def sc_myturn(root, data, args):
    """Start of my turn: the big gold 'ছক্কা চালুন' button."""
    win = new_window(root, args)
    players = midgame_players()
    players[0]["pos"] = 4
    feed(win, welcome(data, 1), *history(),
         events(ev("turn", "এখন রহিম-এর চাল (রাউন্ড ৭)", pid=1)),
         make_state(data, players, OWNERS, phase="roll", current=1, last_dice=[3, 3], turn_left=58))
    pump(root, .3)
    return [("myturn", root)]


def sc_midgame(root, data, args):
    win = _midgame(root, data, args)
    wait_for_landing(root, win)
    return [("midgame", root)]


def sc_buy(root, data, args):
    """Buy prompt: I landed on an unowned square (খুলশী, ৳২৮০)."""
    win = new_window(root, args)
    players = midgame_players()
    players[0]["pos"] = 29
    feed(win, welcome(data, 1), *history(),
         make_state(data, midgame_players(), OWNERS, phase="roll", current=1, turn_left=55),
         events(ev("dice", "রহিম ছক্কা চাললেন: ৬ + ৪", pid=1, dice=[6, 4]),
                ev("move", "রহিম ১০ ঘর এগিয়ে 'খুলশী'-এ গেলেন", pid=1, frm=19, to=29),
                ev("offer", "'খুলশী' কারো নয় — দাম ৳২৮০। কিনবেন?", pid=1, tile=29), proof(True)),
         make_state(data, players, OWNERS, phase="buy", current=1, pending_buy=29, last_dice=[6, 4], turn_left=50))
    wait_for_landing(root, win)
    return [("buy", root)]


def sc_card(root, data, args):
    """A chance card was drawn: the card face shows on the felt for about 3 s."""
    win = new_window(root, args)
    players = midgame_players()
    players[0]["pos"] = 22
    players[0]["cash"] += 50
    feed(win, welcome(data, 1), *history(),
         make_state(data, midgame_players(), OWNERS, phase="roll", current=1, turn_left=55),
         events(ev("dice", "রহিম ছক্কা চাললেন: ৫ + ৪", pid=1, dice=[5, 4]),
                ev("move", "রহিম ৯ ঘর এগিয়ে 'সুযোগ'-এ গেলেন", pid=1, frm=13, to=22),
                ev("card", "সুযোগ গ্রহণ: ব্যাংক আপনাকে ৳৫০ লভ্যাংশ দিয়েছে।", pid=1, card="S07", deck="chance"),
                ev("collect", "রহিম ব্যাংক থেকে ৳৫০ পেলেন (কার্ড)", to=1, amount=50), proof(True)),
         make_state(data, players, OWNERS, phase="act", current=1, last_dice=[5, 4], turn_left=50))
    wait_for_card(root, win)
    return [("card", root)]


def sc_debt(root, data, args):
    """I owe more than I have: red primary button, the সম্পদ tab with sell/mortgage buttons."""
    win = new_window(root, args)
    players = midgame_players()
    players[0].update(cash=-310, pos=24)
    feed(win, welcome(data, 1), *history(),
         events(ev("pay", "রহিম নাদিয়া-কে ৳১,১০০ দিলেন ('মেহেদী বাগ'-এর ভাড়া)", frm=1, to=4, amount=1100),
                ev("debt", "রহিম-এর ঋণ ৳৩১০ — বাড়ি বিক্রি বা বন্ধক দিয়ে শোধ করুন, নইলে দেউলিয়া", pid=1)),
         make_state(data, players, OWNERS, phase="debt", current=1, last_dice=[6, 5], turn_left=50))
    pump(root, 1.0)
    win.select_tab("assets")
    pump(root, 2.0)
    return [("debt", root)]


def sc_jail(root, data, args):
    """I am in jail at the start of my turn: bail / jail card buttons."""
    win = new_window(root, args)
    players = midgame_players()
    players[0].update(pos=10, in_jail=True, jail_turns=1, jail_cards=1)
    players[1].update(in_jail=False, pos=16)
    feed(win, welcome(data, 1), *history(),
         events(ev("jail", "রহিম জেলে গেলেন!", pid=1), ev("turn", "এখন রহিম-এর চাল (রাউন্ড ৮)", pid=1)),
         make_state(data, players, OWNERS, phase="roll", current=1, rnd=8, last_dice=[2, 2], turn_left=58))
    pump(root, 3.2)
    return [("jail", root)]


def sc_tooltip(root, data, args):
    """Hover tooltip: the deed of a square next to the mouse."""
    win = _midgame(root, data, args, animate=False)
    pump(root, 0.6)
    x1, y1 = win.table.view.point(26)
    x1 -= win.canvas.canvasx(0)
    win.show_tooltip(26, win.canvas.winfo_rootx() + int(x1), win.canvas.winfo_rooty() + int(y1))
    pump(root, 0.2)
    return [("tooltip", root)]


def sc_deed(root, data, args):
    """Clicking my own square: its deed with the manage buttons."""
    win = _midgame(root, data, args, animate=False)
    pump(root, 0.6)
    popup = win.open_deed_popup(3, root.winfo_rootx() + 200, root.winfo_rooty() + 200, manage=True)
    return [("deed_popup", popup)]


def sc_mortgaged(root, data, args):
    """The popup of a mortgaged square: the 'বন্ধক' stamp and the unmortgage cost."""
    win = _midgame(root, data, args, animate=False)
    pump(root, 0.4)
    owners = dict(OWNERS)
    owners[12] = (1, 0, True)
    feed(win, make_state(data, midgame_players(), owners, phase="act", current=1, last_dice=[4, 5], turn_left=40))
    pump(root, 0.3)
    popup = win.open_deed_popup(12, root.winfo_rootx() + 200, root.winfo_rooty() + 330, manage=True)
    return [("deed_mortgaged", popup)]


def _tab(name):
    def sc(root, data, args):
        win = _midgame(root, data, args, animate=False)
        if name == "net":
            win.net.fair = {"commit": COMMIT, "verified": 23, "failed": 1, "last_ok": True}
            feed(win, events(ev("info", "(পরীক্ষা) সার্ভারের পাঠানো একটি প্রমাণ ইচ্ছে করে বিকৃত করা হলো"),
                             proof(False)))
        if name == "chat":
            feed(win, chat("সালমা", "রহিম ভাই, নন্দী বাড়ী আমার! ভাড়া দিন :)"), chat("রহিম", "দিচ্ছি দিচ্ছি"))
        pump(root, 0.8)
        win.select_tab(name)
        pump(root, 2.6)
        return [(f"tab_{name}", root)]
    return sc


def sc_auction(root, data, args):
    win = new_window(root, args)
    feed(win, welcome(data, 1), *history())
    feed(win, auction_events(), auction_state(data))
    pump(root, 1.8)
    return [("auction", root)]


def sc_trade_offer(root, data, args):
    win = new_window(root, args)
    tr = {"id": 3, "from": 2, "to": 1, "give_tiles": [15], "give_cash": 100, "want_tiles": [12], "want_cash": 0}
    players = midgame_players()
    players[1].update(in_jail=False, pos=15)
    feed(win, welcome(data, 1), *history(),
         events(ev("trade_offer", "করিম রহিম-কে লেনদেনের প্রস্তাব দিলেন", pid=2, trade=tr)),
         make_state(data, players, OWNERS, phase="act", current=2, last_dice=[2, 3], trade=tr, turn_left=40))
    pump(root, 3.0)
    return [("trade_offer", root)]


def sc_trade_pending(root, data, args):
    win = new_window(root, args)
    tr = {"id": 4, "from": 1, "to": 3, "give_tiles": [12], "give_cash": 0, "want_tiles": [11], "want_cash": 50}
    feed(win, welcome(data, 1), *history(),
         events(ev("trade_offer", "রহিম সালমা-কে লেনদেনের প্রস্তাব দিলেন", pid=1, trade=tr)),
         make_state(data, midgame_players(), OWNERS, phase="act", current=1, last_dice=[4, 5], trade=tr,
                    turn_left=38))
    pump(root, 3.0)
    return [("trade_pending", root)]


def sc_trade_dialog(root, data, args):
    win = _midgame(root, data, args, animate=False)
    pump(root, 0.5)
    dlg = win.open_trade_dialog()
    dlg.target.current(1)                     # সালমা
    dlg.fill_want()
    dlg.give_vars[12].set(1)
    dlg.want_vars[11].set(1)
    dlg.give_cash.set("50")
    pump(root, 0.3)
    return [("trade_dialog", dlg.top)]


def sc_gameover(root, data, args):
    win = new_window(root, args)
    players = [player(1, 935, 19), player(2, 610, 10, in_jail=True), player(3, 0, 24, bankrupt=True),
               player(4, 1870, 39)]
    owners = {k: v for k, v in OWNERS.items() if v[0] != 3}
    feed(win, welcome(data, 1), *history(),
         events(ev("bankrupt", "সালমা দেউলিয়া হয়ে গেলেন! তাঁর জমি পেলেন নাদিয়া", pid=3, creditor=4),
                ev("game_over", "খেলা শেষ! ২৫ রাউন্ড পূর্ণ — সবচেয়ে ধনী নাদিয়া বিজয়ী", pid=4)),
         make_state(data, players, owners, state="over", current=4, rnd=25, winner=4, last_dice=[6, 2]),
         envelope("GAME_OVER", {"winner": 4, "name": "নাদিয়া"}))
    pump(root, 3.0)                           # the stats window opens 1.2 s after the final STATE
    shots = [("gameover_main", root)]
    if win.game_over_window:
        shots.insert(0, ("gameover", win.game_over_window.top))
    return shots


def sc_spectator(root, data, args):
    win = new_window(root, args, pid=None, spectator=True, name="অতিথি")
    feed(win, welcome(data, None, spectator=True), *history(), auction_events(),
         auction_state(data, me_spectating=True), chat("অতিথি (দর্শক)", "দারুণ নিলাম চলছে!"))
    pump(root, 1.8)
    return [("spectator", root)]


def sc_crowded(root, data, args):
    """Worst case for the layout: 6 players, an auction AND an open trade at the same time."""
    win = new_window(root, args)
    players = midgame_players() + [player(5, 720, 29), player(6, 135300, 38)]
    owners = dict(OWNERS)
    owners.update({27: (5, 0, False), 28: (6, 0, False), 31: (6, 0, False), 32: (6, 0, False)})
    tr = {"id": 6, "from": 5, "to": 1, "give_tiles": [27], "give_cash": 150, "want_tiles": [5], "want_cash": 0}
    a = {"tile": 29, "high_bid": 0, "high_bidder": None, "min_next": 10, "participants": [5, 6, 1, 2, 3, 4],
         "passed": []}
    feed(win, welcome(data, 1), *history(),
         events(ev("trade_offer", "তানভীর রহিম-কে লেনদেনের প্রস্তাব দিলেন", pid=5, trade=tr),
                ev("dice", "তানভীর ছক্কা চাললেন: ১ + ৩", pid=5, dice=[1, 3]),
                ev("move", "তানভীর ৪ ঘর এগিয়ে 'খুলশী'-এ গেলেন", pid=5, frm=25, to=29),
                ev("auction_start", "তানভীর কিনলেন না — 'খুলশী' নিলামে উঠল!", pid=5, tile=29), proof(True)),
         make_state(data, players, owners, phase="auction", current=5, last_dice=[1, 3], auction=a, trade=tr,
                    auction_left=15, spectators=3))
    pump(root, 1.8)
    return [("crowded", root)]


SCENARIOS = {"connect": sc_connect, "lobby": sc_lobby, "guide": sc_guide, "myturn": sc_myturn, "midgame": sc_midgame,
             "buy": sc_buy, "card": sc_card, "auction": sc_auction, "trade_offer": sc_trade_offer,
             "trade_pending": sc_trade_pending, "trade_dialog": sc_trade_dialog, "debt": sc_debt,
             "jail": sc_jail, "tooltip": sc_tooltip, "deed": sc_deed, "mortgaged": sc_mortgaged, "tab_chat": _tab("chat"),
             "tab_assets": _tab("assets"), "tab_stats": _tab("stats"), "tab_net": _tab("net"),
             "gameover": sc_gameover, "spectator": sc_spectator, "crowded": sc_crowded}


# ----------------------------------------------------------------------------- running and capturing
def pump(root, seconds):
    """Run the Tk event loop for a while (after() timers fire, the inbox is polled)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.01)


def grab(widget, path: Path):
    """Save a PNG of one window, title bar included, correcting for display scaling."""
    try:
        from PIL import ImageGrab
    except ImportError:
        sys.exit("Screenshots need Pillow:  python -m pip install pillow   (only for this preview tool)")
    top = widget.winfo_toplevel()
    top.lift()
    top.attributes("-topmost", True)
    for w in top.winfo_children():                         # keep tooltips / popups above their window
        if isinstance(w, tk.Toplevel) and w.winfo_ismapped():
            w.attributes("-topmost", True)
            w.lift()
    pump(top, 0.4)
    full = ImageGrab.grab()
    f = full.size[0] / top.winfo_screenwidth()             # 1.25 at 125 % display scaling
    x0, y0 = top.winfo_rootx() - 1, top.winfo_y()           # winfo_y = top of the title bar
    x1, y1 = top.winfo_rootx() + top.winfo_width() + 1, top.winfo_rooty() + top.winfo_height() + 1
    full.crop((int(x0 * f), int(y0 * f), int(x1 * f), int(y1 * f))).save(path)
    top.attributes("-topmost", False)
    print(f"saved {path}  ({x1 - x0}x{y1 - y0} logical px, window {top.winfo_width()}x{top.winfo_height()})")


def wait_for_card(root, win, timeout=16):
    until = time.monotonic() + timeout
    while not win.canvas.find_withtag("revealed"):
        if time.monotonic() > until:
            raise RuntimeError("the card face did not appear")
        pump(root, .02)


def wait_for_landing(root, win, timeout=25):
    pump(root, .1)  # allow queued events to start the animation
    until = time.monotonic() + timeout
    while win.animating() and time.monotonic() < until:
        pump(root, .04)
    if win.animating():
        raise RuntimeError("the token did not finish its route")


def selftest(args) -> int:
    """Check the animation contract and the bid buttons, and measure the STATE render time."""
    data = load_game_data()
    root = tk.Tk()
    fails = []
    win = None
    try:
        win = _midgame(root, data, args)
        wait_for_landing(root, win)
        if win.table.mode != "square" or win.tok_xy != win._targets():
            fails.append("the landing did not restore the overview positions")
        if not win.primary.winfo_ismapped() or win.primary.winfo_toplevel() != root:
            fails.append("the local decision panel did not return after the landing")
        def check_prompt():
            button = win.primary
            x = button.winfo_rootx() - root.winfo_rootx() + button.winfo_width() / 2
            y = button.winfo_rooty() - root.winfo_rooty() + button.winfo_height() / 2
            if max(abs(x - root.winfo_width()/2), abs(y - root.winfo_height()/2)) > 1:
                fails.append(f"primary action is off-center at {x}, {y}")
            if win.canvas.find_withtag("dice") or win.canvas.find_withtag("fair"):
                fails.append("the previous roll was left on the board")

        check_prompt()
        if root.winfo_width() != root.winfo_height() or any(root.resizable()):
            fails.append("the match window must be a fixed square")
        if win.cards.winfo_y() >= win.canvas.winfo_y() or win.details.winfo_ismapped():
            fails.append("expected a balance strip above the board and the details panel closed")
        win.cards.event_generate("<Button-1>", x=10, y=10)
        pump(root, .08)
        if not win.details.winfo_ismapped() or win.nb.select() != str(win.tabs["players"]):
            fails.append("clicking the strip should reveal player details")
        win.escape(argparse.Namespace(widget=root))
        win.add_chat("test", "hello")
        if not win.unread:
            fails.append("hidden chat lost its unread badge")
        win.shortcuts["chat"].invoke()
        pump(root, .08)
        if win.unread or not win.chat_entry.winfo_ismapped():
            fails.append("chat shortcut did not open the conversation")
        win.hide_details()
        players = midgame_players() + [player(5, 720, 29), player(6, 135300, 38)]
        players[0].update(pos=4, cash=660)
        players[2].update(cash=435)
        feed(win, make_state(data, players, OWNERS, phase="roll", current=6))
        pump(root, .15)
        def balance_shown(pid, cash):
            return any(win.cards.itemcget(item, "text") == cg.taka(cash)
                       for item in win.cards.find_withtag(f"seat{pid}") if win.cards.type(item) == "text")

        for p in players:
            x0, y0, x1, y1 = win.card_boxes[p["id"]]
            if not balance_shown(p["id"], p["cash"]) or x1 > root.winfo_width():
                fails.append(f"missing or clipped balance for {p['id']}")
        widths = [r-l for l, _, r, _ in win.card_boxes.values()]
        if widths[-1] <= max(widths[:-1]):
            fails.append("active seat did not expand")
        # 1. a walk of 9 squares: the token is held at 'frm' during the tumble, then walks square by square
        flights = win._fly_n
        feed(win, my_turn_batch(), make_state(data, midgame_players(), OWNERS, phase="act", current=1,
                                              last_dice=[4, 5]))
        pump(root, 0.25)
        if win.anim_pos.get(1) != 4:
            fails.append(f"token should wait on square 4 during the dice tumble, is {win.anim_pos.get(1)}")
        if not win._turning or win.primary.winfo_ismapped():
            fails.append("expected the square to tilt with the controls hidden")
        pump(root, (cg.motion.TURN_MS + cg.motion.THROW_MS) / 1000)
        if win.table.mode != "throw":
            fails.append("dice did not settle on the tilted board")
        if len([i for i in win.canvas.find_withtag("dice") if win.canvas.type(i) == "image"]) != 2:
            fails.append("both dice should be visible during the roll")
        if not win._tumble_faces or any(p.frame != cg.motion.ROLL_FRAMES - 1 for p in win._tumble_faces):
            fails.append("the settled dice were not held for reading")
        if win.anim_pos.get(1) != 4:
            fails.append("the token started moving before the dice could be read")
        pump(root, cg.motion.READ_MS / 1000 + .1)
        if not win._turning or win.anim_pos.get(1) != 4:
            fails.append("the camera should approach the stationary token after the roll")
        pump(root, (cg.motion.FOCUS_MS + cg.motion.FOCUS_HOLD_MS) / 1000)
        if not win.table.close:
            fails.append("the follow camera never took over")
        mid = win.anim_pos.get(1)
        if mid is None or not 4 < mid < 13:
            fails.append(f"token should be walking between 4 and 13, is {mid}")
        if win._fly_n != flights or not balance_shown(1, 660) or not balance_shown(3, 435):
            fails.append("rent appeared before landing")
        # 2. messages that arrive during the walk wait for the landing; Escape skips the walk
        feed(win, events(ev("spectator", "একজন দর্শক এসেছেন")),
             make_state(data, midgame_players(), OWNERS, phase="act", current=1, last_dice=[4, 5]))
        pump(root, 0.3)
        if not win.animating() or win.anim_pos.get(1, 0) < mid or win._fly_n != flights:
            fails.append("a spectator joining cut off the walk")
        win.escape(argparse.Namespace(widget=root))
        pump(root, 0.08)
        if win.animating() or win._backlog:
            fails.append("Escape did not finish the animation and show the waiting state")
        if win.table.mode != "square" or win.tok_xy != win._targets():
            fails.append("interruption left an offset or airborne piece")
        if win._fly_n != flights + 1 or not balance_shown(1, 640) or not balance_shown(3, 455):
            fails.append("skipping a walk must settle rent exactly once")
        # Camera-off play still uses the animated pose and restores its resting sprite.
        win.camera = False
        cues = []
        play = win.sfx
        win.sfx = cues.append
        win._start_animation([{"kind": "move", "pid": 1, "frm": 11, "to": 13}], [1, 1])
        wait_for_landing(root, win)
        win.sfx = play
        win.camera = True
        if cues != ["dice", "impact1", "impact2", "impact3", "step", "land"]:
            fails.append(f"unexpected impact sounds: {cues}")
        if win.table.mode != "square" or win.tok_xy != win._targets():
            fails.append("overview-only move left a misplaced piece")
        # Chance on 36 can send a player back three spaces to Community Chest on 33.
        players = midgame_players()
        players[0].update(pos=33, cash=players[0]["cash"] + 100)
        feed(win, events(ev("move", "", pid=1, frm=35, to=36),
                         ev("card", "সুযোগ গ্রহণ: তিন ঘর পিছিয়ে যান।", pid=1, deck="chance"),
                         ev("move", "", pid=1, frm=36, to=33),
                         ev("card", "ভাগ্য পরীক্ষা: ঈদ বোনাস!", pid=1, deck="community"),
                         ev("collect", "ঈদ বোনাস", to=1, amount=100)),
             make_state(data, players, OWNERS, phase="act", current=1))
        for position, body in [(36, "তিন ঘর পিছিয়ে যান।"), (33, "ঈদ বোনাস!")]:
            wait_for_card(root, win)
            texts = [win.canvas.itemcget(item, "text") for item in win.canvas.find_withtag("revealed")
                     if win.canvas.type(item) == "text"]
            deck = "chance" if position == 36 else "community"
            cx, cy, _, _ = win.table.deck_slot(deck)
            if not win.table.close or max(abs(cx-cg.mid()), abs(cy-cg.mid())) > 1:
                fails.append(f"camera missed the {deck} stack")
            if body not in texts or win.anim_pos.get(1) != position:
                fails.append(f"wrong card or position at {position}: {texts}")
            if win.primary.winfo_ismapped() or not balance_shown(1, 640 if position == 36 else 740):
                fails.append(f"controls or balances changed too early at {position}")
            win.canvas.event_generate("<Button-1>", x=win.table_width//2, y=win.canvas_size//2)
            pump(root, .07)
        wait_for_landing(root, win)
        if win.table.mode != "square" or win.canvas.find_withtag("cardpop") or not win.primary.winfo_ismapped():
            fails.append("card dismissal did not restore play")
        win.camera = False
        win._start_animation([ev("card", "ভাগ্য পরীক্ষা: ঈদ বোনাস!", deck="community")], None)
        pump(root, .15)
        if not win.canvas.find_withtag("cardback") or win.canvas.find_withtag("revealed"):
            fails.append("expected a face-down card during lift")
        pump(root, (cg.card_draw.LIFT_MS + cg.card_draw.FLIP_MS * .65) / 1000 - .15)
        visible = [win.canvas.itemcget(i, "text") for i in win.canvas.find_withtag("cardfront")
                   if win.canvas.type(i) == "text" and win.canvas.itemcget(i, "state") == "normal"]
        if "ঈদ বোনাস!" not in visible or win.canvas.find_withtag("revealed") or win.table.mode != "square":
            fails.append("the instruction should turn with the face before it settles")
        win.escape(argparse.Namespace(widget=root))
        if win.canvas.find_withtag("cardpop") or win._anim_job or win._before_move:
            fails.append("Escape left an unfinished card draw")
        # A roll with no movement (e.g. a jail attempt) must restore the controls too.
        win.camera = False
        win._start_animation([], [1, 3])
        wait_for_landing(root, win)
        win.camera = True
        if not win.primary.winfo_ismapped() or win.animating():
            fails.append("no-move roll left the decision panel hidden")
        feed(win, make_state(data, midgame_players(), OWNERS, phase="roll", current=1, last_dice=[4, 4]))
        pump(root, .15)
        check_prompt()
        win.net.sent.clear()
        win.primary.invoke()
        if not win.net.sent or win.net.sent[-1][0] != "ROLL":
            fails.append("doubles did not offer another roll")
        # 3. long or backward moves jump
        win._start_animation([{"kind": "move", "pid": 2, "frm": 10, "to": 30}], None)
        if win.anim_queue and win.anim_queue[0][1] != [30]:
            fails.append(f"a 20-square move should jump, path {win.anim_queue[0][1]}")
        win._finish_animation()
        win._start_animation([{"kind": "move", "pid": 2, "frm": 13, "to": 10}], None)
        if win.anim_queue and win.anim_queue[0][1] != [10]:
            fails.append("a backward move should jump")
        win._finish_animation()
        win._start_animation([{"kind": "move", "pid": 1, "frm": 13, "to": 20}], [4, 3])
        pump(root, .2)
        win.escape(argparse.Namespace(widget=win.root))
        if win.animating() or win._tumble_job or win._anim_job:
            fails.append("Escape left pending animation callbacks")
        win._start_animation([{"kind": "move", "pid": 1, "frm": 13, "to": 20}], [4, 3])
        # 4. quick-bid buttons send max(min_next, high_bid + inc)
        feed(win, auction_state(data))
        pump(root, 0.3)
        if win.animating() or win.primary.winfo_ismapped() or win.table.mode != "square":
            fails.append("auction did not interrupt the roll")
        win.net.sent.clear()
        for b in win.ov_widgets["quick"]:
            b.invoke()
        if win.net.sent != [("BID", {"amount": 190}), ("BID", {"amount": 230}), ("BID", {"amount": 280})]:
            fails.append(f"bid buttons sent {win.net.sent}")
        # 5. render time: 60 STATEs that each change cash, a square and the current player
        times = []
        for k in range(60):
            players = midgame_players()
            players[0]["cash"] = 600 + k
            owners = dict(OWNERS)
            owners[27] = (1 + k % 4, k % 3, False)
            feed(win, make_state(data, players, owners, phase="act", current=1 + k % 4, last_dice=[4, 5],
                                 turn_left=40, version=100 + k))
            pump(root, 0.03)
            times.append(win.last_render_ms)
        worst = sorted(range(len(times)), key=lambda k: -times[k])[:3]
        print("slowest renders (STATE #: ms):", ", ".join(f"{k}: {times[k]:.1f}" for k in worst))
        times.sort()
        avg = sum(times) / len(times)
        print(f"render: {len(times)} STATEs  avg {avg:.2f} ms  median {times[len(times) // 2]:.2f} ms  "
              f"max {times[-1]:.2f} ms  (target < 10 ms)")
        if times[len(times) // 2] >= 10:
            fails.append(f"median render {times[len(times) // 2]:.1f} ms is not under 10 ms")
        # 6. coalescing: 20 STATEs in one go are rendered once
        win.render_count = 0
        for k in range(20):
            feed(win, make_state(data, midgame_players(), OWNERS, phase="act", current=1, version=300 + k))
        pump(root, 0.3)
        if win.render_count != 1:
            fails.append(f"20 queued STATEs caused {win.render_count} renders (expected 1)")
        # 7. spectators: action bar hidden, never '#None' in the title
        win.shutdown()
        root.destroy()
        root = tk.Tk()
        win = new_window(root, args, pid=None, spectator=True, name="অতিথি")
        feed(win, welcome(data, None, spectator=True), auction_state(data, me_spectating=True))
        pump(root, 0.5)
        if "None" in root.title() or "দর্শক" not in root.title():
            fails.append(f"spectator title {root.title()!r}")
        if win.action_bar.winfo_ismapped():
            fails.append("spectator still sees the action bar")
        if win.guide:
            fails.append("unexpected tutorial for spectator")
        # 8. Cover a fresh lobby once, allow skipping, and yield to the host.
        win.shutdown()
        root.destroy()
        root = tk.Tk()
        win = new_window(root, args)
        lobby = make_state(data, midgame_players(), {}, state="lobby", current=None, rnd=0)
        feed(win, welcome(data, 1), lobby)
        pump(root, .4)
        if not win.guide:
            fails.append("no tutorial on lobby entry")
        else:
            win.guide.next.invoke()
            win.guide.back.invoke()
            if win.guide.index != 0:
                fails.append("guide navigation")
            win.guide.skip.invoke()
            feed(win, lobby)
            pump(root, .1)
            if win.guide:
                fails.append("guide reopened on a lobby update")
            win.show_rules()
            feed(win, make_state(data, midgame_players(), {}, phase="roll", current=2))
            pump(root, .15)
            if win.guide:
                fails.append("guide still visible after the host started")
    finally:
        if win is not None:
            win.shutdown()
        root.destroy()
    for f in fails:
        print("FAIL:", f)
    print("selftest:", "OK" if not fails else f"{len(fails)} failure(s)")
    return 1 if fails else 0


def main(argv=None):
    cg.native_display()
    ap = argparse.ArgumentParser(description="Preview the GUI with synthetic protocol-v2 states")
    ap.add_argument("--scenario", default=None, help="scenario name, comma list or 'all' (see --list)")
    ap.add_argument("--shot", metavar="DIR", help="save a PNG per scenario into DIR and exit")
    ap.add_argument("--screen", default=None, help="lay out for this screen size, e.g. 1366x768")
    ap.add_argument("--list", action="store_true", help="list the scenarios")
    ap.add_argument("--selftest", action="store_true", help="check the animation and bid rules, then exit")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    if args.screen:
        w, h = args.screen.lower().split("x")
        args.screen = (int(w), int(h))
    if args.list:
        print("\n".join(SCENARIOS))
        return 0
    if args.selftest:
        return selftest(args)
    data = load_game_data()
    names = (list(SCENARIOS) if args.scenario in (None, "all") and args.shot
             else (args.scenario or "midgame").split(","))
    for n in names:
        if n not in SCENARIOS:
            sys.exit(f"unknown scenario {n!r}; choose from: {', '.join(SCENARIOS)}")
    if not args.shot:
        root = tk.Tk()
        SCENARIOS[names[0]](root, data, args)
        root.mainloop()
        return 0
    out = Path(args.shot)
    out.mkdir(parents=True, exist_ok=True)
    for n in names:
        root = tk.Tk()
        try:
            shots = SCENARIOS[n](root, data, args)
            for fname, widget in shots:
                grab(widget, out / f"{fname}.png")
        finally:
            for w in getattr(root, "preview_windows", []):
                w.shutdown()
            root.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())
