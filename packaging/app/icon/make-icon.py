"""Draw the NspireAI app icon from exact geometry and build NspireAI.ico.

The design comes from nspireai-icon-master.png and
nspireai-icon-small.png in this folder; this script redraws it as clean
shapes, so every size is crisp and the colors are exact:
  - master (40 px and up): calculator with a speech bubble and a 4 x 3 keypad
  - small (32 px and down): bigger calculator, bigger bubble, 2 x 3 keys
Each size is rendered on its own at 8x and reduced, not scaled from 1024.

  python make-icon.py            writes icon-1024.png, icon-small-1024.png,
                                 NspireAI.ico and preview.png next to this file
"""
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
TILE_TOP, TILE_BOTTOM = (0x11, 0x76, 0x7B), (0x0E, 0x6E, 0x73)
BODY, SCREEN, BUBBLE, KEY, DOT = "#F5F7F7", "#0A3F43", "#2BC4B6", "#C9D6D6", "#F5F7F7"

# Geometry on a 1024 canvas: (x0, y0, x1, y1, radius).
TILE = (80, 80, 944, 944, 190)
# Small sizes use more of the canvas (like Windows' own 16-32 px icons).
TILE_SMALL = (24, 24, 1000, 1000, 200)
MASTER = {
    "body": (306, 196, 718, 836, 56),
    "screen": (344, 236, 680, 474, 26),
    "bubble": (398, 284, 626, 418, 44),
    "tail": [(440, 410), (488, 410), (428, 452)],
    "dots": ([458, 512, 566], 351, 16),
    "keys": ([(344, 440), (458, 566), (584, 680)], [(512, 566), (586, 640), (660, 714), (734, 788)], 14),
}
SMALL = {
    "body": (236, 168, 788, 876, 76),
    "screen": (284, 216, 740, 560, 40),
    "bubble": (330, 268, 694, 476, 70),
    "tail": [(400, 462), (476, 462), (376, 524)],
    "dots": ([418, 512, 606], 372, 30),
    "keys": ([(284, 432), (438, 586), (592, 740)], [(612, 712), (740, 840)], 20),
}


def render(size, spec, scale=8, tile=TILE):
    big = size * scale
    k = big / 1024
    box = lambda x0, y0, x1, y1: [round(x0 * k), round(y0 * k), round(x1 * k), round(y1 * k)]
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))

    # Tile: flat teal with a very slight top-to-bottom lightening.
    gradient = Image.new("RGBA", (1, big))
    for y in range(big):
        t = y / max(1, big - 1)
        gradient.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(TILE_TOP, TILE_BOTTOM)) + (255,))
    gradient = gradient.resize((big, big))
    mask = Image.new("L", (big, big), 0)
    x0, y0, x1, y1, r = tile
    ImageDraw.Draw(mask).rounded_rectangle(box(x0, y0, x1, y1), radius=round(r * k), fill=255)
    image.paste(gradient, (0, 0), mask)

    # One soft shadow under the calculator (skipped where it would only blur).
    x0, y0, x1, y1, r = spec["body"]
    if size >= 48:
        shadow = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle(box(x0, y0 + 14, x1, y1 + 14), radius=round(r * k), fill=(0, 30, 32, 70))
        shadow = shadow.filter(ImageFilter.GaussianBlur(18 * k))
        shadow.putalpha(Image.composite(shadow.getchannel("A"), Image.new("L", (big, big), 0), mask))
        image = Image.alpha_composite(image, shadow)

    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(box(x0, y0, x1, y1), radius=round(r * k), fill=BODY)
    x0, y0, x1, y1, r = spec["screen"]
    draw.rounded_rectangle(box(x0, y0, x1, y1), radius=round(r * k), fill=SCREEN)
    x0, y0, x1, y1, r = spec["bubble"]
    draw.rounded_rectangle(box(x0, y0, x1, y1), radius=round(r * k), fill=BUBBLE)
    draw.polygon([(round(x * k), round(y * k)) for x, y in spec["tail"]], fill=BUBBLE)
    xs, cy, dr = spec["dots"]
    for cx in (xs if size >= 20 else ()):  # at 16 px the dots are noise
        draw.ellipse(box(cx - dr, cy - dr, cx + dr, cy + dr), fill=DOT)
    columns, rows, r = spec["keys"]
    for ky0, ky1 in rows:
        for kx0, kx1 in columns:
            draw.rounded_rectangle(box(kx0, ky0, kx1, ky1), radius=round(r * k), fill=KEY)
    return image.resize((size, size), Image.LANCZOS)


def icon_image(size):
    if size <= 32:
        return render(size, scale_spec(SMALL, TILE_SMALL), tile=TILE_SMALL)
    return render(size, MASTER)


def scale_spec(spec, tile):
    """Grow the drawing about the centre so it keeps its place on a bigger tile."""
    f = (tile[2] - tile[0]) / (TILE[2] - TILE[0])
    p = lambda v: 512 + (v - 512) * f
    out = {}
    for name in ("body", "screen", "bubble"):
        x0, y0, x1, y1, r = spec[name]
        out[name] = (p(x0), p(y0), p(x1), p(y1), r * f)
    out["tail"] = [(p(x), p(y)) for x, y in spec["tail"]]
    xs, cy, dr = spec["dots"]
    out["dots"] = ([p(x) for x in xs], p(cy), dr * f)
    columns, rows, r = spec["keys"]
    out["keys"] = ([(p(a), p(b)) for a, b in columns], [(p(a), p(b)) for a, b in rows], r * f)
    return out


def main(argv):
    out = Path(argv[1]) if len(argv) > 1 else HERE
    out.mkdir(parents=True, exist_ok=True)
    render(1024, MASTER, scale=2).save(out / "icon-1024.png")
    render(1024, SMALL, scale=2).save(out / "icon-small-1024.png")
    sizes = [16, 20, 24, 32, 40, 48, 64, 96, 256]
    frames = {s: icon_image(s) for s in sizes}
    frames[256].save(out / "NspireAI.ico", format="ICO", sizes=[(s, s) for s in sizes],
                     append_images=[frames[s] for s in sizes if s != 256])
    # Preview sheet: 256 large, then every ico size at 1x and 4x (pixels visible).
    sheet = Image.new("RGBA", (1180, 560), (243, 243, 243, 255))
    sheet.alpha_composite(render(256, MASTER), (20, 20))
    dark = Image.new("RGBA", (256, 256), (32, 32, 32, 255))
    dark.alpha_composite(render(256, MASTER))
    sheet.alpha_composite(dark, (296, 20))
    x = 580
    for s in (16, 20, 24, 32, 48):
        sheet.alpha_composite(frames[s], (x, 40))
        sheet.alpha_composite(frames[s].resize((s * 4, s * 4), Image.NEAREST), (x, 120))
        x += s * 4 + 14
    x = 20
    for s in (16, 24, 32, 48, 64, 96):
        tile = Image.new("RGBA", (s + 16, s + 16), (32, 32, 32, 255))
        tile.alpha_composite(frames.get(s) or icon_image(s), (8, 8))
        sheet.alpha_composite(tile, (x, 330))
        light = Image.new("RGBA", (s + 16, s + 16), (255, 255, 255, 255))
        light.alpha_composite(frames.get(s) or icon_image(s), (8, 8))
        sheet.alpha_composite(light, (x, 450 - s // 2 + 40 if s < 96 else 440))
        x += s + 40
    sheet.convert("RGB").save(out / "preview.png")
    print("wrote", ", ".join(p.name for p in sorted(out.glob("*")) if p.suffix in (".png", ".ico")))


if __name__ == "__main__":
    main(sys.argv)
