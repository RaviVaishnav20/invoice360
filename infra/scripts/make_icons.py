"""Draw the app icons for the installable web app (S-16.2) into web/public/icons/.

Run from the repository root, with the API's environment (it has Pillow):

    uv run --project api python infra/scripts/make_icons.py

The PNGs are committed; run this again only to change the design.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parents[2] / "web" / "public" / "icons"

INK = (23, 23, 23)  # the app's --primary in light mode
PAPER = (255, 255, 255)
SCALE = 4  # draw large, then shrink, for smooth edges


def _receipt(draw: ImageDraw.ImageDraw, size: int, inset: float) -> None:
    """A receipt with a zigzag bottom edge and three text lines, centred in `size`."""
    box = size * (1 - 2 * inset)
    w, h = box * 0.62, box * 0.8
    x0, y0 = (size - w) / 2, (size - h) / 2
    x1, y1 = x0 + w, y0 + h
    teeth = 6
    tooth = w / teeth
    depth = tooth * 0.55
    points = [(x0, y0), (x1, y0), (x1, y1)]
    for i in range(teeth):
        right = x1 - i * tooth
        points += [(right - tooth / 2, y1 - depth), (right - tooth, y1)]
    draw.polygon(points, fill=PAPER)
    line = h * 0.07
    for i, length in enumerate((0.7, 0.55, 0.4)):
        top = y0 + h * (0.2 + i * 0.18)
        left = x0 + w * 0.15
        draw.rounded_rectangle(
            (left, top, left + w * length, top + line), radius=line / 2, fill=INK
        )


def icon(size: int, *, maskable: bool = False, rounded: bool = True) -> Image.Image:
    big = size * SCALE
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if maskable or not rounded:
        # Full bleed: the platform crops it to its own shape.
        draw.rectangle((0, 0, big, big), fill=INK)
    else:
        draw.rounded_rectangle((0, 0, big - 1, big - 1), radius=big * 0.22, fill=INK)
    # A maskable icon keeps its content inside the centre 80% safe zone.
    _receipt(draw, big, inset=0.2 if maskable else 0.12)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    icon(192).save(OUT / "icon-192.png", optimize=True)
    icon(512).save(OUT / "icon-512.png", optimize=True)
    icon(512, maskable=True).save(OUT / "icon-maskable-512.png", optimize=True)
    # iOS rounds the corners itself and shows transparency as black.
    icon(180, rounded=False).convert("RGB").save(
        OUT / "apple-touch-icon.png", optimize=True
    )
    print(f"Wrote icons to {OUT}")


if __name__ == "__main__":
    main()
