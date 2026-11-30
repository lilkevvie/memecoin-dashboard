# Generates the PWA icons into web/icons (run with tools-venv/bin/python make_icons.py)
from PIL import Image, ImageDraw, ImageFilter
import os
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "icons")
os.makedirs(OUT, exist_ok=True)
def draw(size, maskable=False, rounded=True):
    S = size * 4
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bg = Image.new("RGBA", (S, S))
    g = ImageDraw.Draw(bg)
    for y in range(S):  # vertical gradient
        t = y / S
        g.line([(0, y), (S, y)], fill=(int(16 + 6 * t), int(24 - 8 * t), int(38 - 12 * t), 255))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=0 if (maskable or not rounded) else int(S * 0.22), fill=255)
    img.paste(bg, (0, 0), mask)
    pad = 0.24 if maskable else 0.17
    x0, x1, y0, y1 = S * pad, S * (1 - pad), S * (pad + 0.06), S * (1 - pad - 0.04)
    pts = [(0, .78), (.2, .62), (.36, .70), (.56, .40), (.70, .50), (1, .08)]
    P = [(x0 + (x1 - x0) * a, y0 + (y1 - y0) * b) for a, b in pts]
    # glow
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(glow).line(P, fill=(34, 211, 154, 170), width=int(S * 0.075), joint="curve")
    glow = glow.filter(ImageFilter.GaussianBlur(S * 0.035))
    img.alpha_composite(glow)
    d = ImageDraw.Draw(img)
    # area under line
    area = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(area).polygon(P + [(x1, y1), (x0, y1)], fill=(34, 211, 154, 40))
    img.alpha_composite(area)
    d.line(P, fill=(34, 211, 154, 255), width=int(S * 0.05), joint="curve")
    r = S * 0.05
    for (x, y) in P[:1]:
        d.ellipse([x - r * .6, y - r * .6, x + r * .6, y + r * .6], fill=(34, 211, 154, 255))
    # target dot (the $1k goal)
    tx, ty = P[-1]
    d.ellipse([tx - r * 1.25, ty - r * 1.25, tx + r * 1.25, ty + r * 1.25], fill=(255, 181, 71, 255))
    d.ellipse([tx - r * .55, ty - r * .55, tx + r * .55, ty + r * .55], fill=(16, 24, 38, 255))
    return img.resize((size, size), Image.LANCZOS)
draw(192).save(f"{OUT}/icon-192.png")
draw(512).save(f"{OUT}/icon-512.png")
draw(512, maskable=True).save(f"{OUT}/maskable-512.png")
draw(180, rounded=False).convert("RGB").save(f"{OUT}/apple-touch-icon.png")
draw(32).save(f"{OUT}/favicon-32.png")
print("icons written to", OUT)
