"""bdpack simgesi üretir: koyu zemin + disk halkası + parite noktaları."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
OUT = Path(__file__).resolve().parent / "assets"


def rounded(draw: ImageDraw.ImageDraw, box, radius: int, fill) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def make(size: int = S) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # zemin: dikey degrade
    bg = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bg)
    for y in range(size):
        t = y / (size - 1)
        r = int(16 + (27 - 16) * t)
        g = int(24 + (43 - 24) * t)
        b = int(38 + (69 - 38) * t)
        bd.line([(0, y), (size, y)], fill=(r, g, b, 255))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1],
                                           radius=int(size * 0.22), fill=255)
    img.paste(bg, (0, 0), mask)
    d = ImageDraw.Draw(img)

    # disk halkası
    cx = cy = size / 2
    r_out = size * 0.315
    w_ring = size * 0.075
    d.ellipse([cx - r_out, cy - r_out, cx + r_out, cy + r_out],
              outline=(63, 131, 240, 255), width=int(w_ring))
    # iç halka (göbek deliği)
    r_in = size * 0.085
    d.ellipse([cx - r_in, cy - r_in, cx + r_in, cy + r_in],
              outline=(157, 185, 232, 255), width=int(size * 0.028))

    # parite noktaları (alt yay)
    import math
    n = 5
    rp = size * 0.035
    for i in range(n):
        ang = math.radians(200 + i * 35)
        x = cx + math.cos(ang) * (r_out + size * 0.115)
        y = cy - math.sin(ang) * (r_out + size * 0.115)
        color = (47, 158, 107, 255) if i % 2 == 0 else (200, 138, 18, 255)
        d.ellipse([x - rp, y - rp, x + rp, y + rp], fill=color)

    return img


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    big = make(S)
    big.save(OUT / "bdpack-1024.png")
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    big.save(OUT / "bdpack.ico", sizes=sizes)
    for s in (256, 64, 32, 16):
        big.resize((s, s), Image.LANCZOS).save(OUT / f"bdpack-{s}.png")
    print("yazıldı:", OUT / "bdpack.ico")


if __name__ == "__main__":
    main()
