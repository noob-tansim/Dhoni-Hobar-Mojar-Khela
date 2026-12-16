"""
client_gui.py - Tkinter (built into Python) graphical client for ধনী হবার মজার খেলা.

    python client_gui.py                                   (main menu)
    python client_gui.py --host 192.168.0.105 --name Rahim
    python client_gui.py --host 192.168.0.105 --name Guest --spectate --password secret --mute

Look: "Bangla festive table" - a dark slate table, a cream board with saturated
colour bands, a green felt centre with a red sun disc and gold rule. Gold always
means "your action / your turn", red means debt or danger, green means money gained.

Layout (fits 1366x768 and larger; everything scales with the screen height):
    left   the board, as large as the window height allows
    right  player cards -> action bar -> (incoming trade card) -> notebook with the tabs
           ঘটনা (events) · চ্যাট (chat) · সম্পদ (my assets) · পরিসংখ্যান (stats) · নেটওয়ার্ক (network)

Performance: the static board is drawn ONCE. A STATE only updates the items that
changed (found by canvas tags), and when several STATEs arrive in one frame only the
newest is rendered (after_idle coalescing). Every animation runs on after() timers.

Threading rule: Tkinter may ONLY be touched from the main thread. The network thread
never calls Tk; it puts messages into self.inbox and the GUI polls that queue every
16 ms with root.after(). Short WAV effects play on a separate worker thread.
"""
from __future__ import annotations

import argparse
import math
import os
import queue
import re
import threading
import time
import tkinter as tk
import zipfile
from tkinter import font as tkfont
from tkinter import messagebox, ttk

import card_draw
import gui_art as art
import menu
import motion
from board_view import ASPECT, WIDTHS
from common import (
    DEFAULT_PORT,
    DISCOVERY_PORT,
    PROTOCOL_VERSION,
    ROOT,
    action_data,
    bn_digits,
    load_game_data,
    make_logger,
    setup_console_utf8,
)
from net_client import NetworkClient, discover_servers
from soundtrack import Music
from tabletop import Atlas, Table, token_size

try:                                # Windows only; on other systems the game is simply silent
    import winsound
except ImportError:                 # pragma: no cover - depends on the OS
    winsound = None


# ----------------------------------------------------------------------------- palette (PLAN 5.Y)
def _mix(c1: str, c2: str, t: float) -> str:
    """Blend two #rrggbb colours (t=0 -> c1, t=1 -> c2). Tk has no alpha, so fades use this."""
    a = [int(c1[k:k + 2], 16) for k in (1, 3, 5)]
    b = [int(c2[k:k + 2], 16) for k in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(x + (y - x) * t) for x, y in zip(a, b))


# Every colour comes from the 14 design tokens in gui_art.THEME (plus group/token colours from
# game_data.json). The names below are only readable aliases; the few derived shades are blends
# of two tokens, never new colours.
T = art.THEME
INK, PAPER, PAPER_EDGE = T["ink"], T["paper"], T["paper_edge"]
FELT, FELT_DARK = T["felt"], T["felt_dark"]
BG, PANEL, PANEL2 = T["night"], T["panel"], T["panel_hi"]
TEXT, MUTED = T["text_hi"], T["text_lo"]
GOLD, GOLD_HI = T["gold"], T["gold_hi"]
RED, GREEN = T["danger"], T["gain"]
CREAM = PAPER
FIELD = BG                                   # text boxes: the table colour, sunk into the panel
LINE = _mix(PANEL2, MUTED, 0.28)             # hairlines on dark
DIM = _mix(MUTED, PANEL, 0.45)               # disabled / tertiary text
SLATE = _mix(PANEL2, MUTED, 0.16)            # neutral (secondary) buttons
OFF_BG, OFF_FG = _mix(PANEL, PANEL2, 0.5), DIM
INK_SOFT = _mix(INK, PAPER, 0.38)            # secondary text on paper
GOLD_WASH = _mix(PANEL, GOLD, 0.14)          # background of "your move" cards
RED_WASH = _mix(PANEL, RED, 0.18)

# ----------------------------------------------------------------------------- board geometry
K = 1.0                             # overlay and type scale
CENTER = 396                        # logical origin shared by overview and zoom
PAD = 6

FRAME_MS = 16                       # animation frame (target 60 fps)
MAX_STEP_SQUARES = 12               # longer (or backward) moves jump in one arc
TOAST_MS = 1900
CARD_MS = 3000                      # a drawn card stays on the felt this long
FATAL_CODES = {"BAD_PASSWORD", "GAME_STARTED", "BAD_VERSION", "ROOM_FULL", "SERVER_FULL", "BAD_NAME"}


def set_board_scale(canvas_size: int):
    global K, CENTER
    K = min(1.35, (canvas_size - 16) / 776)
    CENTER = canvas_size / 2


def fs(points: float, minimum: int = 7) -> int:
    """A board font size that follows the board scale."""
    return max(minimum, int(round(points * K)))


def mid() -> float:
    return CENTER


STATE_BN = {"lobby": "অপেক্ষমাণ", "playing": "খেলা চলছে", "over": "খেলা শেষ"}
TOAST_KINDS = {"buy", "auction_start", "auction_won", "auction_none", "trade_offer", "trade_done",
               "trade_rejected", "trade_cancelled", "trade_failed", "jail", "bankrupt", "build",
               "game_over"}
CANCEL_BN = {"cancelled": "প্রস্তাবদাতা বাতিল করেছেন", "turn_end": "চাল শেষ হয়ে গেছে",
             "bankrupt": "একজন দেউলিয়া হয়েছেন", "game_over": "খেলা শেষ"}
FAIL_BN = {"HAS_HOUSES": "রঙের সেটে বাড়ি আছে", "NO_MONEY": "যথেষ্ট টাকা নেই", "NOT_OWNER": "জমির মালিকানা বদলে গেছে"}


# ----------------------------------------------------------------------------- small helpers
_ASCII_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


def parse_amount(text: str):
    """'৳১,২০০' or '1200' -> 1200. Returns None for anything that is not a whole number >= 0."""
    t = (text or "").translate(_ASCII_DIGITS).replace(",", "").replace("৳", "").strip()
    return int(t) if len(t) <= 12 and t.isdecimal() else None


def text_on(bg_hex: str) -> str:
    """Dark or light text, whichever is readable on the given background colour."""
    try:
        r, g, b = (int(bg_hex[k:k + 2], 16) for k in (1, 3, 5))
    except (TypeError, ValueError):
        return TEXT
    return INK if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else TEXT


mix = _mix


def taka(amount) -> str:
    """৳ with Bangla digits and lakh grouping (৳১,৫০,০০০) - the one money helper (gui_art.taka_bn)."""
    return art.taka_bn(int(amount or 0))


def num(n) -> str:
    """A count or amount in Bangla digits with lakh grouping (gui_art.num_bn)."""
    return art.num_bn(int(n or 0))


FONTS = None                                 # gui_art.Fonts, set by setup_theme()


def ui(size, bold=False):
    """Hind Siliguri, loaded privately on Windows."""
    return FONTS.ui(max(6, int(round(size))), bold)


def disp(size):
    return ui(size, True)


def native_display():
    """Opt out of Windows bitmap stretching before Tk creates its first window."""
    try:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


def river(canvas, x, y, side):
    """Choose a pre-rendered texture, then clip its edges to the play area."""
    sizes = (405, 450, 495, 540, 585, 630, 684, 738, 792)
    size = next(n for n in sizes if n >= side)
    scene = tk.PhotoImage(master=canvas, file=str(ROOT / "assets" / f"padma-{size}.png"))
    crop = (size - side) // 2
    texture = tk.PhotoImage(master=canvas, width=side, height=side)
    canvas.tk.call(texture, "copy", scene, "-from", crop, crop, crop + side, crop + side)
    canvas.texture = texture
    canvas.create_image(x, y, image=texture, tags="static")


class Pieces:
    """Keep only one Tk image per sprite/size and reuse it throughout the match."""
    def __init__(self, root):
        self.cache = {}
        self.sprites = {}
        with zipfile.ZipFile(ROOT / "assets/pieces.zip") as pack:
            for path in pack.namelist():
                key, filename = path.split("/")
                self.sprites.setdefault(key, {})[int(filename[:-4])] = pack.read(path)

    def draw(self, cv, key, cx, cy, size, tags):
        sizes = self.sprites[key]
        n = min(sizes, key=lambda k: abs(size-k))
        if (key, n) not in self.cache:
            self.cache[key, n] = tk.PhotoImage(master=cv, data=sizes[n], format="png")
        return cv.create_image(cx, cy, image=self.cache[key, n], tags=tags)


def ornament(canvas, x, y, span):
    for sign in (-1, 1):
        canvas.create_line(x + sign * 15, y, x + sign * span, y, fill=GOLD, tags="static")
    for dx, r in ((-10, 2), (0, 5), (10, 2)):
        u = x + dx
        canvas.create_polygon(u - r, y, u, y - r, u + r, y, u, y + r, fill=GOLD, tags="static")


def fmt_bytes(n) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{bn_digits(n)} B"
    if n < 1024 * 1024:
        return f"{bn_digits(round(n / 1024, 1))} KB"
    return f"{bn_digits(round(n / 1024 / 1024, 2))} MB"


def work_area():
    """(x, y, w, h) of the desktop minus the taskbar, in Tk's (logical) pixels; None if unknown."""
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]
        r = RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):   # SPI_GETWORKAREA
            return r.l, r.t, r.r - r.l, r.b - r.t
    except Exception:                       # not Windows: fall back to the screen size
        pass
    return None


def setup_theme(root):
    """Load the two fonts (gui_art.load_fonts), make Nirmala UI the Tk default, style ttk dark."""
    global FONTS
    # The board geometry already scales in physical pixels. Avoid scaling its type twice.
    root.tk.call("tk", "scaling", 96 / 72)
    if root.tk.call("tk", "windowingsystem") == "win32":
        root.iconbitmap(default=str(ROOT / "assets/game.ico"))
    if FONTS is None:
        FONTS = art.load_fonts(root)
    family = ui(10)[0] if isinstance(ui(10), tuple) else tkfont.Font(font=ui(10)).actual("family")
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont"):
        try:
            tkfont.nametofont(name, root=root).configure(family=family, size=10)
        except tk.TclError:
            pass
    st = ttk.Style(root)
    try:
        st.theme_use("clam")                # the only built-in theme that accepts custom colours
    except tk.TclError:
        pass
    st.configure("TNotebook", background=PANEL, borderwidth=0, tabmargins=(0, 2, 0, 0),
                 bordercolor=PANEL, darkcolor=PANEL, lightcolor=PANEL)
    st.configure("TNotebook.Tab", font=ui(11, True), padding=(12, 5), background=PANEL, foreground=MUTED,
                 bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL, focuscolor=PANEL)
    st.map("TNotebook.Tab", background=[("selected", PANEL2)], foreground=[("selected", GOLD)],
           lightcolor=[("selected", PANEL2)], bordercolor=[("selected", PANEL2)])
    for w in ("TEntry", "TCombobox", "TSpinbox"):
        st.configure(w, fieldbackground=FIELD, foreground=TEXT, insertcolor=TEXT, bordercolor=LINE,
                     lightcolor=LINE, darkcolor=LINE, background=PANEL2, arrowcolor=TEXT, padding=3)
        st.map(w, fieldbackground=[("readonly", FIELD), ("disabled", OFF_BG)],
               foreground=[("disabled", OFF_FG)], bordercolor=[("focus", GOLD)])
    st.configure("Vertical.TScrollbar", background=SLATE, troughcolor=PANEL2, bordercolor=PANEL2,
                 arrowcolor=MUTED, lightcolor=SLATE, darkcolor=SLATE, arrowsize=10, gripcount=0)
    st.map("Vertical.TScrollbar", background=[("active", LINE), ("!disabled", SLATE), ("disabled", PANEL2)])
    root.option_add("*TCombobox*Listbox.background", FIELD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", GOLD)
    root.option_add("*TCombobox*Listbox.selectForeground", INK)
    return family


def tile_chip(board: dict, t: dict) -> str:
    """The colour that identifies a square in lists (group colour, rail grey, utility yellow)."""
    if t["type"] == "property":
        return art.group_color(t["group"], board["groups"])
    return {"rail": MUTED, "utility": PAPER_EDGE}.get(t["type"], DIM)


def flat_button(parent, text, command, accent, fg=None, font=None, **kw):
    """A flat button that is coloured when usable and muted when not (see set_button)."""
    b = tk.Button(parent, text=text, command=command, relief="flat", bd=0, cursor="hand2", font=font,
                  disabledforeground=OFF_FG, highlightthickness=0, **kw)
    b.accent, b.accent_fg = accent, fg or (INK if accent in (GOLD, GOLD_HI) else TEXT)
    set_button(b, False)
    b.bind("<Enter>", lambda _e: b.cget("state") == "normal" and b.config(bg=hover_of(b.accent)))
    b.bind("<Leave>", lambda _e: b.cget("state") == "normal" and b.config(bg=b.accent))
    return b


def hover_of(accent: str) -> str:
    """Hover shade: gold -> gold_hi (the token for it); anything else lifts towards text_hi."""
    return GOLD_HI if accent == GOLD else mix(accent, TEXT, 0.12)


def set_button(b, enabled: bool, accent=None, text=None):
    """Enable/disable a flat button; does nothing when nothing changed (renders call it a lot)."""
    if accent and accent != b.accent:
        b.accent = accent
        b.accent_fg = INK if accent in (GOLD, GOLD_HI) else TEXT
        b.look = None
    if text is not None and b.cget("text") != text:
        b.config(text=text)
    look = (bool(enabled), b.accent)
    if getattr(b, "look", None) == look:
        return
    b.look = look
    if enabled:
        b.config(state="normal", bg=b.accent, fg=b.accent_fg, activebackground=hover_of(b.accent),
                 activeforeground=b.accent_fg)
    else:
        b.config(state="disabled", bg=OFF_BG)


class Sound:
    """Play short, softly decaying notes on a dedicated thread."""
    # Each note is (onset ms, frequency Hz, tail ms, gain). Chime tails overlap.
    TUNES = {
        "dice": [(0, 420, 36, .68), (32, 550, 32, .48), (74, 370, 48, .58), (127, 475, 35, .32)],
        "impact1": [(0, 316, 45, .64), (69, 475, 45, .52)],
        "impact2": [(0, 384, 38, .38), (75, 510, 32, .31)],
        "impact3": [(0, 420, 29, .23), (78, 550, 25, .18)],
        "step": [(0, 337, 48, .32), (8, 614, 31, .11)],
        "land": [(0, 263, 54, .51), (36, 395, 43, .26)],
        "money": [(0, 880, 122, .59), (52, 1319, 138, .43)],
        "buy": [(0, 523, 145, .72), (62, 784, 152, .54)],
        "jail": [(0, 392, 142, .65), (77, 294, 181, .63)],
        "won": [(0, 523, 163, .75), (72, 659, 158, .6), (148, 784, 184, .58)],
        "notify": [(0, 740, 138, .52)],
        "turn": [(0, 587, 147, .72), (69, 880, 142, .46)],
        "gameover": [(0, 392, 218, .7), (102, 523, 225, .67), (205, 784, 268, .55)],
    }

    def __init__(self):
        self.q: queue.Queue = queue.Queue(maxsize=1)
        self.available = winsound is not None
        self.started = False
        self.stopped = threading.Event()
        self.enabled = True
        self.last_cue = None
        self.last_time = 0.0

    def play(self, name: str):
        if not self.enabled or not self.available or self.stopped.is_set() or name not in self.TUNES:
            return
        now = time.monotonic()
        if name == self.last_cue and now - self.last_time < .22:
            return
        self.last_cue, self.last_time = name, now
        if not self.started:
            self.started = True
            threading.Thread(target=self._worker, name="sound", daemon=True).start()
        # Only one pending cue. Drop stale feedback if play moves on quickly.
        self._clear_pending()
        self.q.put_nowait(name)

    def _clear_pending(self):
        try:
            self.q.get_nowait()
        except queue.Empty:
            pass

    def set_enabled(self, enabled):
        self.enabled = enabled
        if not enabled:
            self._clear_pending()
            self.last_cue = None

    def stop(self):
        if not self.stopped.is_set():
            self.stopped.set()
            self._clear_pending()
            self.q.put_nowait(None)

    @staticmethod
    def _clip(notes):
        import io
        import wave
        from array import array
        output = io.BytesIO()
        rate = 22050
        length = max(start + duration for start, _, duration, _ in notes)
        samples = array("h", [0]) * (rate * length // 1000)
        for start, hz, duration, gain in notes:
            offset, count = rate * start // 1000, rate * duration // 1000
            # Fast, woody taps for the dice and rounder attacks for the chimes.
            tap = duration < 60
            attack = int(rate * (.0015 if tap else .006))
            step = math.tau * hz / rate
            for i in range(count):
                t = i / (count - 1)
                fade = min(1., i / attack, (count - 1 - i) / 180)
                env = fade * math.exp(-4.2 * t)
                tone = math.sin(step*i) + (.46 if tap else .15) * math.sin(step*i*2.68) * env
                samples[offset + i] += round(5000 * gain * env * tone)
        with wave.open(output, "wb") as f:
            f.setparams((1, 2, rate, 0, "NONE", ""))
            f.writeframes(samples.tobytes())
        return output.getvalue()

    def _worker(self):
        cache = {}
        while not self.stopped.is_set():
            name = self.q.get()
            if name is None:
                return
            try:
                if name not in cache:
                    cache[name] = self._clip(self.TUNES[name])
                if self.enabled and not self.stopped.is_set():
                    winsound.PlaySound(cache[name], winsound.SND_MEMORY | winsound.SND_NODEFAULT)
            except RuntimeError:
                self.available = False
                return


class ScrollFrame(tk.Frame):
    """A vertically scrollable frame (Tk has none built in): canvas + inner frame + scrollbar."""

    def __init__(self, parent, height: int, bg: str = PANEL):
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, height=height, bg=bg, highlightthickness=0)
        sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        self.canvas.configure(yscrollcommand=sb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.bind("<Enter>", lambda _e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.bind("<Leave>", lambda _e: self.canvas.unbind_all("<MouseWheel>"))

    def _wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")


# ----------------------------------------------------------------------------- deed card
def deed_canvas(parent, board: dict, state: dict | None, tid: int, width: int = 240, bg: str = BG):
    """The দলিল card of square tid, drawn by gui_art.draw_deed_card on its own small canvas.

    Mortgaged squares show the back with the red বন্ধক stamp and the unmortgage cost; owned
    squares name their owner and highlight the rent row that applies now."""
    t = board["tiles"][tid]
    info = ((state or {}).get("tiles") or {}).get(str(tid)) or {}
    owner = next((p for p in (state or {}).get("players", []) if p["id"] == info.get("owner")), None)
    h = round(width * art.DEED_RATIO)
    pad = 6
    cv = tk.Canvas(parent, width=width + 2 * pad + 3, height=h + 2 * pad + 4, bg=bg, highlightthickness=0)
    art.draw_deed_card(cv, t, board["groups"], pad, pad, width, FONTS, mortgaged=bool(info.get("mortgaged")),
                       houses=info.get("houses", 0), owner_name=owner["name"] if owner else None,
                       rules=board.get("rules"), tags=("deed",))
    return cv


# ----------------------------------------------------------------------------- connect window
class ConnectWindow:
    """First screen: name, server IP, port, password and spectator mode, with LAN discovery."""

    def __init__(self, root, defaults: dict, on_connect, error_text: str = "",
                 discovery_port: int = DISCOVERY_PORT, log=None):
        self.log = log
        self.root, self.on_connect, self.discovery_port = root, on_connect, discovery_port
        self.ff = ff = setup_theme(root)
        root.title("ধনী হবার মজার খেলা — সংযোগ")
        root.configure(bg=BG)
        root.geometry("")                                   # natural size (the game window is bigger)
        root.minsize(1, 1)
        f = tk.Frame(root, bg=BG, padx=0, pady=0)
        f.pack(fill="both", expand=True)
        self.frame = f
        root.resizable(False, False)
        hero = tk.Canvas(f, width=465, height=555, bg=FELT, highlightthickness=0)
        hero.pack(side="left", fill="y")
        river(hero, 232, 277, 585)
        ornament(hero, 232, 67, 73)
        hero.create_text(232, 120, text="ধনী হবার", font=disp(39), fill=PAPER)
        hero.create_text(232, 183, text="মজার খেলা", font=disp(39), fill=GOLD)
        hero.create_text(232, 249, text="২–৬ জন  ·  বাংলা বোর্ড গেম", font=ui(14), fill=PAPER)
        f = tk.Frame(f, bg=BG, padx=28, pady=18)
        f.pack(side="right", fill="both", expand=True)
        tk.Label(f, text="খেলায় যোগ দিন", fg=PAPER, bg=BG, font=disp(22)).pack(anchor="w")
        tk.Label(f, text="একই নেটওয়ার্কে রুম খুঁজুন অথবা সার্ভারের ঠিকানা লিখুন।",
                 fg=MUTED, bg=BG, font=ui(11)).pack(anchor="w")
        form = tk.Frame(f, bg=BG, pady=8)
        form.pack(fill="x", pady=(8, 0))
        self.name = tk.StringVar(value=defaults.get("name") or "")
        self.host = tk.StringVar(value=defaults.get("host") or "")
        self.port = tk.StringVar(value=str(defaults.get("port") or DEFAULT_PORT))
        self.password = tk.StringVar(value=defaults.get("password") or "")
        self.spectate = tk.BooleanVar(value=bool(defaults.get("spectate")))
        rows = [("আপনার নাম", self.name, ""), ("সার্ভারের IP", self.host, ""), ("পোর্ট", self.port, ""),
                ("পাসওয়ার্ড (থাকলে)", self.password, "•")]
        self.entries = []
        for r, (label, var, show) in enumerate(rows):
            tk.Label(form, text=label, bg=BG, fg=TEXT, font=ui(11)).grid(row=r, column=0, sticky="w", pady=6)
            e = ttk.Entry(form, textvariable=var, width=30, show=show, font=ui(11))
            e.grid(row=r, column=1, sticky="ew", pady=3, padx=(10, 0))
            self.entries.append(e)
        tk.Checkbutton(form, text="দর্শক হিসেবে যোগ দিন",
                       variable=self.spectate, bg=BG, fg=TEXT, selectcolor=PANEL2, activebackground=BG,
                       activeforeground=TEXT, font=ui(10)).grid(row=4, column=0, columnspan=2, sticky="w", pady=(4, 0))
        form.grid_columnconfigure(1, weight=1)

        btns = tk.Frame(f, bg=BG)
        btns.pack(fill="x", pady=10)
        b = flat_button(btns, "LAN-এ সার্ভার খুঁজুন", self.discover, SLATE, font=ui(10), padx=10, pady=4)
        set_button(b, True)
        b.pack(side="left")
        b = flat_button(btns, "যুক্ত হোন", self.connect, GOLD, font=ui(12, True), padx=26, pady=3)
        set_button(b, True, accent=GOLD)
        b.pack(side="right")

        practice = flat_button(btns, "বটের সাথে খেলুন", self.practice, PANEL2, font=ui(11, True), padx=12, pady=4)
        set_button(practice, True)
        practice.pack(side="left", padx=8)

        tk.Label(f, text="স্থানীয় রুম", bg=BG, fg=MUTED, font=ui(9)).pack(anchor="w")
        self.found = tk.Listbox(f, height=3, width=54, font=ui(11), activestyle="none", bg=FIELD, fg=TEXT,
                                selectbackground=GOLD, selectforeground=INK, highlightthickness=1,
                                highlightbackground=LINE, relief="flat")
        self.found.pack(fill="x")
        self.found.bind("<<ListboxSelect>>", self.pick)
        self.servers: list[dict] = []
        self.status = tk.Label(f, text=error_text, bg=BG, fg=RED if error_text else MUTED, font=ui(10),
                               wraplength=470, justify="left")
        self.status.pack(fill="x", pady=(8, 0))
        root.bind("<Return>", lambda _e: self.connect())
        empty = next((e for e, v in zip(self.entries, (self.name, self.host)) if not v.get()), self.entries[3])
        empty.focus_set()

    def practice(self):
        self.root.unbind("<Return>")
        self.frame.destroy()
        self.on_connect(self.name.get().strip()[:16] or "অতিথি", None, 0, None, False)

    def discover(self):
        self.status.config(text="খোঁজা হচ্ছে (UDP broadcast)...", fg=MUTED)
        result: queue.Queue = queue.Queue()
        port = self.discovery_port

        def work():                         # runs in a thread: discovery waits ~2 s for answers
            try:
                result.put(discover_servers(log=self.log, port=port))
            except Exception as e:          # report it in the window instead of dying silently
                if self.log:
                    self.log.error(f"UDP discovery failed: {e}")
                result.put(e)
        threading.Thread(target=work, daemon=True).start()

        def check():
            if not self.frame.winfo_exists():
                return
            try:
                found = result.get_nowait()
            except queue.Empty:
                self.root.after(100, check)
                return
            if isinstance(found, Exception):
                self.status.config(text=f"খোঁজা যায়নি: {found}", fg=RED)
                return
            self.show_servers(found)
        check()

    def show_servers(self, servers: list[dict]):
        """Fill the list of discovered servers (also used by tools/gui_preview.py)."""
        self.servers = list(servers)
        self.found.delete(0, "end")
        for s in self.servers:
            lock = "  (পাসওয়ার্ড)" if s.get("locked") else ""
            state = STATE_BN.get(s.get("state"), s.get("state", ""))
            self.found.insert("end", f"{s.get('name', '?')}  —  {s.get('ip', '?')}:{s.get('port', '?')}  "
                                     f"({bn_digits(s.get('players', 0))}/{bn_digits(s.get('max', 0))}, {state}){lock}")
        label = f"{num(len(self.servers))}টি রুম পাওয়া গেছে" if self.servers else "কোনো রুম পাওয়া যায়নি। সার্ভারের IP লিখে চেষ্টা করুন।"
        self.status.config(text=label, fg=MUTED)

    def pick(self, _e):
        sel = self.found.curselection()
        if sel:
            s = self.servers[sel[0]]
            self.host.set(s.get("ip", ""))
            self.port.set(str(s.get("port", DEFAULT_PORT)))
            if s.get("locked"):
                self.status.config(text="এই রুমে পাসওয়ার্ড লাগবে — পাসওয়ার্ডের ঘরে লিখুন।", fg=GOLD)
                self.entries[3].focus_set()

    def connect(self):
        name, host = self.name.get().strip(), self.host.get().strip()
        port = parse_amount(self.port.get())
        if not name or not host or not port or port > 65535:
            self.status.config(text="নাম, সার্ভারের IP ও সঠিক পোর্ট দিন", fg=RED)
            return
        if len(name) > 16:
            self.status.config(text="নাম ১৬ অক্ষরের মধ্যে রাখুন", fg=RED)
            return
        self.root.unbind("<Return>")
        self.frame.destroy()
        self.on_connect(name, host, port, self.password.get() or None, bool(self.spectate.get()))


# ----------------------------------------------------------------------------- trade dialog
class TradeDialog:
    """'লেনদেন প্রস্তাব': two columns (you give | you get), group-coloured checkboxes, cash spinboxes."""

    def __init__(self, win: "GameWindow"):
        self.win = win
        ff, s = win.ff, win.state
        top = self.top = tk.Toplevel(win.root, bg=BG)
        top.title("লেনদেন প্রস্তাব")
        top.transient(win.root)
        top.resizable(False, False)
        top.bind("<Escape>", lambda _e: self.close())
        self.others = [p for p in s["players"] if p["id"] != win.my_id and not p["bankrupt"]]
        me = win.me()

        tk.Label(top, text="লেনদেন প্রস্তাব", font=disp(17), bg=BG, fg=GOLD).pack(pady=(12, 0))
        tk.Label(top, text="জমি ও টাকা বিনিময়ের প্রস্তাব দিন। যে রঙে বাড়ি/হোটেল আছে সেই রঙের জমি দেওয়া-নেওয়া যায় না।",
                 font=ui(9), bg=BG, fg=MUTED, wraplength=620).pack(padx=12)
        row = tk.Frame(top, bg=BG)
        row.pack(fill="x", padx=14, pady=8)
        tk.Label(row, text="কার সাথে:", font=ui(11, True), bg=BG, fg=TEXT).pack(side="left")
        self.target = ttk.Combobox(row, state="readonly", width=26, font=ui(10),
                                   values=[f"{p['name']} (#{bn_digits(p['id'])})" for p in self.others])
        self.target.pack(side="left", padx=8)
        self.target.bind("<<ComboboxSelected>>", lambda _e: self.fill_want())

        cols = tk.Frame(top, bg=BG)
        cols.pack(fill="both", padx=14)
        self.give_box = self._column(cols, "আপনি দেবেন", 0)
        self.want_box = self._column(cols, "আপনি পাবেন", 1)
        cols.grid_columnconfigure(0, weight=1, uniform="c", minsize=300)
        cols.grid_columnconfigure(1, weight=1, uniform="c", minsize=300)
        self.give_list = ScrollFrame(self.give_box, height=210, bg=PANEL2)
        self.give_list.pack(fill="both", expand=True)
        self.want_list = ScrollFrame(self.want_box, height=210, bg=PANEL2)
        self.want_list.pack(fill="both", expand=True)
        self.give_cash, self.want_cash = tk.StringVar(value="0"), tk.StringVar(value="0")
        self.give_hint = self._cash_row(self.give_box, self.give_cash, me["cash"], f"আপনার আছে {taka(me['cash'])}")
        self.want_spin, self.want_hint = None, None
        self.want_hint = self._cash_row(self.want_box, self.want_cash, 0, "আগে খেলোয়াড় বেছে নিন")
        self.give_vars: dict[int, tk.IntVar] = {}
        self.want_vars: dict[int, tk.IntVar] = {}
        self._fill(self.give_list.inner, win.my_id, self.give_vars)
        tk.Label(self.want_list.inner, text="উপরে খেলোয়াড় বেছে নিন", bg=PANEL2, fg=MUTED,
                 font=ui(10)).pack(anchor="w", padx=4, pady=4)

        self.msg = tk.Label(top, text="", font=ui(10), bg=BG, fg=RED, wraplength=620)
        self.msg.pack(pady=(6, 0))
        btns = tk.Frame(top, bg=BG)
        btns.pack(fill="x", padx=14, pady=(2, 12))
        b = flat_button(btns, "প্রস্তাব পাঠান", self.send, GOLD, font=ui(11, True), padx=18, pady=3)
        set_button(b, True, accent=GOLD)
        b.pack(side="right")
        b = flat_button(btns, "বাতিল", self.close, SLATE, font=ui(10), padx=14, pady=3)
        set_button(b, True)
        b.pack(side="right", padx=8)
        if len(self.others) == 1:
            self.target.current(0)
            self.fill_want()
        top.update_idletasks()
        x = win.root.winfo_rootx() + max(0, (win.root.winfo_width() - top.winfo_reqwidth()) // 2)
        y = win.root.winfo_rooty() + 30
        top.geometry(f"+{x}+{y}")
        top.focus_set()

    def _column(self, parent, title, col):
        box = tk.Frame(parent, bg=PANEL2, highlightbackground=LINE, highlightthickness=1, padx=8, pady=6)
        box.grid(row=0, column=col, sticky="nsew", padx=(0, 6) if col == 0 else (6, 0))
        box.title = tk.Label(box, text=title, bg=PANEL2, fg=GOLD if col else TEXT, font=ui(11, True))
        box.title.pack(anchor="w")
        return box

    def _cash_row(self, parent, var, maximum, hint):
        row = tk.Frame(parent, bg=PANEL2)
        row.pack(fill="x", pady=(6, 0))
        tk.Label(row, text="নগদ ৳", font=ui(10, True), bg=PANEL2, fg=TEXT).pack(side="left")
        spin = ttk.Spinbox(row, textvariable=var, from_=0, to=max(0, maximum), increment=10, width=8,
                           font=ui(11))
        spin.pack(side="left", padx=6)
        if parent is self.want_box:
            self.want_spin = spin
        lab = tk.Label(row, text=hint, font=ui(9), bg=PANEL2, fg=MUTED)
        lab.pack(side="left")
        return lab

    def target_player(self):
        k = self.target.current()
        return self.others[k] if 0 <= k < len(self.others) else None

    def _fill(self, frame, pid, store: dict):
        """One checkbox per tile owned by pid, coloured by group; mortgaged ones marked."""
        for w in frame.winfo_children():
            w.destroy()
        store.clear()
        win, ff = self.win, self.win.ff
        board, tiles = win.board, win.state.get("tiles", {})
        built = {board["tiles"][int(k)].get("group") for k, v in tiles.items() if v.get("houses")}
        owned = sorted(int(k) for k, v in tiles.items() if v.get("owner") == pid)
        if not owned:
            tk.Label(frame, text="কোনো জমি নেই", bg=PANEL2, fg=MUTED, font=ui(10)).pack(anchor="w", padx=4, pady=4)
        for tid in owned:
            t = board["tiles"][tid]
            info = tiles[str(tid)]
            row = tk.Frame(frame, bg=PANEL2)
            row.pack(fill="x", anchor="w")
            tk.Label(row, bg=tile_chip(board, t), width=2, font=ui(7)).pack(side="left", padx=(2, 4), pady=2)
            var = tk.IntVar(value=0)
            blocked = t["type"] == "property" and t.get("group") in built
            text = f"{t['bn']} — {taka(t.get('price', 0))}"
            if info.get("mortgaged"):
                text += "  (বন্ধক)"
            if blocked:
                text += "  (বাড়ি আছে)"
            tk.Checkbutton(row, text=text, variable=var, bg=PANEL2, fg=TEXT, selectcolor=FIELD,
                           activebackground=PANEL2, activeforeground=GOLD, anchor="w", font=ui(10),
                           disabledforeground=DIM, state="disabled" if blocked else "normal",
                           command=lambda: self.msg.config(text="")).pack(side="left", fill="x")
            if not blocked:
                store[tid] = var

    def fill_want(self):
        p = self.target_player()
        if not p:
            return
        self.want_box.title.config(text=f"আপনি পাবেন ({p['name']}-এর কাছ থেকে)")
        self.want_hint.config(text=f"{p['name']}-এর আছে {taka(p['cash'])}")
        if self.want_spin is not None:
            self.want_spin.config(to=max(0, p["cash"]))
        self._fill(self.want_list.inner, p["id"], self.want_vars)
        self.msg.config(text="")

    def selection(self):
        give = sorted(t for t, v in self.give_vars.items() if v.get())
        want = sorted(t for t, v in self.want_vars.items() if v.get())
        return give, want

    def send(self):
        win = self.win
        p = self.target_player()
        give, want = self.selection()
        gcash, wcash = parse_amount(self.give_cash.get()), parse_amount(self.want_cash.get())
        me = win.me()
        target_now = win.player(p["id"]) if p else None       # cash may have changed since the dialog opened
        if not win.can_propose_trade():
            err = "এখন প্রস্তাব পাঠানো যাবে না (আপনার চাল নয়, বা আরেকটি লেনদেন খোলা আছে)।"
        elif not p or not target_now:
            err = "কার সাথে লেনদেন করবেন তা বেছে নিন।"
        elif gcash is None or wcash is None:
            err = "টাকার ঘরে শুধু সংখ্যা লিখুন (০ বা তার বেশি)।"
        elif not (give or want or gcash or wcash):
            err = "কিছু একটা দিন বা চান — খালি প্রস্তাব পাঠানো যায় না।"
        elif me and gcash > me["cash"]:
            err = f"আপনার আছে মাত্র {taka(me['cash'])}।"
        elif wcash > target_now["cash"]:
            err = f"{target_now['name']}-এর আছে মাত্র {taka(target_now['cash'])}।"
        else:
            err = ""
        if err:
            self.msg.config(text=err)
            return
        win.send_cmd("TRADE_OFFER", {"to": p["id"], "give_tiles": give, "give_cash": gcash,
                                     "want_tiles": want, "want_cash": wcash})
        self.close()

    def close(self):
        if self.top.winfo_exists():
            self.top.destroy()


# ----------------------------------------------------------------------------- stats table (tab + window)
STAT_COLS = [("rent_paid", "ভাড়া দিয়েছেন", True), ("rent_received", "ভাড়া পেয়েছেন", True),
             ("properties_bought", "কেনা জমি", False), ("auctions_won", "নিলামে জয়", False),
             ("trades_done", "লেনদেন", False), ("jail_visits", "জেলে", False),
             ("passed_go", "যাত্রা শুরু পার", False)]


def stats_rows(state: dict):
    """[(rank_text, player, [cells...])] sorted winner first, then by net worth."""
    pstats = (state.get("stats") or {}).get("players") or {}
    players = sorted(state.get("players", []),
                     key=lambda p: (p["id"] != state.get("winner"), p["bankrupt"], -p.get("net_worth", 0)))
    out = []
    for r, p in enumerate(players, start=1):
        st = pstats.get(str(p["id"]), {})
        cells = [taka(int(st.get(k, 0) or 0)) if money else num(int(st.get(k, 0) or 0))
                 for k, _label, money in STAT_COLS]
        out.append((bn_digits(r), p, cells))
    return out


def top_landings(state: dict, n=3):
    land = (state.get("stats") or {}).get("landings") or []
    return sorted((i for i in range(min(40, len(land))) if land[i]), key=lambda i: -land[i])[:n], land


def build_stats_table(parent, board, state, ff=None, bg=PANEL2, pieces=None):
    """Standings + counters. Names carry the player's coin; money in text colour (green is only
    for money received, red only for debt)."""
    table = tk.Frame(parent, bg=bg)
    table.pieces = pieces or Pieces(parent)
    heads = ["#", "খেলোয়াড়"] + [c[1] for c in STAT_COLS] + ["মোট সম্পদ"]
    for c, h in enumerate(heads):
        tk.Label(table, text=h, font=ui(9, True), bg=PANEL, fg=GOLD, padx=8, pady=4,
                 anchor="w" if c == 1 else "e" if c > 1 else "center").grid(row=0, column=c, sticky="nsew")
    for r, (rank, p, cells) in enumerate(stats_rows(state), start=1):
        won = p["id"] == state.get("winner")
        rbg = GOLD_WASH if won else (bg if r % 2 else mix(bg, PANEL, 0.5))
        tk.Label(table, text=rank, font=ui(10, True), bg=rbg, fg=GOLD if won else TEXT, padx=6).grid(
            row=r, column=0, sticky="nsew")
        who = tk.Frame(table, bg=rbg)
        who.grid(row=r, column=1, sticky="nsew")
        coin = tk.Canvas(who, width=28, height=28, bg=rbg, highlightthickness=0)
        coin.pack(side="left", padx=(6, 4), pady=2)
        key = "dim" if p["bankrupt"] else "coin"
        table.pieces.draw(coin, f"{key}{p['token']}", 14, 13, 24, ())
        tk.Label(who, text=p["name"] + ("  (দেউলিয়া)" if p["bankrupt"] else ""), font=ui(10, True), bg=rbg,
                 fg=DIM if p["bankrupt"] else TEXT, anchor="w").pack(side="left", padx=(0, 8))
        nw = p.get("net_worth", 0)
        for c, text in enumerate(cells + [taka(nw)], start=2):
            last = c == len(cells) + 2
            tk.Label(table, text=text, font=ui(10, last), bg=rbg, fg=RED if last and nw < 0 else TEXT,
                     anchor="e", padx=8, pady=2).grid(row=r, column=c, sticky="nsew")
    return table


class GameOverWindow:
    """The full statistics table after the game (the board also shows a winner overlay)."""

    def __init__(self, win: "GameWindow"):
        s, board = win.state, win.board
        top = self.top = tk.Toplevel(win.root, bg=BG)
        top.title("খেলা শেষ — পরিসংখ্যান")
        top.transient(win.root)
        top.resizable(False, False)
        winner = win.player(s.get("winner"))
        table = build_stats_table(top, board, s, pieces=win.pieces)
        table.update_idletasks()
        bw = max(560, table.winfo_reqwidth())
        banner = tk.Canvas(top, height=100, bg=BG, highlightthickness=0, width=bw + 6)
        banner.pack(padx=16, pady=(16, 0))
        table.pack(padx=16, pady=12)
        cx = bw / 2
        art.rounded_rect(banner, 6, 6, bw + 6, 96, 10, fill=FELT_DARK, outline="")
        art.rounded_rect(banner, 2, 2, bw + 2, 92, 10, fill=FELT, outline=GOLD, width=2)
        ornament(banner, 52, 46, 30)
        banner.create_text(cx, 30, text="খেলা শেষ", font=disp(20), fill=PAPER)
        banner.create_line(cx - 130, 52, cx + 130, 52, fill=GOLD, width=2)
        banner.create_text(cx, 72, text=f"বিজয়ী: {winner['name'] if winner else '—'}", font=ui(14, True),
                           fill=GOLD_HI)
        if winner:
            win._coin(banner, winner, bw-46, 46, 22, ())
        if s.get("round"):
            banner.create_text(cx + 150, 72, anchor="w", text=f"মোট রাউন্ড: {num(s['round'])}",
                               font=ui(9), fill=MUTED)
        top3, land = top_landings(s)
        box = tk.Frame(top, bg=PANEL2, padx=12, pady=8, highlightbackground=LINE, highlightthickness=1)
        box.pack(fill="x", padx=16)
        tk.Label(box, text="সবচেয়ে বেশি থামা ঘর", font=ui(10, True), bg=PANEL2, fg=GOLD).pack(anchor="w")
        for n, i in enumerate(top3, start=1):
            t = board["tiles"][i]
            row = tk.Frame(box, bg=PANEL2)
            row.pack(fill="x", pady=1)
            tk.Label(row, text=f"{bn_digits(n)}.", bg=PANEL2, fg=TEXT, font=ui(10, True), width=3).pack(side="left")
            tk.Frame(row, bg=tile_chip(board, t), width=12, height=18).pack(side="left", padx=(0, 8))
            tk.Label(row, text=t["bn"], bg=PANEL2, fg=TEXT, font=disp(11)).pack(side="left")
            tk.Label(row, text=f"— {num(land[i])} বার", bg=PANEL2, fg=MUTED, font=ui(10)).pack(side="left", padx=8)
        if win.app:
            home = flat_button(top, "মূল মেনু", win.app.home, GOLD, font=ui(11,True), padx=18,pady=4)
            set_button(home,True)
            home.pack(pady=(10,0))
        b = flat_button(top, "বন্ধ করুন", top.destroy, SLATE, font=ui(10), padx=16, pady=4)
        set_button(b, True)
        b.pack(pady=12)
        top.update_idletasks()
        x = win.root.winfo_rootx() + max(0, win.root.winfo_width() - top.winfo_reqwidth() - 20)
        y = win.root.winfo_rooty() + max(0, (win.root.winfo_height() - top.winfo_reqheight()) // 2)
        top.geometry(f"+{x}+{y}")


def guide_pages(rules, limit):
    objective = (f"{num(limit)} রাউন্ড শেষে জমি, বাড়ি আর নগদ মিলিয়ে যাঁর মোট সম্পদ সবচেয়ে বেশি, তিনিই জিতবেন।"
                 if limit else "অন্য সবাই দেউলিয়া হলে আপনিই জিতবেন। ভাড়ার জন্য কিছু নগদ টাকা হাতে রাখুন।")
    auction = ("না কিনলে নিলাম শুরু হবে। সবাই ডাক দিতে পারেন। পাস করলে সেই নিলামে আর ডাক দিতে পারবেন না।"
               if rules.get("auction_enabled", True) else "কিনতে না চাইলে জমি ব্যাংকের কাছেই থাকবে।")
    trade = " ‘লেনদেন’ থেকে জমি বা টাকা বিনিময় করুন।" if rules.get("trade_enabled", True) else ""
    return [
        ("প্রথম চাল", [
            ("লক্ষ্য", objective),
            ("পাশা ফেলুন", "আপনার পালায় সোনালি বোতাম চাপুন। দুই পাশায় ৩ আর ৪ উঠলে গুটি নিজে থেকেই ৭ ঘর এগোবে।"),
            ("চাল শেষ করুন", "ঘরের কাজ সেরে ‘চাল শেষ করুন’ চাপুন। দুই পাশায় একই সংখ্যা উঠলে আবার চাল পাবেন। পরপর তিনবার এমন হলে জেল।")]),
        ("জমি ও ভাড়া", [
            ("জমি কিনুন", "খালি জমিতে থামলে দাম দেখে ‘কিনুন’ চাপুন। যে কোনো জমির ওপর ক্লিক করে দলিল আর ভাড়া দেখুন।"),
            ("নিলাম", auction),
            ("আয় বাড়ান", "অন্যের জমিতে থামলে ভাড়া দিতে হয়। এক রঙের সব জমি কিনে ‘সম্পদ’ থেকে সমানভাবে বাড়ি বানান।")]),
        ("টাকা ও জেল", [
            ("নগদ টাকা", f"শুরুতে {taka(rules.get('starting_cash', 1500))}। ‘যাত্রা শুরু’ ঘরে থামলে বা পেরোলে পাবেন {taka(rules.get('go_salary', 200))}।" + trade),
            ("টান পড়লে", "‘সম্পদ’ থেকে বাড়ি বিক্রি করুন বা জমি বন্ধক দিন। বন্ধক রাখা জমিতে ভাড়া পাবেন না।"),
            ("জেল থেকে মুক্তি", f"মুক্তি কার্ড দিন, জোড়া ফেলুন অথবা {taka(rules.get('jail_bail', 50))} জামিন দিন। তৃতীয়বার জোড়া না উঠলে জামিনের টাকা কাটা হবে।")])
    ]


class RulesGuide(tk.Frame):
    """An in-game tutorial. The network event loop stays active on every page."""
    def __init__(self, game):
        super().__init__(game.root, bg=BG, highlightbackground=GOLD, highlightcolor=GOLD, highlightthickness=2)
        self.game = game
        self.opened_in = game.state["state"]
        self.pages = guide_pages(game.board["rules"], game.state.get("max_rounds"))
        self.index = 0
        self.header = tk.Canvas(self, width=570, height=98, bg=FELT_DARK, highlightthickness=0)
        self.header.pack(fill="x")
        self.rows = []
        for i in range(3):
            row = tk.Frame(self, bg=BG)
            row.pack(fill="x", padx=22, pady=(15, 0))
            title = tk.Label(row, font=disp(12), fg=GOLD, bg=BG, width=13, anchor="nw")
            title.pack(side="left", anchor="n")
            body = tk.Label(row, font=ui(12), fg=TEXT, bg=BG, justify="left", wraplength=392, anchor="w")
            body.pack(side="left", fill="x", expand=True)
            self.rows.append((title, body))
        foot = tk.Frame(self, bg=PANEL, padx=18, pady=12)
        foot.pack(fill="x", pady=(18, 0))
        self.skip = flat_button(foot, "এড়িয়ে যান" if self.opened_in=="lobby" else "বন্ধ করুন",
                                self.close, PANEL, fg=MUTED, font=disp(11), padx=8, pady=4)
        self.next = flat_button(foot, "পরবর্তী", self.advance, GOLD, font=disp(12), padx=18, pady=5)
        self.back = flat_button(foot, "আগের ধাপ", lambda: self.show(self.index-1), SLATE,
                                font=disp(11), padx=13, pady=5)
        self.skip.pack(side="left")
        self.next.pack(side="right")
        self.back.pack(side="right", padx=10)
        set_button(self.skip, True)
        self.bind("<Escape>", lambda _: self.close())
        self.bind("<Return>", lambda _: self.advance())
        self.bind("<Right>", lambda _: self.advance())
        self.bind("<Left>", lambda _: self.show(self.index-1))
        self.show(0)
        self.place(relx=.5, rely=.5, anchor="center")

    def show(self, index):
        if not 0 <= index < len(self.pages):
            return
        self.index = index
        heading, content = self.pages[index]
        cv = self.header
        cv.delete("all")
        live = "   ·   খেলা চলছে" if self.opened_in == "playing" else ""
        cv.create_text(24, 23, anchor="w", text=f"খেলার নিয়ম   ·   {num(index+1)} / {num(len(self.pages))}{live}",
                       fill=GOLD, font=disp(11))
        cv.create_text(24, 60, anchor="w", text=heading, fill=TEXT, font=disp(22))
        for i in range(len(self.pages)):
            cv.create_rectangle(190*i,94,190*(i+1)-2,98, fill=GOLD if i <= index else LINE, outline="")
        pieces = self.game.pieces
        if index == 0:
            pieces.draw(cv, "die3", 444, 42, 44, ())
            pieces.draw(cv, "die4", 497, 52, 44, ())
        elif index == 1:
            for i, key in enumerate(("shop","towers","flower")):
                x = 408 + i*49
                cv.create_rectangle(x,19,x+42,75,fill=PAPER,outline="")
                cv.create_rectangle(x,19,x+42,30,fill=GREEN,outline="")
                pieces.draw(cv,key,x+21,52,26,())
        else:
            for i, key in enumerate(("bars","chest")):
                x = 410 + i*68
                cv.create_oval(x,18,x+56,74,fill=PAPER,outline="")
                pieces.draw(cv,key,x+28,46,32,())
        for (title, body), (label, text) in zip(self.rows, content):
            title.config(text=label)
            body.config(text=text)
        set_button(self.back, index > 0)
        set_button(self.next, True, text="বুঝেছি" if index == len(self.pages)-1 else "পরবর্তী")

    def advance(self):
        if self.index == len(self.pages)-1:
            self.close()
        else:
            self.show(self.index+1)

    def close(self):
        self.destroy()
        self.game.root.focus_set()
        self.game.guide_closed()


# ----------------------------------------------------------------------------- the game window
class GameWindow:
    def __init__(self, root, name, host, port, verbose=False, password=None, spectate=False, mute=False,
                 net=None, log=None, screen=None, on_back=None, practice_room=None, camera=True, app=None, atlas=None):
        """net:    inject a ready network object instead of opening a socket (tools/gui_preview.py
                   passes a stub that only records what would be sent).
        screen: (width, height) to lay the window out for, e.g. (1366, 768) in the preview tool.
        on_back(error_text): called when the server refuses us before WELCOME (wrong password...)."""
        self.root, self.name, self.host, self.port = root, name, host, port
        self.on_back = on_back
        self.log = log or make_logger("CLIENT", verbose=verbose, logfile_tag=name)
        self.inbox: queue.Queue = queue.Queue()
        self.alive = True
        self.board = None
        self.state = None
        self.my_id = None
        self.spectator = bool(spectate)
        self.welcomed = False
        self.guide = None
        self.practice_room = practice_room
        self.camera, self.app = camera, app
        self.atlas = atlas or Atlas(root)
        self.waiting_for_bots = False
        self.new_arrival = False
        self.server_name = ""
        self.deadline = None               # turn timer end (time.monotonic)
        self.auction_deadline = None       # auction timer end; ticks locally between STATEs
        self.auction_total = 15.0          # length of the countdown ring
        self._auction_tile = None
        self.conn_text, self.conn_level = "সংযোগ হচ্ছে...", "warning"
        self.ever_connected = False
        self.gameover_shown = False
        self.game_over_window = None
        self.trade_dialog = None
        self.deed_popup = None
        self.tooltip = None
        self._hover_tile, self._hover_job = None, None
        self.unread = 0
        self.last_render_ms = 0.0
        self.render_count = 0
        self._asset_rows: dict[int, dict] = {}
        self._card_keys: dict[int, tuple] = {}
        self._fly_n = 0
        self.card_boxes: dict[int, tuple] = {}
        self._assets_empty = None
        self._render_job = None
        self._jobs = {}
        self._ticks = 0
        self._keys: dict[str, object] = {}       # "what was drawn last" per panel, to skip no-op redraws
        self.table = None
        self.tok_xy: dict[int, tuple] = {}
        self.token_styles = {}
        # animation state (all driven by after(), never by sleep)
        self.anim_pos: dict[int, int] = {}       # pid -> square shown while its token walks
        self.anim_queue: list = []               # (pid, path) or (None, card event)
        self._anim_job = None
        self._expect_companion = False           # True until the STATE that follows an animated EVENT
        self._tumble_job, self._tumble_faces = None, None
        self._held_balances: dict[int, int] = {}
        self._turning = False
        self._fair_badge = None                  # True/False/None for the dice just rolled
        self._toast_q: list = []
        self._toast_job = None

        self.ff = setup_theme(root)
        self.pieces = app.pieces if app else Pieces(root)
        self.sound = Sound()
        self.sound_on = tk.BooleanVar(master=root, value=not mute)
        self.sound.set_enabled(not mute)
        self.net = net
        self.outgoing = None if net is not None else queue.Queue(maxsize=24)
        root.resizable(False, False)
        self._fit_to_screen(screen)
        self._build_ui()
        self._set_title()
        root.protocol("WM_DELETE_WINDOW", self.quit)
        if net is None:
            self.net = NetworkClient(host, port, name, self.log,
                                     on_message=lambda m: self.inbox.put(("msg", m)),
                                     on_status=lambda t, lvl="info": self.inbox.put(("status", (t, lvl))),
                                     password=password or None, spectate=bool(spectate))
            threading.Thread(target=self._sender, name="gui-send", daemon=True).start()
            threading.Thread(target=self._connect, name="connect", daemon=True).start()
        self._jobs["poll"] = self.root.after(16, self.poll)
        self._jobs["tick"] = self.root.after(100, self.tick)

    def _connect(self):                          # runs in a thread: connect() may wait for a timeout
        if not self.net.connect():
            self.inbox.put(("fatal", "সার্ভারে যুক্ত হওয়া যায়নি — IP, পোর্ট ও ফায়ারওয়াল দেখুন।"))

    def shutdown(self):
        """Stop every timer of this window (used before destroying it)."""
        self.alive = False
        if self.outgoing is not None and not self.outgoing.full():
            self.outgoing.put_nowait(None)
        for job in list(self._jobs.values()) + [self._anim_job, self._tumble_job, self._toast_job,
                                                self._render_job, self._hover_job]:
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        self._jobs.clear()
        self.sound.stop()
        self.root.unbind_all("<MouseWheel>")
        self.root.unbind("<Escape>")

    # ---------------------------------------------------------------- layout
    def _fit_to_screen(self, screen):
        """Size the board from the usable screen height so everything fits (1366x768 and up)."""
        if screen:
            wx, wy, ww, wh = 0, 0, screen[0], screen[1] - 48  # assume a 48 px taskbar
        else:
            wa = work_area()
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            wx, wy, ww, wh = wa if wa else (0, 0, sw, sh - 48)
        edge = min(1140, ww - 16, wh - 44)
        self.table_width = edge
        self.strip_height = round(edge * 0.088)
        self.footer_height = max(34, round(edge * 0.054))
        self.canvas_size = edge - self.strip_height - self.footer_height
        self.board_width = max((w for w in WIDTHS if w * 1.04 <= edge), default=WIDTHS[0])
        self.panel_width = min(edge - 28, 810)
        set_board_scale(self.canvas_size)
        x = wx + max(0, (ww - edge - 16) // 2)
        y = wy + max(0, (wh - edge - 44) // 2)
        self.root.minsize(1, 1)
        self.root.geometry(f"{edge}x{edge}+{x}+{y}")

    def _build_ui(self):
        r = self.root
        r.configure(bg=BG)
        self.cards = tk.Canvas(
            r, bg=BG, width=self.table_width, height=self.strip_height, highlightthickness=0, cursor="hand2"
        )
        self.cards.grid(row=0, column=0)
        self.cards.bind("<Button-1>", lambda _: self.select_tab("players"))
        left = round(mid() - self.table_width / 2)
        self.canvas = tk.Canvas(
            r,
            width=self.table_width,
            height=self.canvas_size,
            bg=BG,
            highlightthickness=0,
            scrollregion=(left, 0, left + self.table_width, self.canvas_size),
        )
        self.canvas.xview_moveto(0)
        self.canvas.grid(row=1, column=0)
        self.canvas.bind("<Button-1>", self.on_click)
        self.canvas.bind("<Motion>", self.on_motion)
        self.canvas.bind("<Leave>", self.leave_board)
        self.root.bind("<Escape>", self.escape)
        self._draw_table()
        self.table = Table(self.canvas, self.board_width, mid(), self.atlas, ui)

        self._build_action_bar()
        self._build_footer()
        self._build_details()
        self.refresh_panels()

    def _build_footer(self):
        footer = tk.Frame(self.root, bg=BG, height=self.footer_height, width=self.table_width)
        footer.grid(row=2, column=0)
        footer.grid_propagate(False)
        footer.grid_rowconfigure(0, weight=1)
        self.shortcuts = {}
        for col, (key, label, command) in enumerate(
            (
                ("menu", "মেনু", self.options),
                ("rules", "নিয়ম", self.show_rules),
                ("events", "ঘটনা", lambda: self.select_tab("events")),
                ("chat", "চ্যাট", lambda: self.select_tab("chat")),
                ("stats", "পরিসংখ্যান", lambda: self.select_tab("stats")),
                ("net", "● সংযোগ", lambda: self.select_tab("net")),
            )
        ):
            footer.grid_columnconfigure(col, weight=1, uniform="links")
            btn = flat_button(footer, label, command, PANEL, font=ui(fs(12), True), padx=1, pady=0)
            btn.grid(row=0, column=col, padx=2, pady=(3, 4), sticky="nsew")
            set_button(btn, True)
            self.shortcuts[key] = btn

    def _build_details(self):
        # The notebook floats over the board so its contents cannot resize the window.
        panel = self.details = tk.Frame(
            self.root, bg=PANEL, highlightbackground=GOLD, highlightthickness=1, padx=8, pady=6
        )
        panel.grid_columnconfigure(0, weight=1)
        panel.grid_rowconfigure(5, weight=1)
        top = tk.Frame(panel, bg=PANEL)
        top.grid(row=0, column=0, sticky="ew")
        self.status = tk.Label(top, text="", bg=PANEL, fg=MUTED, font=ui(10), width=1, anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        close = flat_button(top, "বোর্ডে ফিরুন  ×", self.hide_details, GOLD, font=ui(10, True), padx=10)
        set_button(close, True)
        close.pack(side="right")
        self._update_status_label()
        self.spect_banner = tk.Label(
            panel,
            text="দর্শক মোড — আপনি খেলা দেখছেন; চ্যাট করা যাবে",
            bg=PANEL2,
            fg=GOLD,
            font=ui(11, True),
            pady=4,
        )
        self._build_trade_card(panel)
        self.nb = ttk.Notebook(panel)
        self.nb.grid(row=5, column=0, sticky="nsew", pady=(6, 0))
        self.tabs = {}
        for key, title in (
            ("events", "ঘটনা"),
            ("players", "খেলোয়াড়"),
            ("chat", "চ্যাট"),
            ("assets", "সম্পদ"),
            ("stats", "পরিসংখ্যান"),
            ("net", "নেটওয়ার্ক"),
        ):
            f = tk.Frame(self.nb, bg=PANEL2, padx=6, pady=6)
            self.nb.add(f, text=title)
            self.tabs[key] = f
        self.nb.bind("<<NotebookTabChanged>>", self.on_tab_changed)
        self.player_list = ScrollFrame(self.tabs["players"], height=80, bg=PANEL2)
        self.player_list.pack(fill="both", expand=True)
        self.player_details = tk.Canvas(self.player_list.inner, bg=PANEL2, highlightthickness=0, width=1)
        self.player_details.pack(fill="x")
        self._build_events_tab()
        self._build_chat_tab()
        self._build_assets_tab()
        self._build_stats_tab()
        self._build_net_tab()

    def _build_action_bar(self):
        frame = tk.Frame(self.canvas, bg=GOLD, padx=1, pady=1)
        self.turn_window = self.canvas.create_window(mid(), mid(), window=frame, state="hidden")
        bar = self.action_bar = tk.Frame(frame, bg=PANEL, padx=6, pady=6)
        bar.grid()
        bar.grid_columnconfigure(0, weight=1, minsize=round(268*K))
        self.primary = flat_button(bar, "", self.on_primary, GOLD, font=ui(fs(16), True),
                                   pady=4, padx=20, wraplength=340*K)
        self.primary.grid(row=0, column=0, sticky="ew")
        self.primary_cmd = None
        sec = self.secondary = tk.Frame(bar, bg=PANEL)
        sec.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        self.buttons: dict[str, tk.Button] = {}
        spec = [("deed", "দলিল দেখুন", self._current_deed, SLATE),
                ("assets", "সম্পদ পরিচালনা", lambda: self.select_tab("assets"), SLATE),
                ("decline", "কিনব না (নিলাম)", lambda: self.send_cmd("DECLINE"), SLATE),
                ("bail", "জামিন", lambda: self.send_cmd("PAY_BAIL"), SLATE),
                ("card", "জেলমুক্তি কার্ড", lambda: self.send_cmd("USE_CARD"), SLATE),
                ("trade", "লেনদেন", self.open_trade_dialog, SLATE),
                ("bankrupt", "দেউলিয়া", lambda: self.send_cmd("BANKRUPT"), RED_WASH)]
        for key, text, cmd, accent in spec:
            b = flat_button(sec, text, cmd, accent, font=ui(fs(11), True), padx=round(11*K), pady=2)
            self.buttons[key] = b

    def _build_trade_card(self, parent):
        ff = self.ff
        bg = GOLD_WASH
        box = self.trade_box = tk.Frame(parent, bg=bg, highlightbackground=GOLD, highlightthickness=2, padx=8, pady=4)
        box.grid(row=4, column=0, sticky="ew", pady=(6, 0))
        box.grid_columnconfigure(0, weight=1)
        self.tr_title = tk.Label(box, text="", bg=bg, fg=GOLD, font=ui(11, True), anchor="w")
        self.tr_title.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.tr_get = tk.Label(box, text="", bg=bg, fg=TEXT, font=ui(10), anchor="w", justify="left",
                               wraplength=self.panel_width - 190)
        self.tr_get.grid(row=1, column=0, sticky="ew")
        self.tr_give = tk.Label(box, text="", bg=bg, fg=TEXT, font=ui(10), anchor="w", justify="left",
                                wraplength=self.panel_width - 190)
        self.tr_give.grid(row=2, column=0, sticky="ew")
        btns = tk.Frame(box, bg=bg)
        btns.grid(row=0, column=1, rowspan=3, sticky="e", padx=(6, 0))
        self.tr_accept = flat_button(btns, "গ্রহণ", lambda: self.send_cmd("TRADE_ACCEPT"), GOLD,
                                     font=ui(11, True), width=10)
        self.tr_reject = flat_button(btns, "প্রত্যাখ্যান", lambda: self.send_cmd("TRADE_REJECT"), SLATE,
                                     font=ui(10), width=11)
        self.tr_cancel = flat_button(btns, "বাতিল", lambda: self.send_cmd("TRADE_CANCEL"), SLATE,
                                     font=ui(10), width=11)
        box.grid_remove()

    def _text_box(self, parent, height):
        size = 13 if self.canvas_size >= 840 else 11
        t = tk.Text(parent, height=height, wrap="word", width=1, spacing1=4, spacing3=4, font=ui(size), state="disabled", relief="flat",
                    bg=PANEL2, fg=TEXT, insertbackground=TEXT, highlightthickness=0, padx=10, pady=6,
                    selectbackground=GOLD, selectforeground=INK)
        sb = ttk.Scrollbar(parent, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        parent.grid_rowconfigure(0, weight=1)
        parent.grid_columnconfigure(0, weight=1)
        for tag, color in {"chat": TEXT, "error": "#ff9891", "me": GOLD_HI, "money": GREEN,
                           "fair_ok": GREEN, "fair_bad": "#ff9891", "auction": GOLD_HI,
                           "trade": "#9ddcff", "sys": MUTED, "turn": PAPER}.items():
            t.tag_config(tag, foreground=color, font=ui(size, tag in ("turn", "me", "error", "fair_bad")))
        t.tag_config("time", foreground=MUTED, font=ui(size-2))
        t.tag_config("divider", background=FELT_DARK, spacing1=8, spacing3=8)
        return t

    def _build_events_tab(self):
        self.events = self._text_box(self.tabs["events"], 4)

    def _build_chat_tab(self):
        t = self.tabs["chat"]
        self.chat_log = self._text_box(t, 4)
        row = tk.Frame(t, bg=PANEL2)
        row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.chat_var = tk.StringVar(master=self.root)
        self.chat_entry = ttk.Entry(row, textvariable=self.chat_var, font=ui(11))
        self.chat_entry.pack(side="left", fill="x", expand=True)
        self.chat_entry.bind("<Return>", lambda _e: self.send_chat())
        b = flat_button(row, "পাঠান", self.send_chat, GOLD, font=ui(10, True), padx=14)
        set_button(b, True, accent=GOLD)
        b.pack(side="left", padx=(6, 0))

    def _build_assets_tab(self):
        t = self.tabs["assets"]
        self.assets_head = tk.Label(t, text="", bg=PANEL2, fg=TEXT, font=ui(10), anchor="w", justify="left")
        self.assets_head.pack(fill="x")
        self.assets_list = ScrollFrame(t, height=80, bg=PANEL2)
        self.assets_list.pack(fill="both", expand=True, pady=(4, 0))

    def _build_stats_tab(self):
        self.stats_holder = ScrollFrame(self.tabs["stats"], height=80, bg=PANEL2)
        self.stats_holder.pack(fill="both", expand=True)

    def _build_net_tab(self):
        self.net_scroll = ScrollFrame(self.tabs["net"], height=80, bg=PANEL2)
        self.net_scroll.pack(fill="both", expand=True)
        t = self.net_scroll.inner
        t.grid_columnconfigure(0, weight=1, uniform="n")
        t.grid_columnconfigure(1, weight=1, uniform="n")
        self.net_vals: dict[str, tk.Label] = {}

        def group(col, title, keys):
            box = tk.Frame(t, bg=PANEL2)
            box.grid(row=0, column=col, sticky="nsew", padx=(0, 8) if col == 0 else (8, 0))
            box.grid_columnconfigure(1, weight=1)
            tk.Label(box, text=title, bg=PANEL2, fg=GOLD, font=ui(10, True)).grid(row=0, column=0, sticky="w")
            for r, (key, label) in enumerate(keys, start=1):
                tk.Label(box, text=label, bg=PANEL2, fg=MUTED, font=ui(9), anchor="w").grid(row=r, column=0, sticky="w")
                v = tk.Label(box, text="—", bg=PANEL2, fg=TEXT, font=ui(10, True), anchor="e")
                v.grid(row=r, column=1, sticky="e", padx=(6, 0))
                self.net_vals[key] = v
            return box
        group(0, "সংযোগ", [("server", "সার্ভার"), ("conn", "অবস্থা"), ("role", "আপনার ভূমিকা"),
                          ("room", "রুম"), ("proto", "প্রোটোকল / STATE নং"), ("rtt", "সাড়া সময় (RTT)"),
                          ("reconn", "পুনঃসংযোগ"), ("late", "দেরিতে ACK")])
        fair = group(1, "ট্রাফিক ও ন্যায্য ছক্কা", [
            ("msgs", "বার্তা পাঠানো / প্রাপ্ত"), ("bytes", "বাইট পাঠানো / প্রাপ্ত"),
            ("fair_ok", "ছক্কা যাচাই সফল"), ("fair_bad", "ছক্কা যাচাই ব্যর্থ"),
            ("fair_last", "শেষ যাচাই"), ("commit", "পরের ছক্কার কমিট"), ("render", "শেষ রেন্ডার সময়")])
        tk.Label(fair, text="কমিট–রিভিল: সার্ভার আগেই বীজের SHA-256 হ্যাশ (কমিট) জানায়, আপনার ক্লায়েন্ট একটি "
                            "nonce পাঠায়; চালের পর সার্ভার বীজ প্রকাশ করে আর ক্লায়েন্ট নিজেই মিলিয়ে দেখে।",
                 bg=PANEL2, fg=MUTED, font=ui(9), wraplength=self.panel_width // 2 - 48, justify="left").grid(
            row=20, column=0, columnspan=2, sticky="w", pady=(3, 0))

    def _set_title(self):
        who = " (দর্শক)" if self.spectator else (f" — খেলোয়াড় #{bn_digits(self.my_id)}" if self.my_id else "")
        self.root.title(f"ধনী হবার মজার খেলা — {self.name}{who}")

    # ---------------------------------------------------------------- the static table (drawn once)
    def _draw_table(self):
        cv = self.canvas
        m, w, h = mid(), self.table_width, self.canvas_size
        for j in range(80):
            cv.create_rectangle(m-w/2, h*j/80, m+w/2, h*(j+1)/80+1,
                                fill=mix("#163942", "#06171e", j/80), outline="")
        for x, sx in [(m-w/2+6, 1),(m+w/2-6, -1)]:
            for y, sy in [(6,1),(h-6,-1)]:
                cv.create_line(x,y+sy*82,x,y,x+sx*115,y,fill="#846838",width=2)
                cv.create_line(x,y+sy*26,x+sx*26,y,fill="#ddad52",width=2)
        cv.create_image(m,m-42,image=self.atlas.get(0,98),tags="waiting")
        cv.create_text(m,m+42,text="খেলার বোর্ড তৈরি হচ্ছে…",fill=GOLD,font=ui(15,True),tags="waiting")

    def draw_board(self):
        cv = self.canvas
        self._finish_animation()
        cv.delete("waiting", "center", "dice", "ov", "toast", "fair", "cardpop", "landing")
        self._keys.clear()
        for job in (self._toast_job, self._jobs.pop("warm",None)):
            if job is not None:
                self.root.after_cancel(job)
        self._toast_job = None
        self._toast_q.clear()
        self._fair_badge = None
        self.tok_xy.clear()
        self.token_styles.clear()
        self.table.paint(self.board)
        m, u, w = mid(), self.board_width/1000, self.table_width
        def label(x,y,pts,color,anchor="center",bold=False,tags=("center",)):
            return cv.create_text(x,y,anchor=anchor,fill=color,font=ui(pts,bold),tags=tags)
        self.c_turn = label(m-w/2+26, 30, fs(14), GOLD_HI, "w", True)
        self.c_foot = label(m-w/2+26, 55, fs(10), MUTED, "w")
        self.c_timer = label(m+w/2-23, 30, fs(12), GOLD_HI, "e", True)
        self.c_bank = label(m+w/2-24, self.canvas_size-28, fs(10), PAPER, "e", True)
        self.c_sub = label(m, m+95*u, fs(12), PAPER, bold=True, tags=("center","overview"))
        cv.itemconfigure(self.c_sub,width=.61*self.table.square.width,justify="center")
        self.tile_caption = label(m-w/2+24, self.canvas_size-29, fs(12), GOLD_HI,"w",True)
        cv.itemconfigure(self.tile_caption,text="ঘরে ক্লিক করে দলিল দেখুন")
        self._layout_center()
        self._start_font_warmup()

    def _layout_center(self):
        cv, m = self.canvas, mid()
        square = self.table.mode == "square" and not self._turning
        w = self.table.square.width
        edge = w * .33 if square else self.table_width/2 - 26
        top = m - .32*w if square else 30
        bottom = m + .32*w if square else self.canvas_size - 28
        cv.coords(self.c_turn, m-edge, top)
        cv.coords(self.c_timer, m+edge, top)
        cv.itemconfigure(self.c_turn, state="hidden" if self._turning else "normal")
        if self._turning:
            cv.coords(self.c_timer, m, 26)
        cv.itemconfigure(self.c_timer, anchor="center" if self._turning else "e")
        cv.coords(self.c_foot, m-edge, top+26*K)
        cv.coords(self.tile_caption, m-edge, bottom)
        cv.coords(self.c_bank, m+edge, bottom)
        cv.coords(self.c_sub, m, m+.117*w)
        cv.itemconfigure("overview", state="normal" if square and not self.animating() else "hidden")
        for item in (self.c_bank, self.tile_caption, self.c_foot):
            cv.itemconfigure(item, state="normal" if square else "hidden")

    def _start_font_warmup(self):
        """Tk builds a font the first time a size is used (~50-70 ms each). Draw every popup, card,
        deed and overlay size once on a hidden canvas while the game is idle, and KEEP those items
        (Tk frees a font when nothing uses it), so no later render pays for font creation."""
        if getattr(self, "_warm_cv", None) is None:
            self._warm_cv = tk.Canvas(self.root, width=1, height=1)       # never mapped
        board = self.board
        prop = next(t for t in board["tiles"] if t["type"] == "property")
        rail = next(t for t in board["tiles"] if t["type"] == "rail")
        other = board["tiles"][0]
        cv = self._warm_cv
        jobs = []
        for w in (230, 240):
            jobs += [lambda w=w: art.draw_deed_card(cv, prop, board["groups"], 0, 0, w, FONTS, houses=1,
                                                     owner_name="ক", rules=board.get("rules")),
                     lambda w=w: art.draw_deed_card(cv, prop, board["groups"], 0, 0, w, FONTS, mortgaged=True,
                                                     rules=board.get("rules")),
                     lambda w=w: art.draw_deed_card(cv, rail, board["groups"], 0, 0, w, FONTS),
                     lambda w=w: art.draw_deed_card(cv, other, board["groups"], 0, 0, w, FONTS)]
        for deck in ("chance", "community"):
            jobs.append(lambda d=deck: art.draw_card_face(cv, d, {"bn": "ক খ গ", "amount": 150}, 0, 0,
                                                           self.table.square.width * card_draw.FACE_W,
                                                           self.table.square.width * card_draw.FACE_H, FONTS))
        jobs.append(lambda: art.draw_banknote(cv, 100, 0, 0, 58, FONTS))
        sizes = sorted({fs(v) for v in (6.5, 7, 7.5, 8, 8.5, 9, 9.5, 10, 10.5, 11, 12, 13, 14, 15, 17, 22)})
        for sz in sizes:
            jobs.append(lambda sz=sz: (cv.create_text(0, 0, text="ক", font=ui(sz)),
                                       cv.create_text(0, 0, text="ক", font=ui(sz, True)),
                                       cv.create_text(0, 0, text="ক", font=disp(sz))))
        self._warm_jobs = list(self.table.warm_prints()) + jobs
        self._jobs["warm"] = self.root.after(300, self._warm_step)

    def _warm_step(self):
        if not self.alive or not self._warm_jobs:
            self._jobs.pop("warm", None)
            return
        if self.animating():                          # never compete with an animation frame
            self._jobs["warm"] = self.root.after(200, self._warm_step)
            return
        self._warm_jobs.pop(0)()
        self._jobs["warm"] = self.root.after(15, self._warm_step)

    def poll(self):
        if not self.alive:
            return
        try:
            while self.alive:
                kind, payload = self.inbox.get_nowait()
                if kind == "msg":
                    try:
                        self.on_message(payload)
                    except Exception:        # one bad message must never stop the GUI loop
                        self.log.exception(f"GUI failed to handle {payload.get('type')}")
                elif kind == "status":
                    self.on_status(*payload)
                elif kind == "fatal":
                    self.fatal(payload)
        except queue.Empty:
            pass
        if self.alive:
            self._jobs["poll"] = self.root.after(16, self.poll)

    def on_status(self, text, level="info"):
        names = {"connected": "সংযুক্ত", "closed": "সংযোগ বন্ধ",
                 "disconnected": "সংযোগ বিচ্ছিন্ন — ক্লায়েন্ট আবার চালু করুন"}
        label = names.get(text, text)
        m = re.match(r"reconnecting \(attempt (\d+)/(\d+)\)", text or "")
        if m:
            label = f"পুনঃসংযোগ হচ্ছে… ({bn_digits(m.group(1))}/{bn_digits(m.group(2))})"
        m = re.match(r"server not answering \((\w+)\)", text or "")
        if m:
            label = f"সার্ভার সাড়া দিচ্ছে না ({m.group(1)})"
        if text == "connected":
            if self.ever_connected:
                self.add_event("আবার সংযুক্ত হয়েছেন — খেলা চলছে", "sys")
                self.toast("আবার সংযুক্ত হয়েছেন", "good")
            self.ever_connected = True
        elif level in ("warning", "error"):
            self.add_event(label, "error" if level == "error" else "sys")
        self.conn_text, self.conn_level = label, level
        self._update_status_label()

    def _update_status_label(self):
        colors = {"info": GREEN, "warning": GOLD, "error": RED}
        text = "● " + self.conn_text
        rtt = getattr(self.net, "rtt_ms", None)
        if rtt is not None and getattr(self.net, "connected", False) and self.conn_level == "info":
            text += f"   ·   সাড়া সময় {bn_digits(round(rtt, 1))} ms"
        if self.server_name:
            text += f"   ·   রুম: {self.server_name}"
        self.shortcuts["net"].config(fg=colors.get(self.conn_level, MUTED))
        if self.status.cget("text") != text:
            self.status.config(text=text, fg=colors.get(self.conn_level, MUTED))

    def fatal(self, text):
        """The server refused us (or is unreachable): go back to the connect window if there is one."""
        self.add_event("ত্রুটি: " + text, "error")
        self.conn_text, self.conn_level = text, "error"
        self._update_status_label()
        if self.welcomed or not self.on_back:
            return
        if self.app:
            self.on_back(text)
            return
        self.shutdown()
        threading.Thread(target=self.net.close, daemon=True).start()
        for w in self.root.winfo_children():
            w.destroy()
        self.on_back(text)

    def on_message(self, msg):
        mtype, d = msg.get("type"), msg.get("data") or {}
        if mtype == "WELCOME":
            self.on_welcome(d)
        elif mtype == "EVENT":
            self.on_events(d.get("events") or [])
        elif mtype == "STATE":
            self.on_state(d)
        elif mtype == "CHAT":
            self.add_chat(d.get("name", "?"), d.get("text", ""))
        elif mtype == "ERROR":
            code = d.get("code")
            text = d.get("bn") or d.get("en") or code or ""
            if code == "BAD_PASSWORD":
                text = "ভুল পাসওয়ার্ড — এই রুমে ঢোকা যাবে না।"
            if code in FATAL_CODES:
                self.fatal(text)
            else:
                self.add_event("ত্রুটি: " + text, "error")
                self.toast(text, "bad")
        elif mtype == "GAME_OVER":
            self._schedule_game_over()
        elif mtype == "KICK":
            text = d.get("bn") or d.get("en", "")
            self.add_event(text, "error")
            if d.get("replaced"):
                self.primary_cmd = None
                self.state = None
                self.canvas.itemconfigure(self.turn_window, state="hidden")
                self.action_bar.grid_remove()
                self.add_event("অন্য সংযোগে খেলা চলছে। এই উইন্ডোটি বন্ধ করুন।", "error")
            if d.get("resumable"):          # server restarts from its autosave: net_client reconnects
                self.conn_text, self.conn_level = "পুনঃসংযোগ হচ্ছে… (সার্ভার আবার চালু হচ্ছে)", "warning"
                self._update_status_label()

    def on_welcome(self, d):
        self.new_arrival = not self.welcomed and not d.get("reconnected")
        self.welcomed = True
        self.my_id = d.get("player_id")
        self.spectator = bool(d.get("spectator")) or self.my_id is None
        self.board = d["board"]
        self.server_name = d.get("server_name", "")
        room = f"'{self.server_name}' রুমে"
        if self.spectator:
            self.add_event(f"{room} দর্শক হিসেবে যুক্ত হয়েছেন — শুধু দেখা ও চ্যাট করা যাবে", "me")
        else:
            self.add_event(f"{room} স্বাগতম! আপনি খেলোয়াড় #{bn_digits(self.my_id)}"
                           + (" (আগের আসন ফিরে পেয়েছেন)" if d.get("reconnected") else ""), "me")
        self._set_title()
        self._update_status_label()
        self.draw_board()
        self.request_render()

    def on_events(self, events):
        moves, dice, fair, draw = [], None, None, None
        for e in events:
            kind = e.get("kind")
            if kind == "dice_proof":
                self._log_fair_dice(e)
                fair = e.get("verified")
                continue
            text = self._event_text(e)
            self.add_event(text, self._event_tag(e))
            if kind == "card" and e.get("deck") in art.DECK_STYLE:
                draw = dict(e, effects=[])
                moves.append(draw)
            elif kind == "move":
                if draw is not None:
                    draw["moves_piece"] = True
                moves.append(e)
            elif kind == "dice" and isinstance(e.get("dice"), list) and dice is None:
                dice = e["dice"]
            elif draw is not None and kind in ("pay", "collect", "jail"):
                draw["effects"].append(e)
            else:
                self._present_event(e, text)
        if dice is not None:
            self._fair_badge = fair
        self._start_animation(moves, dice)

    def _present_event(self, e, text, *, on_card=False):
        kind = e.get("kind")
        mine = self.my_id is not None and e.get("pid") == self.my_id
        to_me = self.my_id is not None and e.get("to") == self.my_id
        if kind in ("pay", "collect") and isinstance(e.get("amount"), int) and e["amount"] > 0:
            self.fly_money(e.get("frm") if kind == "pay" else None, e.get("to"), e["amount"])
        if kind in ("collect", "pay") and to_me:
            self.sfx("money")
            if not on_card:
                self.toast(text, "good")
        elif kind == "pay" and e.get("to") is not None:          # rent between players
            self.toast(text, "bad" if e.get("frm") == self.my_id else "info")
        elif kind == "jail" and mine:
            self.sfx("jail")
        elif kind == "buy" and mine:
            self.sfx("buy")
        elif kind == "auction_won":
            self.sfx("won" if mine else "notify")
        elif kind == "auction_start":
            self.sfx("notify")
        elif kind == "trade_offer" and (e.get("trade") or {}).get("to") == self.my_id is not None:
            self.sfx("notify")
        elif kind == "game_over":
            self.sfx("gameover")
        if kind in TOAST_KINDS:
            bad = kind in ("jail", "bankrupt", "trade_failed") or (kind == "trade_rejected" and mine)
            self.toast("নিলাম শুরু! " + text if kind == "auction_start" else text,
                       "bad" if bad else "mine" if mine else "info")

    def _event_text(self, e):
        """The event's Bangla text; trade reasons get a Bangla fallback if the text is missing."""
        text = e.get("bn") or e.get("en") or ""
        if not text and e.get("kind") == "trade_cancelled":
            text = "লেনদেনের প্রস্তাব বাতিল: " + CANCEL_BN.get(e.get("reason"), str(e.get("reason", "")))
        elif not text and e.get("kind") == "trade_failed":
            text = "লেনদেন করা গেল না: " + FAIL_BN.get(e.get("reason"), str(e.get("reason", "")))
        return text

    def _event_tag(self, e):
        kind = e.get("kind", "")
        if kind == "turn":
            return "turn"
        if kind.startswith("auction") or kind == "bid":
            return "auction"
        if kind.startswith("trade"):
            return "trade"
        if self.my_id is not None and e.get("pid") == self.my_id:
            return "me"
        if kind in ("collect",) and e.get("to") == self.my_id:
            return "money"
        if kind in ("join", "leave", "disconnect", "reconnect", "spectator", "timeout"):
            return "sys"
        if kind in ("debt", "bankrupt"):
            return "error"
        return None

    def _log_fair_dice(self, e):
        ok = e.get("verified")               # set by NetworkClient before the GUI sees the event
        if ok is True:
            self.add_event("✓ পাশার ফল যাচাই হয়েছে", "fair_ok")
        elif ok is False:
            self.add_event("✗ ছক্কা যাচাই ব্যর্থ! প্রকাশিত বীজ বা ছক্কা কমিটের সাথে মেলেনি", "fair_bad")
        else:
            self.add_event("ছক্কার প্রমাণ এসেছে (যাচাই করা হয়নি)", "sys")

    def on_state(self, d):
        # A timed auction, game over or unrelated snapshot supersedes the presentation.
        if not self._expect_companion or d.get("auction") or d["state"] != "playing":
            self._finish_animation()
        self._expect_companion = False
        prev = self.state
        self.state = d
        if (d.get("auction") and not (prev or {}).get("auction")) or d["state"] == "over":
            self.hide_details()
        elif not d.get("auction") and d.get("trade") != (prev or {}).get("trade"):
            offer = d.get("trade")
            if offer and self.my_id in (offer["from"], offer["to"]):
                self.select_tab("events")
            elif not offer:
                self.hide_details()
        # Open once, after WELCOME and the first complete snapshot. A reconnect
        # or a spectator watching an active game must never cover the board.
        if self.new_arrival and not self.spectator and d["state"] == "lobby":
            if self.app and not self.app.prefs["tutorial"]:
                self.guide_closed()
            else:
                self.show_rules()
        self.new_arrival = False
        if self.guide and d["state"] != self.guide.opened_in:
            self.guide.close()
        if self.waiting_for_bots and len(d["players"]) >= self.practice_room.players:
            self.waiting_for_bots = False
            if d["state"] == "lobby" and d["host_id"] == self.my_id:
                self.send_cmd("START")
        if self.trade_dialog and not self.can_propose_trade():
            self.trade_dialog.close()
            self.trade_dialog = None
        if self.deed_popup and self.deed_popup.winfo_exists() and prev and (
                prev.get("current") != d.get("current") or prev.get("tiles") != d.get("tiles")
                or prev.get("phase") != d.get("phase")):
            self.deed_popup.destroy()
        now = time.monotonic()
        secs = d.get("turn_seconds_left")
        self.deadline = now + secs if isinstance(secs, (int, float)) else None
        a, asecs = d.get("auction"), d.get("auction_seconds_left")
        self.auction_deadline = now + asecs if isinstance(asecs, (int, float)) and a else None
        if a:
            if self._auction_tile != a.get("tile"):              # a new auction: reset the ring length
                self._auction_tile = a.get("tile")
                self.auction_total = float(self.board.get("rules", {}).get("auction_seconds", 15)) if self.board else 15.0
            if isinstance(asecs, (int, float)):
                self.auction_total = max(self.auction_total, float(asecs), 1.0)
        else:
            self._auction_tile = None
        mine_now = d.get("state") == "playing" and self.my_id is not None and d.get("current") == self.my_id
        mine_before = bool(prev and prev.get("state") == "playing" and prev.get("current") == self.my_id)
        if mine_now and not mine_before:
            self.sfx("turn")
            self.toast("আপনার চাল!", "mine")
        self.request_render()
        if d.get("state") == "over":
            self._schedule_game_over()

    def request_render(self):
        """Coalesce: many STATEs in one frame cause only ONE render of the newest."""
        if self._render_job is None:
            self._render_job = self.root.after_idle(self._render)

    def _render(self):
        self._render_job = None
        if not self.alive:
            return
        self.render_count += 1
        t0 = time.perf_counter()
        s = self.state
        if s and self.board:
            self._update_center(s)
            if not self.animating():
                self.table.update(s, self.token_colors())
                self._place_tokens()
                self._draw_dice()
            self._update_overlay(s)
        self.refresh_panels()
        self.last_render_ms = (time.perf_counter() - t0) * 1000

    def _schedule_game_over(self):
        if self.gameover_shown or not self.state or self.state.get("state") != "over":
            return
        self.gameover_shown = True
        self._jobs["gameover"] = self.root.after(1200, self.show_game_over)

    def show_game_over(self):
        if self.alive and self.state:
            if self.game_over_window and self.game_over_window.top.winfo_exists():
                self.game_over_window.top.lift()
            else:
                self.game_over_window = GameOverWindow(self)

    def _append(self, box, text, tag=None):
        follow = box.yview()[1] >= .995 or not box.winfo_ismapped()
        box.configure(state="normal")
        heading = ("divider",) if tag == "turn" else ()
        box.insert("end", bn_digits(time.strftime("%H:%M:%S")) + "    ", ("time",) + heading)
        box.insert("end", text + "\n", ((tag,) if tag else ()) + heading)
        if int(box.index("end").split(".")[0]) > 600:
            box.delete("1.0", "100.0")
        if follow:
            box.see("end")
        box.configure(state="disabled")

    def add_event(self, text, tag=None):
        self._append(self.events, text, tag)

    def add_chat(self, name, text):
        self._append(self.chat_log, f"{name}: {text}", "me" if name == self.name else "chat")
        self.add_event(f"{name}: {text}", "chat")
        if not self.details.winfo_ismapped() or self.nb.select() != str(self.tabs["chat"]):
            self.unread += 1
            self.shortcuts["chat"].config(text=f"চ্যাট ({bn_digits(self.unread)})", fg=GOLD)
            self.nb.tab(self.tabs["chat"], text=f"চ্যাট ({bn_digits(self.unread)})")

    def on_tab_changed(self, _e=None):
        sel = self.nb.select()
        if sel == str(self.tabs["players"]):
            self._player_details()
        if sel == str(self.tabs["chat"]) and self.unread and self.details.winfo_manager():
            self.unread = 0
            self.shortcuts["chat"].config(text="চ্যাট", fg=TEXT)
            self.nb.tab(self.tabs["chat"], text="চ্যাট")
        if sel == str(self.tabs["stats"]):
            self.refresh_stats()
        if sel == str(self.tabs["assets"]):
            self.refresh_assets()
        if sel == str(self.tabs["net"]):
            self.update_net_tab()

    def select_tab(self, key):
        self.hide_tooltip()
        self.details.place(relx=.5, rely=.5, anchor="center", width=self.panel_width,
                           height=round(self.canvas_size * .9))
        self.details.lift()
        self.nb.select(self.tabs[key])
        self.on_tab_changed()
        if key == "chat":
            self.chat_entry.focus_set()

    def hide_details(self):
        self.details.place_forget()
        self.canvas.focus_set()

    def sfx(self, name):
        if self.sound_on.get():
            self.sound.play(name)

    # ---------------------------------------------------------------- UI -> network
    def send_cmd(self, cmd, data=None):
        if not getattr(self.net, "connected", False):
            self.toast("সংযোগ ফিরে এলে আবার চেষ্টা করুন", "bad")
            return None
        if self.spectator:
            self.add_event("দর্শক কোনো চাল দিতে পারেন না — শুধু চ্যাট করা যাবে", "error")
            return None
        if cmd == "BANKRUPT" and not messagebox.askyesno("নিশ্চিত?", "আপনি কি সত্যিই দেউলিয়া ঘোষণা করবেন?",
                                                         parent=self.root):
            return None
        return self._send(cmd, action_data(cmd, data, self.state))

    def _send(self, cmd, data):
        if self.outgoing is None:  # deterministic preview adapter
            return self.net.send(cmd, data)
        try:
            self.outgoing.put_nowait((cmd, data))
        except queue.Full:
            self.toast("সংযোগ ধীর। একটু পরে চেষ্টা করুন।", "bad")

    def _sender(self):
        # A full TCP buffer must never block Tk. Only the worker calls sendall.
        while self.alive:
            request = self.outgoing.get()
            if request is None or not self.alive:
                break
            self.net.send(*request)

    def escape(self, event):
        if not event.widget.winfo_exists() or event.widget.winfo_toplevel() != self.root or self.guide:
            return
        if self.details.winfo_ismapped():
            self.hide_details()
        elif self.animating():
            self._finish_animation()
        else:
            self.options()

    def toggle_effects(self):
        self.sound.set_enabled(self.sound_on.get())
        if self.app:
            self.app.change("effects", self.sound_on.get())

    def options(self):
        existing = getattr(self, "options_window", None)
        if existing and existing.winfo_exists():
            existing.lift()
            return
        top = self.options_window = tk.Toplevel(self.root, bg=BG, padx=24, pady=18)
        top.title("খেলার মেনু")
        top.transient(self.root)
        top.resizable(False, False)
        top.bind("<Escape>", lambda e: top.destroy())
        tk.Label(top, bg=BG, fg=GOLD, text="খেলার মেনু", font=disp(20)).pack(pady=6)
        tk.Label(top, bg=BG, fg=MUTED, text="মেনু খোলা থাকলেও খেলার সময় চলবে", font=ui(11)).pack()

        def toggle(key, value):
            if self.app:
                self.app.change(key, value)
            if key == "camera":
                self.camera = value
                if not value:
                    self._finish_animation()

        tk.Checkbutton(top, text="শব্দ", variable=self.sound_on, command=self.toggle_effects,
                       bg=BG, fg=TEXT, selectcolor=PANEL2, activebackground=BG,
                       activeforeground=GOLD, font=ui(12)).pack(anchor="w", pady=5)
        for key, title in [("music", "আবহসংগীত"), ("camera", "স্বয়ংক্রিয় ক্লোজ-আপ")]:
            if not self.app and key == "music":
                continue
            var = tk.BooleanVar(top, self.app.prefs[key] if self.app else self.camera)
            tk.Checkbutton(
                top,
                text=title,
                variable=var,
                command=lambda k=key, v=var: toggle(k, v.get()),
                bg=BG,
                fg=TEXT,
                selectcolor=PANEL2,
                activebackground=BG,
                activeforeground=GOLD,
                font=ui(12),
            ).pack(anchor="w", pady=5)

        def home():
            if self.state and self.state["state"] == "playing" and not self.spectator:
                warning = "এই স্থানীয় খেলা শেষ হয়ে যাবে।" if self.practice_room else "সার্ভারের সঙ্গে সংযোগ বিচ্ছিন্ন হবে।"
                if not messagebox.askyesno("মূল মেনু", warning + " ফিরে যাবেন?", parent=top):
                    return
            self.app.home()

        def action(text, cmd, color):
            button = flat_button(top, text, cmd, color, font=ui(12, True), pady=6)
            set_button(button, True)
            button.pack(fill="x", pady=4)

        action("খেলায় ফিরুন", top.destroy, GOLD)
        if self.app:
            action("মূল মেনু", home, PANEL2)
        if self.me() and not self.me()["bankrupt"] and self.state["state"] == "playing":
            action("হার মেনে নিন", lambda: (top.destroy(), self.resign()), RED_WASH)
        top.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - top.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - top.winfo_reqheight()) // 2
        top.geometry(f"+{x}+{y}")
        top.focus_set()

    def resign(self):
        if self.me() and self.state["state"] == "playing" and not self.me()["bankrupt"]:
            self.send_cmd("BANKRUPT")
        else:
            self.quit()

    def show_rules(self):
        if not self.board or not self.state:
            return
        if self.guide is None:
            self.guide = RulesGuide(self)
        self.guide.lift()
        self.guide.focus_set()

    def guide_closed(self):
        self.guide = None
        # The local player joins first. Start the bots only after the guide,
        # so neither the turn clock nor a bot can run ahead of the reader.
        room = self.practice_room
        if room and self.state["state"] == "lobby" and not self.waiting_for_bots and not room.bots:
            self.waiting_for_bots = True
            for bot in [n for n in ("মেঘ", "তৃষা", "রাফি", "নীলা", "তানিম", "মায়া") if n != self.name][:room.players-1]:
                room.add_bot(bot)

    def send_chat(self):
        text = self.chat_var.get().strip()
        if text:
            self._send("CHAT", {"text": text[:200]})
            self.chat_var.set("")

    def _current_deed(self):
        if self.my_turn() and not self.animating():
            tile = self.state.get("pending_buy")
            self.open_deed_popup(self.me()["pos"] if tile is None else tile)

    def on_primary(self):
        if self.primary_cmd and not self.animating():
            self.primary_cmd()

    def bid(self, amount):
        self.send_cmd("BID", {"amount": int(amount)})

    def bid_custom(self):
        a, me = (self.state or {}).get("auction"), self.me()
        amount = parse_amount(self.ov_amount.get())
        if not a or not me:
            return
        if amount is None or amount <= 0:
            self.ov_note(text="ডাকের ঘরে একটি সংখ্যা লিখুন", color=RED)
        elif amount < (a.get("min_next") or 0):
            self.ov_note(text=f"সর্বনিম্ন ডাক {taka(a.get('min_next') or 0)}", color=RED)
        elif amount > me["cash"]:
            self.ov_note(text=f"আপনার আছে মাত্র {taka(me['cash'])}", color=RED)
        else:
            self.bid(amount)
            self.ov_amount.set("")

    def open_trade_dialog(self):
        if not self.can_propose_trade():
            return None
        if self.trade_dialog and self.trade_dialog.top.winfo_exists():
            self.trade_dialog.top.lift()
            return self.trade_dialog
        self.trade_dialog = TradeDialog(self)
        return self.trade_dialog

    def quit(self):
        if self.app:
            self.app.exit()
            return
        self.shutdown()
        threading.Thread(target=self.net.close, daemon=True).start()
        self.root.after(300, self.root.destroy)

    # ---------------------------------------------------------------- queries
    def me(self):
        if not self.state or self.my_id is None:
            return None
        return next((p for p in self.state["players"] if p["id"] == self.my_id), None)

    def player(self, pid):
        return next((p for p in (self.state or {}).get("players", []) if p["id"] == pid), None)

    def pname(self, pid):
        p = self.player(pid)
        return p["name"] if p else "?"

    def my_turn(self) -> bool:
        s, me = self.state, self.me()
        return bool(s and me and not self.spectator and not me["bankrupt"] and s.get("state") == "playing"
                    and s.get("current") == self.my_id)

    def can_propose_trade(self) -> bool:
        s = self.state
        if not self.my_turn() or s.get("phase") not in ("roll", "act", "debt") or s.get("trade"):
            return False
        if self.board and self.board.get("rules", {}).get("trade_enabled") is False:
            return False
        return any(p["id"] != self.my_id and not p["bankrupt"] for p in s["players"])

    def tile_actions(self, tid):
        """{action: enabled} for one of my squares (the phases the engine accepts)."""
        s = self.state or {}
        info = s.get("tiles", {}).get(str(tid))
        t = self.board["tiles"][tid]
        mine = bool(info and info.get("owner") == self.my_id and self.my_turn())
        phase = s.get("phase")
        prop = t["type"] == "property"
        h = info.get("houses", 0) if info else 0
        mort = bool(info and info.get("mortgaged"))
        group = [s.get("tiles", {}).get(str(x["id"]), {}) for x in self.board["tiles"]
                 if prop and x.get("group") == t["group"]]
        heights = [x.get("houses", 0) for x in group] or [0]
        complete = all(x.get("owner") == self.my_id and not x.get("mortgaged") for x in group)
        normal = mine and phase in ("roll", "act")
        raise_cash = mine and phase in ("roll", "act", "debt")
        cash = (self.me() or {}).get("cash", 0)
        supply = (s.get("bank") or {}).get("hotels" if h == 4 else "houses", 1)
        rules = self.board["rules"]
        value = int(t.get("price", 0) * rules.get("mortgage_ratio", .5))
        cost = (value * (100 + round(100 * rules.get("unmortgage_interest", .1))) + 99) // 100
        return {"BUILD": normal and prop and complete and h == min(heights) and h < 5 and supply > 0
                         and cash >= self.board["groups"][t["group"]]["house_cost"],
                "SELL_HOUSE": raise_cash and prop and h > 0 and h == max(heights),
                "MORTGAGE": raise_cash and not mort and max(heights) == 0,
                "UNMORTGAGE": normal and mort and cash >= cost}

    # ---------------------------------------------------------------- board: incremental updates
    def token_colors(self):
        return {p["id"]: self.board["tokens"][p["token"]]["color"] for p in (self.state or {}).get("players", [])}

    def _center_lines(self, s):
        if s.get("state") == "lobby":
            return (f"অপেক্ষা: {bn_digits(len(s['players']))} জন যুক্ত হয়েছেন",
                    "হোস্ট 'খেলা শুরু' চাপলে খেলা শুরু হবে")
        if s.get("state") == "over":
            win = self.player(s.get("winner"))
            return f"খেলা শেষ! বিজয়ী: {win['name'] if win else '-'}", ""
        cur = s.get("current")
        who = "আপনার" if cur == self.my_id else f"{self.pname(cur)}-এর"
        line = f"রাউন্ড {bn_digits(s.get('round', 0))} — এখন {who} চাল"
        phase, tiles = s.get("phase"), self.board["tiles"]
        if phase == "auction" and s.get("auction"):
            sub = f"নিলাম চলছে: '{tiles[s['auction']['tile']]['bn']}'"
        elif phase == "buy" and isinstance(s.get("pending_buy"), int):
            t = tiles[s["pending_buy"]]
            sub = f"'{t['bn']}' কিনবেন? দাম {taka(t.get('price', 0))}"
        elif phase == "debt":
            p = self.player(cur)
            sub = f"ঋণ {taka(-p['cash']) if p else ''} — বাড়ি বিক্রি বা জমি বন্ধক দিয়ে শোধ করুন"
        elif phase == "roll":
            p = self.player(cur)
            sub = "জেলে আছেন — জোড়া পেলে মুক্ত, বা জামিন দিন" if p and p.get("in_jail") else "পাশা ফেলার পালা"
        else:
            sub = "চাল শেষ করুন, বা বাড়ি বানান / লেনদেন করুন" if phase == "act" else ""
        return line, sub

    def _update_center(self, s):
        cv = self.canvas
        line, sub = self._center_lines(s)
        bank = s.get("bank")
        bank_txt = (f"ব্যাংকে বাড়ি {bn_digits(bank.get('houses', 0))} · হোটেল {bn_digits(bank.get('hotels', 0))}"
                    if bank else "")
        limit = s.get("max_rounds")
        foot = f"মোট {num(limit)} রাউন্ড" if limit else "শেষ পর্যন্ত টিকে থাকলেই জয়"
        if s.get("locked"):
            foot += "  ·  ব্যক্তিগত রুম"
        if s.get("spectators"):
            foot += f" · দর্শক {bn_digits(s['spectators'])} জন"
        key = (line, sub, bank_txt, foot, s.get("phase") == "debt")
        if self._keys.get("center") != key:
            self._keys["center"] = key
            cv.itemconfigure(self.c_turn, text=line)
            cv.itemconfigure(self.c_sub, text=sub, fill=mix(RED, PAPER, 0.35) if s.get("phase") == "debt" else PAPER_EDGE)
            cv.itemconfigure(self.c_bank, text=bank_txt)
            cv.itemconfigure(self.c_foot, text=foot)
        self._update_timer_text()

    # ---------------------------------------------------------------- tokens
    def _coin(self, cv, p, cx, cy, r, tags, dim=False):
        if not dim:
            return [cv.create_image(cx,cy,image=self.atlas.get(p["token"],r*2.25),tags=tags)]
        prefix = "dim"
        return [self.pieces.draw(cv, f"{prefix}{p['token']}", cx, cy, r*2, tags)]

    def _ensure_token(self, p, count, current):
        pid = p["id"]
        size = self.table.view.width * token_size(count)
        image = self.atlas.get(p["token"],size)
        style = (image, current)
        if self.token_styles.get(pid) == style:
            return
        self.token_styles[pid] = style
        cv, tag = self.canvas, f"p{pid}"
        x, y = self.tok_xy.setdefault(pid, (0.0, 0.0))
        cv.delete(tag)
        r = image.width()/2
        shadow_y = y + image.height() * .32
        cv.create_oval(x-r*.88, shadow_y-r*.3, x+r*.96, shadow_y+r*.32, fill="#573929",
                       outline=GOLD if current else "#553c37", width=2, tags=("world","tok",tag,f"shadow{pid}"))
        cv.create_image(x, y, image=image, tags=("world","tok",tag,f"figure{pid}"))
        cv.move(tag, *self.table.offset)

    def _targets(self):
        """Where each token should stand now (walking tokens use their animated square)."""
        s = self.state
        by_tile: dict[int, list] = {}
        for p in s["players"]:
            if not p.get("bankrupt"):
                by_tile.setdefault(self.anim_pos.get(p["id"], p["pos"]), []).append(p["id"])
        out = {}
        for i, pids in by_tile.items():
            for (cx, cy), pid in zip(self.table.view.occupants(i, len(pids)), sorted(pids)):
                out[pid] = (cx, cy)
        return out

    def _move_token(self, pid, x, y):
        ox, oy = self.tok_xy[pid]
        if (ox, oy) != (x, y):
            self.canvas.move(f"p{pid}", x - ox, y - oy)
            self.tok_xy[pid] = (x, y)

    def _place_tokens(self):
        s = self.state
        if not s or not self.board:
            return
        cv = self.canvas
        alive = {p["id"]: p for p in s["players"] if not p.get("bankrupt")}
        counts = {}
        for p in alive.values():
            tile = self.anim_pos.get(p["id"], p["pos"])
            counts[tile] = counts.get(tile, 0) + 1
        cur = s.get("current") if s.get("state") == "playing" else None
        for pid, p in alive.items():
            self._ensure_token(p, counts[self.anim_pos.get(pid, p["pos"])], pid == cur)
        for pid in self.tok_xy.keys() - alive.keys():
            cv.delete(f"p{pid}")
            del self.tok_xy[pid]
            self.token_styles.pop(pid, None)
        for pid, (x, y) in sorted(self._targets().items(), key=lambda pair: pair[1][1]):
            self._move_token(pid, x, y)
            cv.tag_raise(f"p{pid}")
        self._raise_overlays()

    def _camera_view(self, mode):
        self.leave_board(None)
        self.table.paint(self.board, mode)
        self.tok_xy.clear()
        self.token_styles.clear()
        self.table.update(self.state, self.token_colors(), show_focus=mode == "square" and not self.animating())
        self._place_tokens()
        self.canvas.delete("landing")
        self._layout_center()
        self._raise_overlays()

    def _turn_board(self, returning, dice=None, focus_pid=None):
        """Animate the board perimeter. Keep the server clock and network poll running."""
        self._turning = True
        self.leave_board(None)
        self.canvas.delete("landing", "fair", "dice")
        self._keys.pop("dice", None)
        focus = self.tok_xy[focus_pid] if focus_pid is not None else None
        duration = motion.FOCUS_MS if focus is not None else motion.TURN_MS
        self.table.begin_turn(self.board, returning, self.state, self.anim_pos, self.token_colors(), focus)
        self._layout_center()
        start = time.monotonic()

        def frame():
            t = min(1, (time.monotonic() - start) * 1000 / duration)
            self.table.turn_frame(t)
            if t < 1:
                self._anim_job = self.root.after(FRAME_MS, frame)
                return
            self._anim_job = None
            self.table.end_turn()
            self._turning = False
            if focus_pid is not None:
                self._camera_view("follow")
                self._focus_player(focus_pid)
            elif returning:
                self._finish_animation()
            else:
                self._camera_view("throw")
                self._start_tumble(dice)

        frame()

    def _focus_player(self, pid):
        self.table.follow(*self.tok_xy[pid], self.board["tiles"][self.anim_pos[pid]])
        self._raise_overlays()
        self._anim_job = self.root.after(motion.FOCUS_HOLD_MS, self._anim_next_square)

    def _pan_to(self, point, callback):
        """Pan across the tilted board, preserving the current zoom and all token positions."""
        # Keep the timer and turn text readable as bright tiles pass behind them.
        self.canvas.itemconfigure("landing-caption", state="hidden")
        x, y = (self.table.m - offset for offset in self.table.offset)
        tx, ty = point
        start = time.monotonic()

        def frame():
            t = min(1, (time.monotonic() - start) * 1000 / motion.PAN_MS)
            t = t * t * (3 - 2 * t)
            self.table.pan_to(x + (tx - x) * t, y + (ty - y) * t)
            if t < 1:
                self._anim_job = self.root.after(FRAME_MS, frame)
            else:
                self._anim_job = None
                callback()

        frame()

    def _return_to_board(self):
        self._anim_job = None
        if self.table.mode == "square":
            self._finish_animation()
        else:
            self._turn_board(True)

    # ---------------------------------------------------------------- animation (after() only)
    def _start_animation(self, moves, dice):
        """Present the roll, hold the result and follow the authoritative route."""
        self._finish_animation()  # a new batch replaces any running animation
        if self.state and not self.tok_xy:
            self._place_tokens()
        steps = []
        for e in moves:
            if e.get("kind") == "card":
                steps.append((None, e))
                self._held_balances = {p["id"]: p["cash"] for p in (self.state or {}).get("players", [])}
                continue
            pid, frm, to = e.get("pid"), e.get("frm"), e.get("to")
            if not all(isinstance(v, int) for v in (pid, frm, to)) or not (0 <= frm < 40 and 0 <= to < 40):
                continue
            if pid not in self.tok_xy:
                continue
            dist = (to - frm) % 40
            path = [(frm + k) % 40 for k in range(1, dist + 1)] if 0 < dist <= MAX_STEP_SQUARES else [to]
            if pid not in self.anim_pos:
                self.anim_pos[pid] = frm  # keep the token where it was until it walks
            steps.append((pid, path))
        self._expect_companion = bool(steps or dice)
        if not self._expect_companion:
            return
        self.hide_details()
        if self.practice_room:
            self.practice_room.presentation_ready.clear()
        if self.canvas.find_withtag("toast") and self.camera:
            # Keep transaction notices above the throw.
            self.canvas.move("toast", 0, 45 - (mid() - .218*self.table.square.width))
        self.primary_cmd = None
        self.canvas.itemconfigure(self.turn_window, state="hidden")
        self.canvas.itemconfigure("overview", state="hidden")
        self.canvas.delete("fair", "dice")
        self._keys.pop("dice", None)
        self.anim_queue = steps
        if steps:
            self._place_tokens()
        if dice and self.camera:
            self._turn_board(False, dice)
        elif dice:
            self._start_tumble(dice)
        else:
            self._anim_job = self.root.after_idle(self._anim_next_square)

    def _next_is_card(self):
        return bool(self.anim_queue and self.anim_queue[0][0] is None)

    def _anim_next_square(self):
        self._anim_job = None
        if not self.anim_queue or not self.state:
            self._return_to_board()
            return
        pid, path = self.anim_queue[0]
        if pid is None:
            if self.table.close:
                point = self.table.view.project(*self.table.anchors[path["deck"]])

                def lift():
                    self._anim_job = self.root.after(motion.FOCUS_HOLD_MS, self.show_card, path)

                self._pan_to(point, lift)
            else:
                self.show_card(path)
            return
        if pid not in self.tok_xy:
            self._finish_animation()
            return
        if self.camera and not self.table.close:
            self._turn_board(False, focus_pid=pid)
            return
        self._ensure_token(self.player(pid), 1, True)
        self.canvas.tag_raise(f"p{pid}")
        self._raise_overlays()
        origin, target = self.anim_pos[pid], path.pop(0)
        self.anim_pos[pid] = target
        if not path:
            self.anim_queue.pop(0)
        self._touched_down = False
        self._step_start = time.monotonic()
        self._tween(pid, origin, target, dict(self.tok_xy), self._targets())

    def _tween(self, walker, origin, target, start, end):
        """Track the board plane separately from the figurine's airborne arc."""
        last = not self.anim_queue or self._next_is_card()
        jumping = (target - origin) % 40 != 1
        corner = origin % 10 == 0 or target % 10 == 0
        elapsed = (time.monotonic() - self._step_start) * 1000
        t = min(1.0, elapsed / motion.step_ms(origin, target, last))
        hop = motion.hop_at(t, last, corner)
        if hop.travel == 1 and not self._touched_down:
            self._touched_down = True
            # Resize the whole group as soon as the walker joins or leaves a shared tile.
            self._place_tokens()
            self.sfx("land" if last else "step")
        for pid, (ex, ey) in end.items():
            if pid not in self.tok_xy:
                continue
            sx, sy = start.get(pid, (ex, ey))
            x = sx + (ex - sx) * hop.travel
            y = sy + (ey - sy) * hop.travel
            self._move_token(pid, x, y)
            if pid != walker:
                continue
            if self.table.close:
                # A continuous pan lets the piece lead and catch up between contacts.
                self.table.follow(
                    sx + (ex - sx) * hop.camera,
                    sy + (ey - sy) * hop.camera,
                    self.board["tiles"][target if hop.travel >= 0.5 else origin],
                )
                self._raise_overlays()
            self._pose_token(walker, x, y, 1 if ex >= sx else -1, hop, jumping, last or corner)

        if t < 1:
            self._anim_job = self.root.after(FRAME_MS, self._tween, walker, origin, target, start, end)
        elif not last:
            self._anim_job = self.root.after_idle(self._anim_next_square)
        else:
            self._anim_job = self.root.after(motion.LAND_MS, self._anim_next_square)

    def _pose_token(self, pid, x, y, direction, hop, jumping, accent):
        resting = self.token_styles[pid][0]
        width = resting.width()
        img = self.atlas.hopping(self.player(pid)["token"], direction * hop.lean, width) if hop.height else resting
        lift = width * hop.height * (1.15 if jumping else 0.57 if accent else 0.44)
        dx, dy = self.table.offset
        x, y = x + dx, y + dy
        cv = self.canvas
        cv.itemconfigure(f"figure{pid}", image=img)
        cv.coords(f"figure{pid}", x, y - lift)
        r = width * (0.45 - 0.18 * hop.height)
        shadow_y = y + img.height() * .32
        cv.coords(f"shadow{pid}", x - r, shadow_y - r * 0.34, x + r, shadow_y + r * 0.34)
        cv.itemconfigure(
            f"shadow{pid}",
            fill=mix("#573929", "#b79062", hop.height * 0.72),
            width=1 if hop.height > 0.15 else 2,
        )

    def _finish_animation(self):
        busy = self.animating() or self.table.mode != "square"
        self._stop_tumble()
        if self._anim_job is not None:
            self.root.after_cancel(self._anim_job)
            self._anim_job = None
        self.canvas.delete("cardpop")
        self._held_balances.clear()
        self.anim_queue, self.anim_pos = [], {}
        if self._turning:
            self.table.end_turn()
            self._turning = False
        if busy:
            self._camera_view("square")
            self._keys.pop("dice", None)
            self._draw_dice()
            self._draw_fair_badge()
            self.request_render()
        if self.practice_room:
            self.practice_room.presentation_ready.set()

    def animating(self) -> bool:
        return bool(self._turning or self.anim_pos or self.anim_queue or self._tumble_faces is not None)

    def _start_tumble(self, final):
        self.sfx("dice")
        self._final_dice = list(final)
        self._impacts = 0
        self._throw_start = time.monotonic()
        self.canvas.delete("fair")
        self._tumble_step()

    def _tumble_step(self):
        elapsed = (time.monotonic() - self._throw_start) * 1000
        self._tumble_job = None
        if elapsed >= motion.THROW_MS:
            self._tumble_faces = [motion.throw_at(motion.THROW_MS, k) for k in range(2)]
            self._draw_dice()
            self._tumble_job = self.root.after(motion.READ_MS, self._begin_walk)
            return
        impacts = sum(elapsed >= ms for ms in motion.IMPACT_MS)
        if impacts > self._impacts:
            self._impacts = impacts
            self.sfx(f"impact{impacts}")
        self._tumble_faces = [motion.throw_at(elapsed, k) for k in range(2)]
        self._draw_dice()
        self._tumble_job = self.root.after(FRAME_MS, self._tumble_step)

    def _begin_walk(self):
        if not self.anim_queue:
            self._return_to_board()
            return
        self._tumble_job = self._tumble_faces = None
        self.canvas.delete("dice")
        self._keys.pop("dice", None)
        self._anim_next_square()

    def _stop_tumble(self):
        if self._tumble_job is not None:
            self.root.after_cancel(self._tumble_job)
        self._tumble_job = self._tumble_faces = None

    def _draw_dice(self, faces=None):
        cv, tumble = self.canvas, self._tumble_faces
        if faces is None and not tumble and self.state:
            faces = self.state.get("last_dice")
        key = None if tumble else tuple(faces or ())
        if key is not None and self._keys.get("dice") == key:
            return
        self._keys["dice"] = key
        cv.delete("dice")
        cv.itemconfigure("overview", state="hidden" if self.animating() else "normal")
        u, m = self.table.square.width / 800, mid()
        if tumble:
            width = self.board_width if self.camera and self.canvas_size >= 520 else 0
            for pose, value in zip(tumble, self._final_dice):
                img = self.atlas.rolling(value, pose.frame, width)
                d = img.width()
                # Leave both stacks visible by setting the dice along the board's diagonal.
                x = m + d * pose.x
                y = m + d * (pose.y + (pose.x * ASPECT if width else 0.19))
                # The shadow sits on the same diamond plane as the bottom of the die.
                rx = d * (0.39 - 0.18 * pose.height)
                ry = rx * ASPECT
                sx, sy = x + d * 0.02, y + d * 0.215
                cv.create_polygon(
                    sx, sy - ry, sx + rx, sy, sx, sy + ry, sx - rx, sy,
                    outline="",
                    fill=mix("#061a21", "#134145", pose.height),
                    tags="dice",
                )
                cv.create_image(x, y - d * pose.height, image=img, tags="dice")
        elif faces and len(faces) == 2:
            for k, value in enumerate(faces):
                cv.create_image(
                    m + (k - 0.5) * 72 * u, m + 166 * u, image=self.atlas.get(value + 5, 64 * u), tags="dice"
                )
            if faces[0] == faces[1]:
                cv.create_text(m-49*u,m+222*u,text="জোড়া",fill=GOLD_HI,font=ui(fs(11),True),tags="dice")
        self._raise_overlays()

    def _draw_fair_badge(self):
        """Pill next to the dice: a drawn tick + 'ন্যায্য' after a verified roll, a cross if it failed."""
        cv = self.canvas
        cv.delete("fair")
        ok = self._fair_badge
        if ok is None:
            return
        m = mid()
        x, y = m + .004*self.table.square.width, m + .278*self.table.square.width
        ic = 10 * K                                      # icon box, drawn with 2 px lines (no emoji)
        t = cv.create_text(x + ic + 6, y, text="ন্যায্য" if ok else "যাচাই ব্যর্থ", anchor="w", fill=TEXT,
                           font=ui(fs(9), True), tags="fair")
        bx = cv.bbox(t)
        art.rounded_rect(cv, x - 8, bx[1] - 3, bx[2] + 8, bx[3] + 3, 6, fill="#13634f" if ok else RED, outline="",
                         tags="fair")
        if ok:
            cv.create_line(x, y, x + ic * 0.38, y + ic * 0.38, x + ic, y - ic * 0.42, fill=TEXT, width=2,
                           capstyle="round", joinstyle="round", tags="fair")
        else:
            h = ic * 0.4
            cv.create_line(x + ic / 2 - h, y - h, x + ic / 2 + h, y + h, fill=TEXT, width=2, capstyle="round", tags="fair")
            cv.create_line(x + ic / 2 - h, y + h, x + ic / 2 + h, y - h, fill=TEXT, width=2, capstyle="round", tags="fair")
        cv.tag_raise(t)
        self._raise_overlays()

    # ---------------------------------------------------------------- card popup and money flights
    def show_card(self, e):
        """Keep the draw at the head of the route until the face is dismissed."""
        deck = e["deck"]
        body = self._event_text(e).split(": ", 1)[-1]
        card = {"bn": body}
        # Some instructions mention a conditional reward or one the player forfeits.
        effects = e.get("effects", ())
        if not e.get("moves_piece") and len(effects) == 1 and effects[0]["kind"] in ("collect", "pay"):
            card["amount"] = effects[0].get("amount")
        cv = self.canvas
        draw = card_draw.Draw(cv, deck, self.table.deck_slot(deck), mid(), self.table.square.width,
                              card, FONTS, tilted=self.table.close)
        start = time.monotonic()

        def frame():
            if not draw.frame((time.monotonic() - start) * 1000):
                self._anim_job = self.root.after(FRAME_MS, frame)
                return
            if not any(pid is None for pid, _ in self.anim_queue[1:]):
                self._held_balances.clear()
                self.draw_cards()
            for effect in effects:
                self._present_event(effect, self._event_text(effect), on_card="amount" in card)
            self._anim_job = self.root.after(CARD_MS, self._dismiss_card)

        frame()

    def _dismiss_card(self):
        if not self._next_is_card():
            return
        if self._anim_job is not None:
            self.root.after_cancel(self._anim_job)
            self._anim_job = None
        self.canvas.delete("cardpop")
        if len(self.anim_queue) == 1:
            self._return_to_board()
            return
        self.anim_queue.pop(0)
        pid, _ = self.anim_queue[0]
        if self.table.close and pid is not None:
            self._pan_to(self.tok_xy[pid], lambda: self._focus_player(pid))
        else:
            self._anim_next_square()

    def fly_money(self, frm, to, amount):
        """Fly banknotes between balances, with the bank just off the left edge."""
        boxes = getattr(self, "card_boxes", {})
        if not boxes or (frm not in boxes and to not in boxes):
            return
        cv = self.cards
        hgt = max(1, int(cv.cget("height")))

        def centre(pid):
            if pid in boxes:
                x0, y0, x1, y1 = boxes[pid]
                return (x0 + x1) / 2, (y0 + y1) / 2
            return -40.0, hgt / 2                      # the bank: just off the left edge
        (ax, ay), (bx, by) = centre(frm), centre(to)
        value = next((v for v in (500, 100, 50, 20, 10, 5, 1) if v <= amount), 1)
        nw = min(52, round(hgt * .74))
        nh = nw / art.NOTE_RATIO
        tag = f"fly{self._fly_n}"
        self._fly_n += 1
        for k in range(min(3, max(1, amount // value))):
            art.draw_banknote(cv, value, ax - nw / 2 + 3 * k, ay - nh / 2 - 3 * k, nw, FONTS, ("fly", tag))
        cv.tag_raise("fly")
        self._fly_step(tag, bx - ax, by - ay, 0)

    def _fly_step(self, tag, dx, dy, k, frames=16):
        cv = self.cards
        if not self.alive:
            return
        if k < frames:
            t0, t1 = k / frames, (k + 1) / frames
            e0, e1 = t0 * t0 * (3 - 2 * t0), t1 * t1 * (3 - 2 * t1)
            hop = -7 * (math.sin(math.pi * t1) - math.sin(math.pi * t0))
            cv.move(tag, dx * (e1 - e0), dy * (e1 - e0) + hop)
            self._jobs[tag] = self.root.after(FRAME_MS + 6, self._fly_step, tag, dx, dy, k + 1, frames)
        else:
            self._jobs[tag] = self.root.after(160, lambda: (cv.delete(tag), self._jobs.pop(tag, None)))

    # ---------------------------------------------------------------- toasts on the felt
    def toast(self, text, kind="info"):
        """Queue a short message that slides in on the felt and fades (one at a time)."""
        if not self.board or not text:
            return
        if kind == "mine":
            self._toast_q.clear()
            if self._toast_job is not None:
                self.root.after_cancel(self._toast_job)
                self._toast_job = None
        self._toast_q.append((text, kind))
        del self._toast_q[:-3]                         # keep only the newest few
        if self._toast_job is None:
            self._next_toast()

    def _next_toast(self):
        self._toast_job = None
        self.canvas.delete("toast")
        if not self._toast_q or not self.alive:
            return
        text, kind = self._toast_q.pop(0)
        cv, m = self.canvas, mid()
        border = {"mine": GOLD, "good": GREEN, "bad": RED}.get(kind, MUTED)
        y = m - .218*self.table.square.width if self.table.mode == "square" and not self.animating() else 45
        t = cv.create_text(m, y + 14, text=text, fill=TEXT, width=.39*self.table_width, justify="center",
                           font=ui(fs(10.5), True), tags="toast")
        x0, y0, x1, y1 = cv.bbox(t)
        box = art.rounded_rect(cv, x0 - 12, y0 - 6, x1 + 12, y1 + 6, 6, fill=FELT_DARK, outline=border, width=2,
                         tags="toast")
        cv.tag_raise(t)
        hold = TOAST_MS if not self._toast_q else 1100      # hurry when more are waiting
        self._toast_anim(box, t, border, 0, hold)

    def _toast_anim(self, box, t, border, k, hold):
        cv = self.canvas
        slide = 6
        if k < slide:                                    # slide up into place
            cv.move("toast", 0, -14 / slide)
            self._toast_job = self.root.after(FRAME_MS, self._toast_anim, box, t, border, k + 1, hold)
        elif k == slide:
            self._toast_job = self.root.after(hold, self._toast_anim, box, t, border, k + 1, hold)
        elif k < slide + 9:                              # fade towards the felt colour
            f = (k - slide) / 8
            cv.itemconfigure(t, fill=mix(TEXT, FELT, f))
            cv.itemconfigure(box, fill=mix(FELT_DARK, FELT, f), outline=mix(border, FELT, f))
            self._toast_job = self.root.after(30, self._toast_anim, box, t, border, k + 1, hold)
        else:
            self._next_toast()

    # ---------------------------------------------------------------- overlays (auction, winner)
    def _raise_overlays(self):
        self.canvas.tag_raise("landing")
        self.canvas.tag_raise("center")
        self.canvas.tag_raise("cardpop")
        self.canvas.tag_raise("toast")
        self.canvas.tag_raise("ov")

    def _update_overlay(self, s):
        a = s.get("auction")
        if a:
            self._show_auction(s, a)
        elif s.get("state") == "over":
            self._show_winner(s)
        elif self._keys.get("ov") is not None:
            self._keys["ov"] = None
            self.canvas.delete("ov")

    def _ov_box(self, height=316):
        """The overlay dialog on the felt, below the title and the toast line."""
        m = mid()
        return m - 217*K, m - 104*K, m + 217*K, m + (height-104)*K

    def _show_auction(self, s, a):
        cv, ff, m = self.canvas, self.ff, mid()
        me = self.me()
        cash = me["cash"] if me else 0
        parts, passed = a.get("participants") or [], set(a.get("passed") or [])
        high, bidder, min_next = int(a.get("high_bid") or 0), a.get("high_bidder"), int(a.get("min_next") or 0)
        in_it = (not self.spectator and self.my_id in parts and self.my_id not in passed
                 and bool(me and not me["bankrupt"]))
        key = ("auction", a.get("tile"), high, bidder, min_next, tuple(parts), tuple(sorted(passed)), cash,
               self.spectator)
        if self._keys.get("ov") == key:
            return
        self._keys["ov"] = key
        if not hasattr(self, "ov_widgets"):
            self._make_auction_widgets()
        cv.delete("ov")
        x0, y0, x1, y1 = self._ov_box()
        self._dialog_box(cv, x0, y0, x1, y1, "ov")
        cv.create_text(x0 + 18, y0 + 20 * K, text="নিলাম", anchor="w", fill=GOLD, font=ui(fs(17), True), tags="ov")
        cv.create_text(x0 + 18, y0 + 44 * K, text="সবাই ডাক দিতে পারেন — সর্বোচ্চ ডাকদাতা জমি পাবেন", anchor="w",
                       fill=MUTED, font=ui(fs(8.5)), tags="ov")
        # countdown ring (its arc and number are updated by tick() every 100 ms)
        rx, ry, rr = x1 - 40 * K, y0 + 38 * K, 26 * K
        cv.create_oval(rx - rr, ry - rr, rx + rr, ry + rr, outline=PANEL2, width=max(4, int(6 * K)), tags="ov")
        self.ov_arc = cv.create_arc(rx - rr, ry - rr, rx + rr, ry + rr, start=90, extent=-359.9, style="arc",
                                    outline=GOLD, width=max(4, int(6 * K)), tags="ov")
        self.ov_secs = cv.create_text(rx, ry, text="", fill=TEXT, font=ui(fs(13), True), tags="ov")
        # the tile card: a paper strip with the group colour, the name in Tiro Bangla, motif and price
        t = self.board["tiles"][a["tile"]]
        chip = tile_chip(self.board, t)
        cx0, cy0, cx1 = x0 + 18, y0 + 66 * K, x1 - 18
        art.rounded_rect(cv, cx0, cy0, cx1, cy0 + 52 * K, 6, fill=PAPER, outline=PAPER_EDGE, tags="ov")
        cv.create_rectangle(cx0, cy0 + 2, cx0 + 12 * K, cy0 + 52 * K - 2, fill=chip, outline="", tags="ov")
        cv.create_text(cx0 + 24 * K, cy0 + 17 * K, text=t["bn"], anchor="w", fill=INK, font=disp(fs(15)), tags="ov")
        cv.create_text(cx0 + 24 * K, cy0 + 39 * K, text=f"দাম {taka(t.get('price', 0))}", anchor="w", fill=INK_SOFT,
                       font=ui(fs(9.5)), tags="ov")
        if t.get("motif"):
            art.draw_motif(cv, t["motif"], cx1 - 28 * K, cy0 + 26 * K, 34 * K, INK, ("ov",))
        # high bid
        hy = cy0 + 74 * K
        cv.create_text(x0 + 18, hy, text="সর্বোচ্চ ডাক", anchor="w", fill=MUTED, font=ui(fs(9)), tags="ov")
        if bidder is not None:
            who = "আপনি" if bidder == self.my_id else self.pname(bidder)
            cv.create_text(x0 + 18, hy + 24 * K, text=f"{taka(high)} — {who}", anchor="w", fill=GOLD_HI,
                           font=ui(fs(17), True), tags="ov")
        else:
            cv.create_text(x0 + 18, hy + 24 * K, text="এখনো কেউ ডাক দেননি", anchor="w", fill=TEXT,
                           font=ui(fs(14), True), tags="ov")
        summary = f"সক্রিয় {num(len(parts)-len(passed))} জন    ·    পাস {num(len(passed))} জন    ·    সর্বনিম্ন ডাক {taka(min_next)}"
        cv.create_text(x0 + 18, hy + 50 * K, text=summary, anchor="w", fill=MUTED,
                       width=x1 - x0 - 36, font=ui(fs(8.5)), tags="ov")
        # buttons (real widgets placed on the canvas)
        by = hy + 76 * K
        w = self.ov_widgets
        amounts = [min_next, max(min_next, high + 50), max(min_next, high + 100)]
        labels = [f"ডাক {taka(amounts[0])}", f"+৫০ → {taka(amounts[1])}", f"+১০০ → {taka(amounts[2])}"]
        bw = (x1 - x0 - 36 - 12) / 3
        for k, b in enumerate(w["quick"]):
            b.amount = amounts[k]
            set_button(b, in_it and amounts[k] <= cash, text=labels[k])
            cv.create_window(x0 + 18 + k * (bw + 6), by, window=b, anchor="nw", width=bw, height=30 * K, tags="ov")
        row2 = by + 36 * K
        cv.create_window(x0 + 18, row2, window=w["entry"], anchor="nw", width=110 * K, height=28 * K, tags="ov")
        w["entry"].config(state="normal" if in_it and min_next <= cash else "disabled")
        set_button(w["bid"], in_it and min_next <= cash)
        cv.create_window(x0 + 24 + 110 * K, row2, window=w["bid"], anchor="nw", width=96 * K, height=28 * K, tags="ov")
        set_button(w["pass"], in_it)
        cv.create_window(x1 - 18, row2, window=w["pass"], anchor="ne", width=96 * K, height=28 * K, tags="ov")
        if self.spectator:
            note, col = "আপনি দর্শক — শুধু দেখছেন", MUTED
        elif self.my_id not in parts:
            note, col = "আপনি এই নিলামে নেই", MUTED
        elif self.my_id in passed:
            note, col = "আপনি পাস দিয়েছেন", MUTED
        elif bidder == self.my_id:
            note, col = "আপনিই এখন সর্বোচ্চ ডাকদাতা!", GOLD_HI
        elif cash < min_next:
            note, col = f"ডাক দেওয়ার মতো টাকা নেই (আছে {taka(cash)})", RED
        else:
            note, col = f"আপনার আছে {taka(cash)}", TEXT
        self.ov_note_id = cv.create_text(x0 + 18, row2 + 44 * K, text=note, anchor="w", fill=col,
                                         font=ui(fs(9.5), True), tags="ov")
        self._raise_overlays()
        self._update_auction_ring()

    def _dialog_box(self, cv, x0, y0, x1, y1, tag):
        """A dialog on the felt: radius 10, two offset shadow layers, gold hairline."""
        art.rounded_rect(cv, x0 + 6, y0 + 6, x1 + 6, y1 + 6, 10, fill=mix(FELT_DARK, INK, 0.5), outline="", tags=tag)
        art.rounded_rect(cv, x0 + 3, y0 + 3, x1 + 3, y1 + 3, 10, fill=FELT_DARK, outline="", tags=tag)
        art.rounded_rect(cv, x0, y0, x1, y1, 10, fill=PANEL, outline=GOLD, width=2, tags=tag)

    def ov_note(self, text, color):
        if getattr(self, "ov_note_id", None):
            self.canvas.itemconfigure(self.ov_note_id, text=text, fill=color)

    def _make_auction_widgets(self):
        ff = self.ff
        quick = []
        for _ in range(3):
            b = flat_button(self.canvas, "", None, GOLD, font=ui(fs(10), True))
            b.config(command=lambda b=b: self.bid(b.amount))
            b.accent_fg = INK
            quick.append(b)
        self.ov_amount = tk.StringVar(master=self.root)
        entry = ttk.Entry(self.canvas, textvariable=self.ov_amount, font=ui(fs(11)))
        entry.bind("<Return>", lambda _e: self.bid_custom())
        bid = flat_button(self.canvas, "ডাক দিন", self.bid_custom, GOLD, font=ui(fs(10), True))
        bid.accent_fg = INK
        pas = flat_button(self.canvas, "পাস", lambda: self.send_cmd("PASS_AUCTION"), SLATE, font=ui(fs(10)))
        self.ov_widgets = {"quick": quick, "entry": entry, "bid": bid, "pass": pas}

    def _update_auction_ring(self):
        if not (self.state or {}).get("auction") or not getattr(self, "ov_arc", None):
            return
        if self.auction_deadline is None:
            left = None
        else:
            left = max(0.0, self.auction_deadline - time.monotonic())
        cv = self.canvas
        frac = 1.0 if left is None else min(1.0, left / max(1.0, self.auction_total))
        col = RED if left is not None and left <= 3 else GOLD
        try:
            cv.itemconfigure(self.ov_arc, extent=-max(0.1, 359.9 * frac), outline=col)
            cv.itemconfigure(self.ov_secs, text="" if left is None else bn_digits(math.ceil(left)),
                             fill=RED if col == RED else TEXT)
        except tk.TclError:
            pass

    def _show_winner(self, s):
        key = ("winner", s.get("winner"), tuple((p["id"], p.get("net_worth")) for p in s["players"]))
        if self._keys.get("ov") == key:
            return
        self._keys["ov"] = key
        cv, ff, m = self.canvas, self.ff, mid()
        cv.delete("ov")
        x0, y0, x1, y1 = self._ov_box(352)
        self._dialog_box(cv, x0, y0, x1, y1, "ov")
        win = self.player(s.get("winner"))
        cv.create_text(m, y0 + 26 * K, text="বিজয়ী", fill=GOLD, font=disp(fs(17)), tags="ov")
        if win:
            self._coin(cv, win, x0 + 54 * K, y0 + 64 * K, 22 * K, ("ov",))
        cv.create_text(m, y0 + 62 * K, text=win["name"] if win else "—", fill=GOLD_HI, font=ui(fs(22), True),
                       tags="ov")
        if win:
            cv.create_text(m, y0 + 92 * K, text=f"মোট সম্পদ {taka(win.get('net_worth', 0))}", fill=GREEN,
                           font=ui(fs(11), True), tags="ov")
        cv.create_line(x0 + 24, y0 + 112 * K, x1 - 24, y0 + 112 * K, fill=GOLD, width=1.5, tags="ov")
        y = y0 + 134 * K
        for rank, p, _cells in stats_rows(s)[:6]:
            first = p["id"] == s.get("winner")
            cv.create_text(x0 + 34, y, text=rank, fill=GOLD if first else TEXT, font=ui(fs(11), True), tags="ov")
            self._coin(cv, p, x0 + 62 * K, y, 9 * K, ("ov",), dim=p["bankrupt"])
            cv.create_text(x0 + 78 * K, y, anchor="w", fill=DIM if p["bankrupt"] else TEXT,
                           text=p["name"] + ("  (দেউলিয়া)" if p["bankrupt"] else ""), font=ui(fs(11)), tags="ov")
            cv.create_text(x1 - 30, y, anchor="e", text=taka(p.get("net_worth", 0)), fill=TEXT,
                           font=ui(fs(11), True), tags="ov")
            y += 25 * K
        if not hasattr(self, "ov_stats_btn"):
            self.ov_stats_btn = flat_button(self.canvas, "পূর্ণ পরিসংখ্যান দেখুন", self.show_game_over, GOLD,
                                            font=ui(fs(10), True))
            set_button(self.ov_stats_btn, True, accent=GOLD)
        cv.create_window(m, y1 - 16 * K, window=self.ov_stats_btn, anchor="s", width=200 * K, height=30 * K, tags="ov")
        self._raise_overlays()

    # ---------------------------------------------------------------- timers
    def tick(self):
        if not self.alive:
            return
        self._ticks += 1
        self._update_auction_ring()
        if self._ticks % 5 == 0:
            self._update_timer_text()
        if self._ticks % 10 == 0:              # once a second is enough for the statistics
            self._update_status_label()
            if self.nb.select() == str(self.tabs["net"]):
                self.update_net_tab()
        self._jobs["tick"] = self.root.after(100, self.tick)

    def _update_timer_text(self):
        s = self.state
        if not s or not self.board or not hasattr(self, "c_timer"):
            return
        text = ""
        if s.get("auction") and self.auction_deadline:
            left = max(0, math.ceil(self.auction_deadline - time.monotonic()))
            text = f"নিলামের সময় বাকি: {bn_digits(left)} সেকেন্ড"
        elif self.deadline and s.get("state") == "playing":
            left = max(0, math.ceil(self.deadline - time.monotonic()))
            text = f"সময় বাকি: {bn_digits(left)} সেকেন্ড"
        if self.canvas.itemcget(self.c_timer, "text") != text:
            self.canvas.itemconfigure(self.c_timer, text=text)

    def update_net_tab(self):
        net, s, v = self.net, self.state or {}, self.net_vals
        st = getattr(net, "stats", None) or {}
        fair = getattr(net, "fair", None) or {}
        v["server"].config(text=f"{self.host}:{self.port}")
        connected = bool(getattr(net, "connected", False))
        v["conn"].config(text="সংযুক্ত" if connected else "বিচ্ছিন্ন", fg=GREEN if connected else RED)
        v["role"].config(text="দর্শক" if self.spectator else
                         (f"খেলোয়াড় #{bn_digits(self.my_id)}" if self.my_id is not None else "—"))
        v["room"].config(text=(self.server_name or "—") + (" (পাসওয়ার্ড)" if s.get("locked") else ""))
        v["proto"].config(text=f"v{bn_digits(PROTOCOL_VERSION)} / {bn_digits(s.get('version', '—'))}")
        rtt = getattr(net, "rtt_ms", None)
        if rtt is None:
            rtt = st.get("rtt_ms")
        v["rtt"].config(text=f"{bn_digits(round(rtt, 1))} ms" if rtt is not None else "—")
        v["reconn"].config(text=bn_digits(st.get("reconnects", 0)))
        v["late"].config(text=bn_digits(st.get("acks_late", 0)))
        v["msgs"].config(text=f"{bn_digits(st.get('msgs_sent', 0))} / {bn_digits(st.get('msgs_recv', 0))}")
        v["bytes"].config(text=f"{fmt_bytes(st.get('bytes_sent', 0))} / {fmt_bytes(st.get('bytes_recv', 0))}")
        v["fair_ok"].config(text=bn_digits(fair.get("verified", 0)), fg=GREEN)
        v["fair_bad"].config(text=bn_digits(fair.get("failed", 0)), fg=RED if fair.get("failed") else TEXT)
        last = fair.get("last_ok")
        v["fair_last"].config(text="✓ ন্যায্য" if last is True else "✗ ব্যর্থ" if last is False else "—",
                              fg=GREEN if last is True else RED if last is False else TEXT)
        commit = fair.get("commit") or s.get("dice_commit")
        v["commit"].config(text=(commit[:16] + "…") if commit else "—", font=("Consolas", 9))
        v["render"].config(text=f"{bn_digits(round(self.last_render_ms, 1))} ms")

    # ---------------------------------------------------------------- right panel
    def refresh_panels(self):
        self.draw_cards()
        self.refresh_actions()
        self.refresh_trade()
        sel = self.nb.select()                       # hidden tabs are refreshed when they are opened
        if sel == str(self.tabs["assets"]):
            self.refresh_assets()
        if sel == str(self.tabs["stats"]):
            self.refresh_stats()

    def draw_cards(self):
        """Keep balances visible during both the square board and the moving camera."""
        s = self.state or {}
        if not self.board:
            return
        players = s.get("players", [])
        current = s.get("current") if s.get("state") == "playing" else None
        cv = self.cards
        layout = (tuple(p["id"] for p in players), current, self.my_id)
        if self._keys.get("cards_layout") != layout:
            self._keys["cards_layout"] = layout
            self._card_keys.clear()
            self.card_boxes.clear()
            cv.delete("card")
            # The active seat expands in place, preserving the order around the table.
            extra = 0.45 if len(players) <= 4 else 0.28
            gap = 5
            unit = (self.table_width - gap * (len(players) + 1)) / (
                len(players) + extra * (current in layout[0]) or 1
            )
            x = gap
            for p in players:
                end = x + unit * (1 + extra if p["id"] == current else 1)
                self.card_boxes[p["id"]] = (round(x), 5, round(end), self.strip_height - 3)
                x = end + gap

        for p in players:
            pid = p["id"]
            if pid in self._held_balances:
                p = dict(p, cash=self._held_balances[pid])
            key = (p["token"], p["name"], p["cash"], p.get("connected", True), p.get("bankrupt"))
            if self._card_keys.get(pid) != key:
                self._card_keys[pid] = key
                cv.delete(f"seat{pid}")
                self._balance(p, pid == current, self.card_boxes[pid])
        cv.tag_raise("fly")
        if self.details.winfo_ismapped() and self.nb.select() == str(self.tabs["players"]):
            self._player_details()

    def _balance(self, player, active, box):
        cv = self.cards
        x, y, right, bottom = box
        w, h = right - x, bottom - y
        tags = ("card", f"seat{player['id']}")
        color = self.board["tokens"][player["token"]]["color"]
        off = player.get("bankrupt") or not player.get("connected", True)
        if off:
            color = mix(color, SLATE, 0.68)
        fill = mix("#081c27", color, 0.52 if active else 0.34)
        edge = GOLD if active else mix(fill, color, 0.7)
        art.rounded_rect(cv, x, y, right, bottom, 9, fill=fill, outline=edge, width=2, tags=tags)
        icon = min(h * 0.86, w * 0.31)
        room = round(w - icon - 14)
        name = player["name"] + (" · আপনি" if player["id"] == self.my_id else "")
        if player.get("bankrupt"):
            name = "দেউলিয়া"
        elif not player.get("connected", True):
            name = "অফলাইন"
        family = ui(10)[0]
        small = (family, -max(10, round(h * 0.29)), "bold")
        if cv.tk.call("font", "measure", small, name) > room:
            name = "আপনি" if player["id"] == self.my_id else player["name"]
            if cv.tk.call("font", "measure", small, name) > room:
                name = "#" + bn_digits(player["id"])
        cash = taka(player["cash"])
        size = round(h * (0.48 if active else 0.41))
        while size > 8 and cv.tk.call("font", "measure", (family, -size, "bold"), cash) > room:
            size -= 1
        amount_font = (family, -size, "bold")
        text_width = max(cv.tk.call("font", "measure", f, t) for f, t in ((small, name), (amount_font, cash)))
        left = round(x + icon + 9 + max(0, room - text_width) / 2)
        self._coin(cv, player, left - icon / 2 - 4, (y + bottom) / 2, icon / 2, tags, dim=off)
        cv.create_text(
            left,
            y + h * 0.29,
            text=name,
            anchor="w",
            font=small,
            fill=GOLD_HI if active else "#d6ebed",
            tags=tags,
        )
        cv.create_text(
            left,
            y + h * 0.69,
            text=cash,
            font=amount_font,
            anchor="w",
            fill="#ffb6ab" if player["cash"] < 0 else "#ffffff",
            tags=tags,
        )

    def _player_details(self):
        s = self.state or {}
        players = s.get("players", [])
        cv = self.player_details
        cv.delete("all")
        cv.config(height=max(1, len(players) * 88))
        for row, p in enumerate(players):
            owned = sorted(
                (int(i), bool(v.get("mortgaged")))
                for i, v in s.get("tiles", {}).items()
                if v.get("owner") == p["id"]
            )
            self._draw_card(
                cv,
                p,
                4,
                row * 88 + 2,
                self.panel_width - 66,
                row * 88 + 84,
                p["id"] == s.get("current"),
                s.get("host_id"),
                owned,
                ("details",),
            )

    def _draw_card(self, cv, p, x0, y0, x1, y1, current, host, tiles, tags):
        off = not p.get("connected", True) or p.get("bankrupt")
        art.rounded_rect(cv, x0, y0, x1, y1, 12, fill=GOLD_WASH if current else PANEL2,
                         outline=GOLD if current else PANEL2, width=2, tags=tags)
        large = y1 - y0 > 80
        cy = (y0+y1)/2
        self._coin(cv, p, x0+30, cy, 24 if large else 21, tags, dim=off)
        me = p["id"] == self.my_id
        name = p["name"] + (" (আপনি)" if me else "")
        worth = cv.create_text(x1-10, y0+8, text=f"সম্পদ {taka(p.get('net_worth', p['cash']))}", anchor="ne",
                               fill=MUTED, font=ui(11 if large else 10), tags=tags)
        label = cv.create_text(x0+58, y0+6, text=name, anchor="nw", fill=MUTED if off else (GOLD_HI if me else TEXT),
                               font=ui(13 if large else 11, True), tags=tags)
        if cv.bbox(label)[2] + 6 > cv.bbox(worth)[0]:
            cv.delete(worth)
        cash_col = MUTED if off else (RED if p["cash"] < 0 else TEXT)
        cv.create_text(x0+58, cy-10, text=taka(p["cash"]), anchor="nw", fill=cash_col,
                                   font=ui(18 if large else 14, True), tags=tags)
        badges = []
        if p.get("bankrupt"):
            badges.append(("দেউলিয়া", RED, TEXT))
        elif not p.get("connected", True):
            badges.append(("সংযোগ বিচ্ছিন্ন", SLATE, TEXT))
        if p.get("in_jail"):
            badges.append(("জেলে", RED, TEXT))
        if p.get("jail_cards"):
            badges.append((f"মুক্তি কার্ড {num(p['jail_cards'])}", SLATE, TEXT))
        if p["id"] == host:
            badges.append(("হোস্ট", SLATE, TEXT))
        bx, by = x1 - 8, y1 - 12                     # badges: bottom right, right to left
        for text, bg, fg in badges:
            t = cv.create_text(bx - 6, by, text=text, anchor="e", fill=fg, font=ui(8, True), tags=tags)
            b = cv.bbox(t)
            if b[0] < x0 + 55:
                cv.delete(t)
                break
            art.rounded_rect(cv, b[0] - 6, b[1] - 1, b[2] + 6, b[3] + 1, 6, fill=bg, outline="", tags=tags)
            cv.tag_raise(t)
            bx = b[0] - 12
        sx, sw = x0 + 58, 7
        sy = y1 - 11
        limit = min(x1 - 8, bx + 4) if badges else x1 - 8
        for tid, mortgaged in tiles:
            if sx + sw > limit:
                break
            chip = tile_chip(self.board, self.board["tiles"][tid])
            cv.create_rectangle(sx, sy, sx + sw, sy + sw, fill=PANEL2 if mortgaged else chip, outline=chip,
                                width=1.5, tags=tags)
            sx += sw + 4

    def refresh_actions(self):
        """One big primary button for the most likely legal action, plus the secondary ones."""
        s, me = self.state, self.me()
        self.canvas.itemconfigure(self.turn_window, state="hidden")
        self.primary_cmd = None
        if self.spectator:
            self.action_bar.grid_remove()
            self.spect_banner.grid(row=3, column=0, sticky="ew", pady=(6, 0))
            return
        self.spect_banner.grid_remove()
        if not s or self.animating() or s.get("auction") or self.canvas.find_withtag("cardpop"):
            return
        if s["state"] == "playing" and not self.my_turn():
            return
        if s["state"] == "over":
            return
        self.canvas.itemconfigure(self.turn_window, state="normal")
        self.action_bar.grid()
        phase = s.get("phase")
        my_turn = self.my_turn()
        cmd, text, accent, enabled = None, "অপেক্ষা করুন…", GOLD, False
        if s.get("state") == "lobby":
            if self.practice_room:
                text = "খেলা শুরু হচ্ছে…" if self.practice_room.bots else "নিয়ম দেখে শুরু করুন"
            elif s.get("host_id") == self.my_id:
                n = len(s["players"])
                cmd, enabled = (lambda: self.send_cmd("START")), n >= 2
                text = "খেলা শুরু করুন" if n >= 2 else "আরও খেলোয়াড়ের অপেক্ষা…"
            else:
                text = "হোস্টের খেলা শুরু করার অপেক্ষা…"
        elif phase == "roll":
            cmd, text, enabled = (lambda: self.send_cmd("ROLL")), "পাশা ফেলুন", True
        elif phase == "buy":
            t = self.board["tiles"][s["pending_buy"]] if isinstance(s.get("pending_buy"), int) else {}
            price = t.get("price", 0)
            cmd, enabled = (lambda: self.send_cmd("BUY")), bool(me and me["cash"] >= price)
            text = f"কিনুন — {t.get('bn', '')} {taka(price)}" if enabled else "কেনার টাকা নেই — নিলামে দিন"
        elif phase == "act":
            cmd, text, enabled = (lambda: self.send_cmd("END_TURN")), "চাল শেষ করুন", True
        elif phase == "debt":
            cmd, text, enabled, accent = (lambda: self.select_tab("assets")), \
                f"ঋণ {taka(-me['cash'])} — বাড়ি বিক্রি বা বন্ধক দিন", True, RED
        self.primary_cmd = cmd if enabled else None
        set_button(self.primary, enabled, accent=accent, text=text)
        rules = self.board["rules"] if self.board else {}
        bail = rules.get("jail_bail", 50)
        self.buttons["bail"].config(text=f"জামিন  {taka(bail)}")
        self.buttons["decline"].config(text="নিলামে দিন" if rules.get("auction_enabled") else "কিনব না")
        enable = {
            "deed": my_turn and phase in ("buy","act"),
            "assets": my_turn and phase in ("buy", "act", "roll"),
            "decline": my_turn and phase == "buy",
            "bail": my_turn and phase == "roll" and bool(me and me.get("in_jail") and me["cash"] >= bail),
            "card": my_turn and phase == "roll" and bool(me and me.get("in_jail") and me.get("jail_cards")),
            "trade": self.can_propose_trade(),
            "bankrupt": my_turn and phase == "debt",
        }
        column = 0
        for c in range(3):
            self.secondary.grid_columnconfigure(c, weight=0)
        for key, b in self.buttons.items():
            if enable[key]:
                row, col = divmod(column, 3)
                self.secondary.grid_columnconfigure(col, weight=1)
                b.grid(row=row, column=col, padx=2, pady=1, sticky="ew")
                column += 1
                set_button(b, True)
            else:
                b.grid_remove()
                set_button(b, False)
        if any(enable.values()):
            self.secondary.grid()
        else:
            self.secondary.grid_remove()
        if not enabled:
            self.primary.config(disabledforeground=MUTED, bg=PANEL2)

    def _trade_items(self, tiles, cash):
        names = [self.board["tiles"][t]["bn"] for t in tiles if isinstance(t, int) and 0 <= t < 40]
        if cash:
            names.append(taka(cash))
        return ", ".join(names) if names else "কিছু না"

    def refresh_trade(self):
        s = self.state
        tr = s.get("trade") if s else None
        if not tr or not self.board:
            self.trade_box.grid_remove()
            return
        self.trade_box.grid()
        give = self._trade_items(tr.get("give_tiles") or [], tr.get("give_cash") or 0)
        want = self._trade_items(tr.get("want_tiles") or [], tr.get("want_cash") or 0)
        frm, to = self.pname(tr.get("from")), self.pname(tr.get("to"))
        for b in (self.tr_accept, self.tr_reject, self.tr_cancel):
            b.pack_forget()
        if not self.spectator and tr.get("to") == self.my_id:
            self.tr_title.config(text=f"{frm} আপনাকে লেনদেনের প্রস্তাব দিয়েছেন")
            self.tr_get.config(text=f"আপনি পাবেন:  {give}")
            self.tr_give.config(text=f"আপনি দেবেন:  {want}")
            for b in (self.tr_accept, self.tr_reject):
                b.pack(side="top", pady=2, fill="x")
                set_button(b, True)
        elif not self.spectator and tr.get("from") == self.my_id:
            self.tr_title.config(text=f"আপনার প্রস্তাব {to}-এর কাছে — অপেক্ষমাণ…")
            self.tr_get.config(text=f"আপনি পাবেন:  {want}")
            self.tr_give.config(text=f"আপনি দেবেন:  {give}")
            self.tr_cancel.pack(side="top", pady=2, fill="x")
            set_button(self.tr_cancel, True)
        else:
            self.tr_title.config(text=f"{frm} → {to}: লেনদেনের প্রস্তাব (অপেক্ষমাণ…)")
            self.tr_get.config(text=f"{frm} দেবেন:  {give}")
            self.tr_give.config(text=f"{to} দেবেন:  {want}")

    def refresh_assets(self):
        """সম্পদ tab: my squares with manage buttons (build / sell / mortgage / unmortgage).

        Rows are widgets created ONCE per square and then only re-configured, so a STATE never
        destroys and rebuilds the list (that alone used to cost ~35 ms per render)."""
        s = self.state or {}
        me = self.me()
        if not self.board:
            return
        tiles = s.get("tiles", {})
        mine = sorted(int(k) for k, v in tiles.items() if v.get("owner") == self.my_id)
        bank = s.get("bank") or {}
        acts = {tid: {key: legal and not self.animating() for key, legal in self.tile_actions(tid).items()}
                for tid in mine}
        key = (tuple((t, tiles[str(t)].get("houses", 0), bool(tiles[str(t)].get("mortgaged"))) for t in mine),
               me and me["cash"], me and me.get("net_worth"), repr(bank), self.spectator,
               tuple(tuple(sorted(a.items())) for a in acts.values()))
        if self._keys.get("assets") == key:
            return
        self._keys["assets"] = key
        head = ""
        if me:
            head = f"নগদ {taka(me['cash'])}   ·   মোট সম্পদ {taka(me.get('net_worth', me['cash']))}"
        if bank:
            head += f"   ·   ব্যাংকে বাড়ি {num(bank.get('houses', 0))} · হোটেল {num(bank.get('hotels', 0))}"
        self.assets_head.config(text=head or "দর্শক: কোনো সম্পদ নেই")
        inner = self.assets_list.inner
        rows = self._asset_rows
        for tid in [t for t in rows if t not in mine]:
            rows.pop(tid)["row"].destroy()
        if self._assets_empty is None:
            self._assets_empty = tk.Label(inner, text="এখনো কোনো জমি নেই। বোর্ডে নিজের জমিতে ক্লিক করলেও "
                                                      "এই কাজগুলো করা যায়।", bg=PANEL2, fg=MUTED, font=ui(10))
        if not mine:
            self._assets_empty.pack(anchor="w", pady=6)
        else:
            self._assets_empty.pack_forget()
        order_changed = list(rows) != [t for t in mine if t in rows] or any(t not in rows for t in mine)
        for tid in mine:
            if tid not in rows:
                rows[tid] = self._make_asset_row(inner, tid)
        if order_changed:
            for tid in mine:
                rows[tid]["row"].pack_forget()
            for tid in mine:
                rows[tid]["row"].pack(fill="x", pady=1)
            self._asset_rows = {tid: rows[tid] for tid in mine}
            rows = self._asset_rows
        for tid in mine:
            info, r = tiles[str(tid)], rows[tid]
            h = info.get("houses", 0)
            status = "বন্ধক" if info.get("mortgaged") else ("হোটেল" if h == 5 else f"{num(h)} বাড়ি" if h else "")
            if r["status"].cget("text") != status:
                r["status"].config(text=status, fg=RED if info.get("mortgaged") else MUTED)
            for cmd, btn in r["buttons"].items():
                set_button(btn, acts[tid][cmd])

    def _make_asset_row(self, inner, tid):
        t = self.board["tiles"][tid]
        row = tk.Frame(inner, bg=PANEL2)
        tk.Frame(row, bg=tile_chip(self.board, t), width=12, height=18).pack(side="left", padx=(0, 8))
        tk.Label(row, text=t["bn"], bg=PANEL2, fg=TEXT, font=disp(10), width=14, anchor="w").pack(side="left")
        status = tk.Label(row, text="", bg=PANEL2, fg=MUTED, font=ui(9), width=8, anchor="w")
        status.pack(side="left")
        buttons = {}
        for cmd, label in (("UNMORTGAGE", "ছাড়ান"), ("MORTGAGE", "বন্ধক"), ("SELL_HOUSE", "বাড়ি বেচুন"),
                           ("BUILD", "বাড়ি বানান")):
            b = flat_button(row, label, lambda c=cmd, i=tid: self.send_cmd(c, {"tile": i}),
                            GOLD if cmd == "BUILD" else SLATE, font=ui(9), padx=6)
            b.pack(side="right", padx=(4, 0))
            buttons[cmd] = b
        return {"row": row, "status": status, "buttons": buttons}

    def refresh_stats(self):
        s = self.state
        if not s or not self.board or not s.get("stats"):
            return
        key = (repr(s.get("stats")), tuple((p["id"], p.get("net_worth"), p["bankrupt"]) for p in s["players"]))
        if self._keys.get("stats") == key:
            return
        self._keys["stats"] = key
        inner = self.stats_holder.inner
        for w in inner.winfo_children():
            w.destroy()
        # Two lines per player keep all columns visible even on a small laptop.
        for rank, player, cells in stats_rows(s):
            row = tk.Frame(inner, bg=PANEL, padx=10, pady=5)
            row.pack(fill="x", pady=(0, 4))
            cash = taka(player["net_worth"])
            name = player["name"] + ("  ·  দেউলিয়া" if player["bankrupt"] else "")
            tk.Label(row, text=f"{rank}    {name}", font=ui(11, True), bg=PANEL, fg=TEXT).grid(
                row=0, column=0, sticky="w")
            tk.Label(row, text=cash, font=ui(12, True), bg=PANEL, fg=GOLD_HI).grid(row=0,column=1,sticky="e")
            row.columnconfigure(0, weight=1)
            detail = "    ·    ".join(f"{label} {v}" for (_, label, _), v in zip(STAT_COLS, cells))
            tk.Label(row, text=detail, font=ui(10), bg=PANEL, fg=MUTED, wraplength=self.panel_width-85,
                     justify="left").grid(row=1, column=0, columnspan=2, sticky="w")
        top3, land = top_landings(s)
        if top3:
            text = "সবচেয়ে বেশি থামা ঘর:  " + "   ".join(
                f"{bn_digits(n)}. {self.board['tiles'][i]['bn']} ({bn_digits(land[i])})" for n, i in enumerate(top3, 1))
            tk.Label(inner, text=text, bg=PANEL2, fg=GOLD, font=ui(10, True), anchor="w").pack(
                anchor="w", pady=(6, 0))

    # ---------------------------------------------------------------- mouse: hover tooltip, click menu
    def tile_at(self, x, y):
        return self.table.hit(x, y) if self.table and self.board and not self.animating() else None

    def leave_board(self, event):
        self._hover_tile = None
        if self.board:
            self.canvas.itemconfigure(self.tile_caption,text="ঘরে ক্লিক করে দলিল দেখুন")
        self.hide_tooltip()

    def on_motion(self, event):
        if not self.board:
            return
        i = self.tile_at(event.x, event.y)
        if i == self._hover_tile:
            return
        self._hover_tile = i
        title = "ঘরে ক্লিক করে দলিল দেখুন"
        if i is not None:
            tile = self.board["tiles"][i]
            title = tile["bn"] + ("   ·   " + taka(tile["price"]) if tile.get("price") else "")
        self.canvas.itemconfigure(self.tile_caption,text=title)
        self.canvas.config(cursor="hand2" if i is not None else "")
        self.hide_tooltip()
        if i is not None:
            self._hover_job = self.root.after(380, self.show_tooltip, i, event.x_root, event.y_root)

    def show_tooltip(self, tid, x, y):
        """Deed card next to the mouse (an undecorated always-on-top window)."""
        self._hover_job = None
        self.hide_tooltip()
        tip = self.tooltip = tk.Toplevel(self.root, bg=BG)
        tip.overrideredirect(True)
        tip.attributes("-topmost", True)
        deed_canvas(tip, self.board, self.state, tid, width=230).pack()
        tip.update_idletasks()
        w, h = tip.winfo_reqwidth(), tip.winfo_reqheight()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        px = x + 18 if x + 18 + w < sw else x - w - 18
        py = min(max(0, y - h // 3), sh - h - 50)
        tip.geometry(f"+{int(px)}+{int(py)}")
        return tip

    def hide_tooltip(self):
        if self._hover_job is not None:
            self.root.after_cancel(self._hover_job)
            self._hover_job = None
        if self.tooltip is not None:
            self.tooltip.destroy()
            self.tooltip = None

    def on_click(self, event):
        if "revealed" in self.canvas.gettags("current"):
            self._dismiss_card()
            return
        i = self.tile_at(event.x, event.y)
        if i is None or not self.board:
            return
        info = (self.state or {}).get("tiles", {}).get(str(i))
        self.hide_tooltip()
        manage = bool(info and info.get("owner") == self.my_id and not self.spectator)
        self.open_deed_popup(i, event.x_root, event.y_root, manage=manage)

    def open_deed_popup(self, tid, x=None, y=None, manage=False):
        """The দলিল card in its own window; for my own square also the manage buttons."""
        if self.deed_popup is not None and self.deed_popup.winfo_exists():
            self.deed_popup.destroy()
        ff = self.ff
        top = self.deed_popup = tk.Toplevel(self.root, bg=BG)
        top.title(f"দলিল — {self.board['tiles'][tid]['bn']}")
        top.transient(self.root)
        top.resizable(False, False)
        top.bind("<Escape>", lambda _e: top.destroy())
        deed_canvas(top, self.board, self.state, tid, width=240).pack(padx=12, pady=(12, 4))
        info = (self.state or {}).get("tiles", {}).get(str(tid))
        if manage or (info and info.get("owner") == self.my_id and not self.spectator):
            acts = self.tile_actions(tid)
            grid = tk.Frame(top, bg=BG)
            grid.pack(fill="x", padx=10)
            for n, (cmd, label) in enumerate((("BUILD", "বাড়ি বানান"), ("SELL_HOUSE", "বাড়ি বিক্রি"),
                                              ("MORTGAGE", "বন্ধক রাখুন"), ("UNMORTGAGE", "বন্ধক ছাড়ান"))):
                def run(c=cmd):
                    self.send_cmd(c, {"tile": tid})
                    top.destroy()
                b = flat_button(grid, label, run, GOLD if cmd == "BUILD" else SLATE, font=ui(10, True), pady=3)
                set_button(b, acts[cmd])
                b.grid(row=n // 2, column=n % 2, sticky="ew", padx=2, pady=2)
                grid.grid_columnconfigure(n % 2, weight=1)
            if not any(acts.values()):
                tk.Label(top, text="এখন কিছু করা যাবে না (আপনার চাল হলে করা যাবে)", bg=BG, fg=MUTED,
                         font=ui(9)).pack()
        b = flat_button(top, "বন্ধ করুন", top.destroy, SLATE, font=ui(10), padx=14)
        set_button(b, True)
        b.pack(pady=(4, 10))
        top.update_idletasks()
        if x is None:
            x = self.root.winfo_rootx() + self.table_width // 2 - top.winfo_reqwidth() // 2
            y = self.root.winfo_rooty() + 60
        else:
            x = x + 16
            y = max(0, min(y - top.winfo_reqheight() // 2, self.root.winfo_screenheight() - top.winfo_reqheight() - 60))
        x = max(0, min(x, self.root.winfo_screenwidth() - top.winfo_reqwidth() - 24))
        top.geometry(f"+{int(x)}+{int(y)}")
        top.focus_set()
        return top


# ----------------------------------------------------------------------------- entry point
class Application:
    """Own the one Tk root, the current match and the lifetime of its local room."""

    def __init__(self, root, args, log):
        self.root, self.args, self.log = root, args, log
        self.defaults = dict(
            name=args.name, host=args.host, port=args.port, password=args.password, spectate=args.spectate
        )
        self.game = self.room = self.atlas = self.guide = None
        self.busy = False
        self.music = Music(log)
        self.saved = menu.read_settings()
        self.prefs = dict(self.saved)
        if args.mute:
            self.prefs.update(music=False, effects=False)
        self.warning = ""
        setup_theme(root)
        root.protocol("WM_DELETE_WINDOW", self.exit)
        self.menu = menu.Menu(root, self)
        self.menu.loading("ছবি ও গুটি সাজানো হচ্ছে…", 0.15)
        root.after(110, self.load)

    def load(self):
        self.atlas = Atlas(self.root)
        self.pieces = Pieces(self.root)
        self.board = load_game_data()
        self.state = {"state": "menu", "max_rounds": 10}
        self.menu.loading("সংগীত ও খেলার নিয়ম প্রস্তুত হচ্ছে…", 0.72)
        self.root.after(250, self.ready)

    def ready(self):
        a = self.args
        if a.demo:
            self.start(a.name or "অতিথি", None, 0, None, False)
        elif a.host and a.name:
            self.start(a.name, a.host, a.port, a.password or None, a.spectate)
        else:
            self.menu.home()
            self.score()

    def score(self):
        track = "tea-gardens" if self.game else "river-lights"
        self.music.play(track if self.prefs["music"] else None)

    def change(self, key, value):
        self.prefs[key] = self.saved[key] = value
        if key == "music":
            self.score()
        try:
            menu.save_settings(self.saved)
        except OSError:
            self.warning = "সেটিংস এই সেশনের জন্য প্রযোজ্য। ডিস্কে সংরক্ষণ করা যায়নি।"

    def rules(self):
        if not self.guide:
            self.guide = RulesGuide(self)
            self.guide.grab_set()
            self.guide.focus_set()
            self.root.unbind("<Return>")

    def guide_closed(self):
        self.guide = None
        self.root.bind("<Return>", lambda e: self.menu.setup())

    def disconnect(self):
        if self.game:
            self.game.shutdown()
            threading.Thread(target=self.game.net.close, daemon=True).start()
            self.game = None
        if self.room:
            self.room.close()
            self.room = None

    def reset(self):
        self.disconnect()
        self.root.unbind("<Escape>")
        self.root.unbind("<Return>")
        self.root.protocol("WM_DELETE_WINDOW", self.exit)
        for w in self.root.winfo_children():
            w.destroy()
        self.busy = False

    def home(self):
        self.reset()
        self.menu = menu.Menu(self.root, self)
        self.menu.home()
        self.score()

    def lan(self, error=""):
        self.reset()
        self.score()
        window = ConnectWindow(self.root, self.defaults, self.start, error, self.args.discovery_port, log=self.log)
        back = flat_button(window.status.master, "‹  মূল মেনু", self.home, PANEL2, font=ui(10, True), padx=10)
        set_button(back, True)
        back.pack(anchor="w")
        self.root.bind("<Escape>", lambda e: self.home())

    def start(self, name, host, port, password, spectate, bots=2, rounds=10):
        if self.busy:
            return
        self.reset()
        self.busy = True
        self.defaults["name"] = name
        if host is not None:
            self.defaults.update(host=host, port=port, password=password or "", spectate=spectate)
        self.menu = menu.Menu(self.root, self)
        self.menu.loading("স্থানীয় খেলা তৈরি হচ্ছে…" if host is None else "রুমে যুক্ত হচ্ছেন…", 0.4)

        def prepare():
            if host is None:
                from practice import LocalRoom

                self.room = LocalRoom(rounds=rounds, players=bots + 1, log=self.log)
                try:
                    self.room.start()
                except (OSError, RuntimeError) as exc:
                    self.home()
                    messagebox.showerror("খেলা শুরু করা যায়নি", str(exc), parent=self.root)
                    return
            self.menu.loading("বোর্ড ও খেলোয়াড় প্রস্তুত হচ্ছে…", 0.85)
            self.root.after(170, enter)

        def enter():
            address = ("127.0.0.1", self.room.port) if self.room else (host, port)
            self.menu.frame.destroy()
            self.game = GameWindow(
                self.root,
                name,
                *address,
                verbose=self.args.verbose,
                password=password,
                spectate=spectate,
                mute=not self.prefs["effects"],
                on_back=self.lan,
                log=self.log,
                practice_room=self.room,
                camera=self.prefs["camera"],
                app=self,
                atlas=self.atlas,
            )
            self.busy = False
            self.score()

        self.root.after(100, prepare)

    def exit(self):
        self.music.stop()
        self.disconnect()
        self.root.destroy()


def main(argv=None):
    ap = argparse.ArgumentParser(description="ধনী হবার মজার খেলা - GUI client")
    ap.add_argument("--demo", action="store_true", help="play a local match against two bots")
    ap.add_argument("--host", default="", help="server IP address (with --name: skip the connect window)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--name", default="", help="your player name")
    ap.add_argument("--password", default="", help="room password, if the server has one")
    ap.add_argument("--spectate", action="store_true", help="watch the game as a spectator (chat only)")
    ap.add_argument("--mute", action="store_true", help="start with sounds switched off")
    ap.add_argument("--discovery-port", type=int, default=DISCOVERY_PORT, help="UDP port for LAN discovery")
    ap.add_argument("-v", "--verbose", action="store_true", help="also log heartbeats and ACK timings")
    setup_console_utf8()  # '--help > file' must not crash on the Bangla text
    args = ap.parse_args(argv)
    if not (1 <= args.port <= 65535 and 1 <= args.discovery_port <= 65535):
        ap.error("TCP and discovery ports must be in 1..65535")
    log = make_logger("CLIENT", verbose=args.verbose, logfile_tag=f"gui-{os.getpid()}")
    log.info(f"GUI ready | protocol v{PROTOCOL_VERSION} | discovery UDP {args.discovery_port}")
    native_display()
    root = tk.Tk()
    app = Application(root, args, log)
    try:
        root.mainloop()
    finally:
        app.music.stop()
        app.disconnect()


if __name__ == "__main__":
    main()
