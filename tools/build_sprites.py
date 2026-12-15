"""Bake the game's vector motifs into antialiased sprite sheets. Build only: Pillow."""
import io
import json
import math
import zipfile
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageColor
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import gui_art as art

AA = 5
SIZES = (10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 32, 36, 40, 44, 48, 52, 56, 60, 64, 68, 72)


class Surface:
    """The three primitives used by gui_art's motif pen."""
    def __init__(self, image):
        self.draw = ImageDraw.Draw(image)

    def create_line(self, pts, fill, width, **kw):
        self.draw.line(pts, fill=fill, width=round(width), joint="curve")
        r = width / 2
        for x, y in [pts[:2], pts[-2:]]:
            self.draw.ellipse((x-r, y-r, x+r, y+r), fill=fill)

    def create_polygon(self, pts, fill, width, outline, **kw):
        self.draw.polygon(pts, fill=fill or None, outline=outline, width=round(width))

    def create_oval(self, *xy, fill, width=1, outline="", **kw):
        self.draw.ellipse(xy, fill=fill or None, outline=outline or None, width=round(width))


def player_sprite(key, size):
    """Solid silhouettes at every display size, including the small board markers."""
    idx = int(key[-1])
    muted, active = key.startswith("dim"), key.startswith("active")
    scale = 10
    side = (size+12)*scale
    image = Image.new("RGBA", (side, side))
    d = ImageDraw.Draw(image)
    m, r = (side-1)/2, size*scale/2
    color = ImageColor.getrgb(art.token_color(idx))
    if muted:
        color = tuple(round(x*.48 + y*.52) for x,y in zip(color, (33,56,65)))
    ink = "#c3d4d7" if muted else "#fffdf3" if idx in (0,1,2,4) else "#092839"
    rim = "#fbe6a4" if active else "#8097a0" if muted else "#fff6df"
    def disc(radius, fill, dy=0):
        d.ellipse((m-radius,m-radius+dy,m+radius,m+radius+dy), fill)
    disc(r+.35*scale, "#0b2230", 1.25*scale)
    disc(r, "#eb9c2c" if active else rim)
    border = max(1.05*scale, r*.078)
    if active:
        disc(r-.55*scale, "#ffed92")
        border += scale*.68
    inner = r-border
    disc(inner, color)
    # The 100-unit drawing grid is inset within the enamel face.
    unit = inner*.0166
    def xy(x, y):
        return (round(m+(x-50)*unit), round(m+(y-50)*unit))
    def circle(x,y,a,b=None,fill=ink):
        b = b or a
        d.ellipse((*xy(x-a,y-b),*xy(x+a,y+b)),fill)
    def poly(points,fill=ink):
        d.polygon([xy(*pt) for pt in points],fill)
    def stroke(points,width,fill=ink):
        d.line([xy(*pt) for pt in points],fill,width=round(unit*width),joint="curve")
    def petal(x,y,a,b,angle):
        c,s = math.cos(angle),math.sin(angle)
        return [(x+c*a*math.cos(t)-s*b*math.sin(t), y+s*a*math.cos(t)+c*b*math.sin(t))
                for t in (i*math.pi/24 for i in range(48))]
    if idx == 0:  # sailboat
        poly([(8,66),(92,66),(77,82),(25,82)])
        poly([(46,10),(46,59),(13,59)])
        poly([(53,20),(84,59),(53,59)])
    elif idx == 1:  # cycle rickshaw
        for x,a in [(29,17),(77,13)]:
            circle(x,66,a)
            circle(x,66,a-8,fill=color)
        stroke([(34,60),(56,60),(69,35),(78,65)],8)
        stroke([(59,33),(76,33)],8)
        poly([(10,23),(30,13),(46,17),(54,25),(37,27),(34,44),(22,44)])
        stroke([(21,42),(49,42)],7)
    elif idx == 2:  # tiger
        for x in (23,77):
            circle(x,28,14)
        circle(50,51,39,35)
        for x,y in [(34,18),(50,15),(66,18)]:
            poly([(x-6,y),(x+6,y),(x,y+21)],color)
        for x in (34,66):
            circle(x,48,5,6,color)
        poly([(41,59),(59,59),(50,70)],color)
        if size >= 32:
            for x,k in ((9,1),(91,-1)):
                poly([(x,50),(x+17*k,56),(x,59)],color)
                poly([(x,62),(x+18*k,66),(x,71)],color)
    elif idx == 3:  # hilsa
        poly([(5,27),(35,50),(5,73)])
        poly([(18,50),(37,31),(57,26),(76,31),(97,50),(76,69),(57,74),(37,69)])
        circle(74,46,5,fill=color)
        if size >= 32:
            stroke([(62,33),(56,43),(56,57),(62,67)],5,color)
    elif idx == 4:  # water lily
        for x,angle in ((28,-.70),(72,.70),(50,0)):
            poly(petal(x,42 if x != 50 else 34,12,26,angle))
        poly([(7,58),(50,72),(93,58),(71,80),(29,80)])
    else:  # jackfruit with a leaf
        circle(47,59,30,35)
        poly([(40,34),(40,9),(48,9),(52,34)])
        poly(petal(66,20,20,8,-.46))
        for x,y in [(36,49),(56,44),(45,68),(61,65),(32,73)]:
            if size >= 32 or x in (36,56,45):
                circle(x,y,4,fill=color)
    return image.resize((size+12,size+12), Image.Resampling.LANCZOS)


def sprite(key, size):
    if key.startswith(("coin","dim","active")):
        return player_sprite(key,size)
    edge = (size+12)*AA
    image = Image.new("RGBA", (edge, edge))
    surface = Surface(image)
    d, m, r = surface.draw, edge/2, size*AA/2
    if key.startswith("die"):
        v = int(key[-1])
        for depth, shade in [(5, "#032028"), (3,"#beaa81"), (1,"#e1d4b4"), (0,"#fff8e8")]:
            dy = AA*depth
            d.rounded_rectangle((m-r,m-r+dy,m+r,m+r+dy), r*.42, fill=shade)
        d.rounded_rectangle((m-r+3,m-r+3,m+r-3,m+r-3), r*.4, outline="#ffffff", width=AA)
        for x, y in art._PIPS[v]:
            x, y = m+x*r*.51, m+y*r*.51
            p = r*(.23 if v == 1 else .16)
            d.ellipse((x-p,y-p,x+p,y+p), fill="#cb443f" if v==1 else "#102e37")
    else:
        pen = art._Pen(surface,m,m,2*r,art.THEME["ink"],max(AA*1.15,r*.14),())
        pen.detail = size >= 30
        art._MOTIFS[key](pen)
    return image.resize((size+12, size+12), Image.Resampling.LANCZOS)


def main():
    data = json.loads((ROOT/"data/game_data.json").read_text(encoding="utf-8"))
    keys = sorted({t["motif"] for t in data["tiles"] if t.get("motif")})
    keys += [f"die{i}" for i in range(1,7)]
    # Tk builds a region for every transparent run. A large sparse atlas is very
    # slow on Windows. Load just the sprites required at the active DPI.
    with zipfile.ZipFile(ROOT / "assets/pieces.zip","w") as pack:
        for prefix, stop in [("coin",60), ("dim",48), ("active",42)]:
            for size in range(14,stop+1,2):
                for i in range(6):
                    key = f"{prefix}{i}"
                    buf = io.BytesIO()
                    player_sprite(key,size).save(buf, "PNG")
                    pack.writestr(f"{key}/{size}.png", buf.getvalue())
        for size in SIZES:
            for key in keys:
                if key.startswith("die") and size < 28:
                    continue
                if size > 28 and not key.startswith("die") and key not in ("tea_cup","bars","sun_rickshaw","whistle"):
                    continue
                buf = io.BytesIO()
                sprite(key, size).save(buf, "PNG")
                pack.writestr(f"{key}/{size}.png", buf.getvalue())
    sprite("coin0", 72).save(ROOT/"assets/game.ico",sizes=[(16,16),(32,32),(48,48),(64,64)])


if __name__ == "__main__":
    main()
