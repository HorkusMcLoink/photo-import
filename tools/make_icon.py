#!/usr/bin/env python3
"""Regenerates src/AppIcon.icns (a white "P" + "i" with an amber lens dot on a blue tile).
Needs Pillow:  pip3 install pillow"""
import io, os, struct
from PIL import Image, ImageDraw, ImageFilter

S = 2048
k = S / 1024
sc = lambda v: int(v * k)

img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
grad = Image.new("RGBA", (S, S))
top, bot = (70, 140, 235), (18, 48, 110)
gp = grad.load()
for y in range(S):
    t = y / (S - 1)
    c = tuple(int(top[i] * (1 - t) + bot[i] * t) for i in range(3)) + (255,)
    for x in range(S):
        gp[x, y] = c
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle([sc(100), sc(100), sc(924), sc(924)], radius=sc(185), fill=255)
shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(shadow).rounded_rectangle([sc(100), sc(116), sc(924), sc(940)], radius=sc(185), fill=(0, 0, 0, 90))
img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(sc(14))))
img.paste(grad, (0, 0), mask)

lm = Image.new("L", (S, S), 0)
d = ImageDraw.Draw(lm)
dx = -30
def R(x0, y0, x1, y1, r):
    d.rounded_rectangle([sc(x0 + dx), sc(y0), sc(x1 + dx), sc(y1)], radius=sc(r), fill=255)
R(290, 280, 395, 760, 24)                                   # P stem
d.ellipse([sc(300 + dx), sc(280), sc(650 + dx), sc(620)], fill=255)   # P bowl
d.ellipse([sc(395 + dx), sc(375), sc(555 + dx), sc(525)], fill=0)
R(290, 280, 395, 760, 24)
R(715, 430, 815, 760, 24)                                   # i stem
img.paste(Image.new("RGBA", (S, S), (255, 255, 255, 255)), (0, 0), lm)
d2 = ImageDraw.Draw(img)
cx, cy, r = sc(765 + dx), sc(335), sc(62)                   # i dot = camera lens
d2.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 176, 46, 255))
d2.ellipse([cx - r // 2, cy - r // 2, cx + r // 2, cy + r // 2], fill=(255, 214, 120, 255))

icon = img.resize((1024, 1024), Image.LANCZOS)
def png(sz):
    b = io.BytesIO(); icon.resize((sz, sz), Image.LANCZOS).save(b, "PNG"); return b.getvalue()
entries = [("icp4", 16), ("icp5", 32), ("icp6", 64), ("ic07", 128), ("ic08", 256), ("ic09", 512),
           ("ic10", 1024), ("ic11", 32), ("ic12", 64), ("ic13", 256), ("ic14", 512)]
body = b""
for t, sz in entries:
    data = png(sz)
    body += t.encode() + struct.pack(">I", len(data) + 8) + data
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "AppIcon.icns")
with open(out, "wb") as f:
    f.write(b"icns" + struct.pack(">I", len(body) + 8) + body)
print("wrote", os.path.normpath(out))
