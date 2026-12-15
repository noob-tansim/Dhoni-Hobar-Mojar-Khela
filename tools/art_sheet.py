"""
tools/art_sheet.py - render every piece of gui_art.py on review sheets (dev only).

Opens a borderless, topmost Tk window, draws one sheet per page, grabs it with
Pillow's ImageGrab and saves a PNG, then closes. Pillow is a development-only
dependency used here and nowhere at runtime.

  page 1  all 33 tile motifs + 6 token silhouettes, at 72/32/18 px, ink on paper
          and gold on felt
  page 2  deed cards (one property per group, a rail, a utility, info cards,
          mortgaged backs, a built-up deed), both card backs, card faces
  page 3  token coins, houses and hotel, dice 1-6, the 7 banknotes, typography

    python tools/art_sheet.py                       # all pages -> build/art/sheet.png, sheet_2.png, sheet_3.png
    python tools/art_sheet.py --page 2 --out x.png  # one page
    python tools/art_sheet.py --no-dpi              # keep Windows' bitmap scaling

The window is made DPI-aware by default so the PNG is pixel-exact. The grab
rectangle is still multiplied by  grab_width / winfo_screenwidth()  so it is also
correct when the process is not DPI-aware (125 % scaling gives 1.25).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import gui_art as A  # noqa: E402

DEFAULT_OUT = os.path.join(ROOT, "build", "art", "sheet.png")
T = A.THEME


def _data():
    with open(os.path.join(ROOT, "data", "game_data.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _title(c, fonts, x, y, text):
    c.create_text(x, y, text=text, anchor="w", font=fonts.ui(-15, True), fill=T["text_hi"])


def page_motifs(c, fonts, data, W, H):
    _title(c, fonts, 16, 20, "Motifs: 72 / 32 / 18 px, ink on paper and gold on felt")
    keys = list(A.MOTIF_KEYS) + ["token:%d" % i for i in range(6)]
    cols, cw, ch = 6, 308, 124
    for i, key in enumerate(keys):
        col, row = i % cols, i // cols
        x, y = 12 + col * cw, 42 + row * ch
        c.create_rectangle(x, y, x + 164, y + 100, fill=T["paper"], outline=T["paper_edge"])
        A.draw_motif(c, key, x + 46, y + 50, 72, T["ink"])
        A.draw_motif(c, key, x + 112, y + 38, 32, T["ink"])
        A.draw_motif(c, key, x + 146, y + 38, 18, T["ink"])
        c.create_rectangle(x + 164, y, x + 298, y + 100, fill=T["felt"], outline=T["felt_dark"])
        A.draw_motif(c, key, x + 210, y + 50, 72, T["gold"])
        A.draw_motif(c, key, x + 274, y + 38, 32, T["gold"])
        c.create_text(x + 112, y + 80, text=key, font=fonts.ui(-11), fill=T["ink"])
        c.create_text(x + 274, y + 80, text="", font=fonts.ui(-11), fill=T["gold"])


def page_cards(c, fonts, data, W, H):
    tiles, groups, rules = data["tiles"], data["groups"], data["rules"]
    _title(c, fonts, 16, 20, "Deed cards (one per group, rail, utility) and chance / community cards")
    first = {}
    for t in tiles:
        if t["type"] == "property" and t["group"] not in first:
            first[t["group"]] = t
    row1 = list(first.values()) + [tiles[35], tiles[28]]
    w = 170
    for i, t in enumerate(row1):
        A.draw_deed_card(c, t, groups, 14 + i * 184, 42, w, fonts, rules=rules)
    y2 = 42 + round(w * A.DEED_RATIO) + 22
    A.draw_deed_card(c, tiles[26], groups, 14, y2, w, fonts, mortgaged=True, rules=rules)
    A.draw_deed_card(c, tiles[5], groups, 14 + 184, y2, w, fonts, mortgaged=True, rules=rules)
    A.draw_deed_card(c, tiles[39], groups, 14 + 2 * 184, y2, w, fonts, houses=3,
                     owner_name="রহিম", rules=rules)
    A.draw_deed_card(c, tiles[4], groups, 14 + 3 * 184, y2, w, fonts, rules=rules)
    A.draw_deed_card(c, tiles[0], groups, 14 + 4 * 184, y2, w, fonts, rules=rules)
    cx0 = 14 + 5 * 184 + 10
    cw, chh = 158, 226
    A.draw_card_back(c, "chance", cx0, y2, cw, chh, fonts)
    A.draw_card_back(c, "community", cx0 + 172, y2, cw, chh, fonts)
    A.draw_card_face(c, "chance", data["cards"]["chance"][14], cx0 + 344, y2, cw, chh, fonts)
    A.draw_card_face(c, "community", data["cards"]["community"][1], cx0 + 516, y2, cw, chh, fonts)
    y3 = y2 + round(w * A.DEED_RATIO) + 22
    faces = [("chance", data["cards"]["chance"][10]), ("chance", data["cards"]["chance"][3]),
             ("community", data["cards"]["community"][6]), ("chance", data["cards"]["chance"][7])]
    for i, (deck, card) in enumerate(faces):
        A.draw_card_face(c, deck, card, 14 + i * 214, y3, 200, 140, fonts)
    A.draw_stamp(c, "বন্ধক", 14 + 4 * 214 + 80, y3 + 70, 60, 16, T["danger"], fonts)
    A.draw_deed_card(c, tiles[9], groups, 14 + 4 * 214 + 180, y3, 120, fonts, rules=rules)
    A.draw_deed_card(c, tiles[37], groups, 14 + 4 * 214 + 320, y3, 230, fonts, rules=rules)


def page_pieces(c, fonts, data, W, H):
    _title(c, fonts, 16, 20, "Tokens, houses, dice, banknotes, typography")
    # tokens on paper and felt
    c.create_rectangle(12, 40, 452, 190, fill=T["paper"], outline=T["paper_edge"])
    c.create_rectangle(452, 40, 892, 190, fill=T["felt"], outline=T["felt_dark"])
    for i in range(6):
        A.draw_token(c, i, 50 + i * 68, 84, 26)
        A.draw_token(c, i, 50 + i * 68, 152, 14)
        A.draw_token(c, i, 490 + i * 68, 84, 26)
        A.draw_token(c, i, 490 + i * 68, 152, 14)
    # houses and hotels on a few band colours
    x = 910
    for gi, g in enumerate(("brown", "sky", "yellow", "navy")):
        col = A.group_color(g, data["groups"])
        c.create_rectangle(x + gi * 120, 40, x + gi * 120 + 112, 88, fill=col, outline="")
        for k in range(4):
            A.draw_house(c, x + gi * 120 + 6 + k * 26, 52, 22)
        c.create_rectangle(x + gi * 120, 100, x + gi * 120 + 112, 190, fill=col, outline="")
        A.draw_hotel(c, x + gi * 120 + 8, 108, 30)
        A.draw_hotel(c, x + gi * 120 + 60, 116, 18)
        for k in range(4):
            A.draw_house(c, x + gi * 120 + 8 + k * 18, 160, 14)
    # dice on felt
    c.create_rectangle(12, 206, 600, 320, fill=T["felt"], outline=T["felt_dark"])
    for v in range(1, 7):
        A.draw_dice(c, 60 + (v - 1) * 92, 256, 58, v)
    for v in range(1, 7):
        A.draw_dice(c, 640 + (v - 1) * 40, 256, 26, v)
    # banknotes
    notes = [1, 5, 10, 20, 50, 100, 500]
    for i, v in enumerate(notes):
        A.draw_banknote(c, v, 14 + (i % 4) * 262, 340 + (i // 4) * 126, 246, fonts)
    for i, v in enumerate(notes):
        A.draw_banknote(c, v, 1080 + i * 100, 340, 90, fonts)
    # typography specimen on night and on paper
    ty = 610
    c.create_text(16, ty, text="ধনী হবার মজার খেলা", anchor="nw", font=fonts.display(-44),
                  fill=T["gold"])
    c.create_text(16, ty + 64, text="লালদীঘির ময়দান · কেওয়াটখালী · ব্রাহ্মণবাড়িয়ার ছানামুখী",
                  anchor="nw", font=fonts.display(-24), fill=T["text_hi"])
    c.create_text(16, ty + 104, text="আপনার পালা — ছক্কা চালুন  ·  কিনবেন?  ·  নিলাম শুরু!",
                  anchor="nw", font=fonts.ui(-18, True), fill=T["text_hi"])
    c.create_text(16, ty + 134, text="ছোট লেখা: ভাড়া ৳২৬ · এক বাড়ি ৳১৩০ · হোটেল ৳১,১৫০",
                  anchor="nw", font=fonts.ui(-13), fill=T["text_lo"])
    samples = [0, 5, 1500, 150000, 12345678, -50]
    c.create_text(16, ty + 164, text="   ".join(A.taka_bn(v) for v in samples), anchor="nw",
                  font=fonts.ui(-20, True), fill=T["gold"])
    c.create_text(16, ty + 198, text="display=%s   ui=%s" % (fonts.display_family, fonts.ui_family),
                  anchor="nw", font=fonts.ui(-12), fill=T["text_lo"])
    c.create_rectangle(900, ty - 6, 1860, ty + 220, fill=T["paper"], outline=T["paper_edge"])
    c.create_text(920, ty + 6, text="জব্বারের বলীখেলা", anchor="nw", font=fonts.display(-34),
                  fill=T["ink"])
    c.create_text(920, ty + 60, text="চট্টগ্রামের লালদীঘির ময়দানে ১৯০৯ সাল থেকে চলে আসা ঐতিহ্য।",
                  anchor="nw", font=fonts.display(-20), fill=T["ink"])
    c.create_text(920, ty + 100, text="মূল্য ৳২৬০ · বন্ধক মূল্য ৳১৩০ · বাড়ি প্রতি ৳১৫০",
                  anchor="nw", font=fonts.ui(-16), fill=T["ink"])
    for i, k in enumerate(("ink", "paper_edge", "felt", "felt_dark", "night", "panel", "panel_hi",
                           "text_hi", "text_lo", "gold", "gold_hi", "danger", "gain")):
        c.create_rectangle(920 + i * 70, ty + 140, 980 + i * 70, ty + 176, fill=T[k],
                           outline=T["paper_edge"])
        c.create_text(950 + i * 70, ty + 190, text=k, font=fonts.ui(-10), fill=T["ink"])


PAGES = {1: page_motifs, 2: page_cards, 3: page_pieces}


def _out_name(base, page, single):
    if single or page == 1:
        return base
    stem, ext = os.path.splitext(base)
    return "%s_%d%s" % (stem, page, ext or ".png")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--page", default="all", help="1, 2, 3 or all")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--no-dpi", action="store_true")
    args = ap.parse_args(argv)
    if sys.platform == "win32" and not args.no_dpi:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    import tkinter as tk
    from PIL import ImageGrab

    pages = sorted(PAGES) if args.page == "all" else [int(args.page)]
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    fonts = A.load_fonts(root)
    data = _data()
    W = min(root.winfo_screenwidth() - 16, 1880)
    H = min(root.winfo_screenheight() - 60, 1000)
    root.geometry("%dx%d+0+0" % (W, H))
    c = tk.Canvas(root, width=W, height=H, bg=T["night"], highlightthickness=0)
    c.pack()
    saved = []
    for page in pages:
        c.delete("all")
        t0 = time.perf_counter()
        PAGES[page](c, fonts, data, W, H)
        ms = (time.perf_counter() - t0) * 1000
        root.update()
        root.after(350)
        root.update()
        full = ImageGrab.grab()
        f = full.size[0] / root.winfo_screenwidth()
        x, y = root.winfo_rootx(), root.winfo_rooty()
        box = (int(x * f), int(y * f), int((x + W) * f), int((y + H) * f))
        out = _out_name(args.out, page, len(pages) == 1)
        full.crop(box).save(out)
        saved.append(out)
        print("page %d: %d items, drawn in %.1f ms -> %s" % (page, len(c.find_all()), ms, out))
    root.destroy()
    return saved


if __name__ == "__main__":
    main()
