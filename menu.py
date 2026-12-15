"""Bangla home screen, game setup and local presentation preferences."""

import json
import tkinter as tk
from tkinter import ttk

import gui_art as art
from common import APP_DIR, ROOT, bn_digits

DEFAULTS = {"music": True, "effects": True, "camera": True, "tutorial": True}
PREFS = APP_DIR / "preferences.json"
BG, TEAL, FG, DIM, GOLD = "#082129", "#133741", "#fff5db", "#a7c6c4", "#ffc45a"


def read_settings(path=PREFS):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raw = {}
    return {
        key: raw[key] if isinstance(raw, dict) and type(raw.get(key)) is bool else default
        for key, default in DEFAULTS.items()
    }


def save_settings(settings, path=PREFS):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: bool(settings[k]) for k in DEFAULTS}, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


class Menu:
    def __init__(self, root, app):
        self.root, self.app = root, app
        self.ff = art.load_fonts(root)
        root.title("ধনী হবার মজার খেলা")
        root.configure(bg=BG)
        root.minsize(1, 1)
        root.resizable(False, False)
        width, height = 1080, 620
        x = max(0, (root.winfo_screenwidth() - width) // 2)
        y = max(0, (root.winfo_screenheight() - height - 70) // 2)
        root.geometry(f"{width}x{height}+{x}+{y}")
        frame = self.frame = tk.Frame(root, bg=BG)
        frame.pack(fill="both", expand=True)
        hero = self.hero = tk.Canvas(frame, width=610, height=620, highlightthickness=0, bg=BG)
        hero.pack(side="left", fill="y")
        self.scene = tk.PhotoImage(master=root, file=str(ROOT / "assets" / "padma-630.png"))
        hero.create_image(305, 310, image=self.scene)
        for off, color in [(12, "#ba8b46"), (16, "#6e693a")]:
            hero.create_rectangle(off, off, 610 - off, 620 - off, outline=color)
        for x, sx in ((12, 1), (598, -1)):
            for y, sy in ((12, 1), (608, -1)):
                hero.create_line(x, y + sy * 42, x + sx * 42, y, fill=GOLD, width=2)
                hero.create_oval(
                    x + sx * 8 - 3, y + sy * 8 - 3, x + sx * 8 + 3, y + sy * 8 + 3, fill=GOLD, outline=""
                )
        for s in (-1, 1):
            hero.create_line(305 + s * 25, 64, 305 + s * 107, 64, fill=GOLD)
            hero.create_polygon(305 + s * 12, 64, 305, 57, 305 - s * 12, 64, 305, 71, fill=GOLD)
        for title, y, colour in [("ধনী হবার", 137, FG), ("মজার খেলা", 214, GOLD)]:
            for dy, c in ((5, "#091b22"), (2, "#80461e"), (0, colour)):
                hero.create_text(305, y + dy, text=title, fill=c, font=self.ff.display(52))
        hero.create_text(
            305, 286, text="সিলেট   •   ময়মনসিংহ   •   চট্টগ্রাম   •   ঢাকা", font=self.ff.ui(14, True), fill=FG
        )
        self.right = tk.Frame(frame, bg=BG, width=470, height=620)
        self.right.pack(side="right", fill="both", expand=True)
        self.name = tk.StringVar(root, app.defaults.get("name") or "অতিথি")
        self.bots, self.rounds = 2, 10

    def page(self, title, subtitle, back=True):
        for child in self.right.winfo_children():
            child.destroy()
        self.root.unbind("<Return>")
        self.root.unbind("<Escape>")
        self.panel = tk.Frame(self.right, bg=BG)
        self.panel.place(relx=0.5, rely=0.5, anchor="center", width=368)
        if back:
            self.button("‹   মূল মেনু", self.home, small=True)
            self.root.bind("<Escape>", lambda e: self.home())
        self.label(title, 24, FG, display=True, pad=4)
        self.label(subtitle, 12, DIM, pad=3)
        tk.Frame(self.panel, bg="#315058", height=1).pack(fill="x", pady=14)

    def label(self, text, size, fg, display=False, pad=2):
        font = self.ff.display(size) if display else self.ff.ui(size)
        item = tk.Label(
            self.panel, bg=BG, fg=fg, text=text, font=font, anchor="w", justify="left", wraplength=364
        )
        item.pack(fill="x", pady=pad)
        return item

    def button(self, text, command, primary=False, small=False, icon=None):
        color = GOLD if primary else BG if small else TEAL
        hover = "#ffda84" if primary else "#22505a"
        fg = BG if primary else DIM if small else FG
        b = tk.Button(
            self.panel,
            text=text,
            command=command,
            bg=color,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            padx=4 if small else 18,
            pady=5 if small else 8,
            font=self.ff.ui(12 if small else 15, True),
            anchor="w",
            cursor="hand2",
            relief="flat",
            bd=0,
            highlightthickness=0,
        )
        if icon is not None:
            b.config(image=self.app.atlas.get(icon, 38), compound="left", text="    " + text)
        b.pack(fill="x", pady=5)
        b.bind("<Enter>", lambda e: b.configure(bg=hover))
        b.bind("<Leave>", lambda e: b.configure(bg=color))
        b.bind("<FocusIn>", lambda e: b.configure(bg=hover))
        b.bind("<FocusOut>", lambda e: b.configure(bg=color))
        b.bind("<Return>", lambda e: (b.invoke(), "break")[-1])
        return b

    def loading(self, status, progress):
        self.page("খেলা সাজানো হচ্ছে", status, False)
        cv = tk.Canvas(self.panel, width=368, height=56, bg=BG, highlightthickness=0)
        cv.pack()
        cv.create_rectangle(0, 35, 368, 40, fill=TEAL, outline="")
        cv.create_rectangle(0, 35, 368 * progress, 40, fill=GOLD, outline="")
        if self.app.atlas:
            cv.create_image(min(348, 368 * progress), 17, image=self.app.atlas.get(0, 38))

    def home(self):
        self.page("খেলুন", "২–৬ জন খেলোয়াড়   ·   একা বা বন্ধুদের সঙ্গে", False)
        self.button("নতুন খেলা", self.setup, True, icon=7)
        self.button("LAN-এ যোগ দিন", self.app.lan, icon=1)
        self.button("সেটিংস", self.settings, icon=12)
        self.button("খেলার নিয়ম", self.app.rules, icon=6)
        self.button("বন্ধ করুন", self.app.exit, small=True)
        self.root.bind("<Return>", lambda e: self.setup())

    def choices(self, caption, field, options):
        self.label(caption, 12, DIM, pad=4)
        row = tk.Frame(self.panel, bg=BG)
        row.pack(fill="x", pady=(0, 9))
        buttons = {}

        def choose(value):
            setattr(self, field, value)
            for v, btn in buttons.items():
                selected = v == value
                btn.configure(fg=BG if selected else FG, bg=GOLD if selected else TEAL)

        for value in options:
            button = tk.Button(
                row,
                text=bn_digits(value) if value else "সীমাহীন",
                relief="flat",
                bd=0,
                pady=5,
                font=self.ff.ui(14, True),
                cursor="hand2",
                activebackground=GOLD,
                command=lambda v=value: choose(v),
            )
            button.pack(side="left", fill="x", expand=True, padx=2)
            buttons[value] = button
        choose(getattr(self, field))

    def setup(self):
        self.page("নতুন খেলা", "এই কম্পিউটারে বটের সঙ্গে খেলুন")
        self.label("আপনার নাম", 12, DIM)
        entry = ttk.Entry(self.panel, textvariable=self.name, font=self.ff.ui(14))
        entry.pack(fill="x", ipady=4, pady=(0, 8))
        entry.focus_set()
        entry.selection_range(0, "end")
        self.choices("প্রতিপক্ষের সংখ্যা", "bots", range(1, 6))
        self.choices("রাউন্ড", "rounds", (5, 10, 20, 0))
        self.button("খেলা শুরু করুন   ›", self.play, True)
        self.error = self.label("", 11, "#ff9588")
        self.root.bind("<Return>", lambda e: self.play())

    def play(self):
        name = " ".join(self.name.get().split())
        if not name or len(name) > 16:
            self.error.config(text="১ থেকে ১৬ অক্ষরের একটি নাম দিন")
            return
        self.app.start(name, None, 0, None, False, self.bots, self.rounds)

    def settings(self):
        self.page("সেটিংস", "এই কম্পিউটারে আপনার পছন্দ সংরক্ষণ করা হবে।")
        for key, caption in (
            ("music", "আবহসংগীত"),
            ("effects", "খেলার শব্দ"),
            ("camera", "পাশা ও গুটির ক্লোজ-আপ"),
            ("tutorial", "শুরুতে নিয়ম দেখান"),
        ):
            value = self.app.prefs[key]

            def toggle(k=key):
                self.app.change(k, not self.app.prefs[k])
                self.settings()

            self.button(("✓    " if value else "–    ") + caption, toggle, primary=value)
        self.label(self.app.warning or "কম্পিউটারের শব্দ বন্ধ থাকলে সংগীত শোনা যাবে না।", 11, DIM, pad=8)
        self.button("মূল মেনুতে ফিরুন", self.home, small=True)
