"""Build the dashboard brand assets from the raw generated images.

- blackbird_mark.webp: tight crop of the griffin with a transparent background.
- blackbird_stone_bg.webp: dark stone texture for the page background.
- blackbird_logo.webp: the full lockup (griffin, wordmark, "from NanDark").

Run with Pillow available:  python scripts/make_brand_assets.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageEnhance

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dashboard" / "static" / "brand"


def cut_mark(src: Path, dst: Path, size: int = 512) -> None:
    """Crop the griffin and keep the metal, with a transparent background."""
    rgba = Image.open(src).convert("RGBA")
    if rgba.getchannel("A").getextrema()[0] == 255:
        # Opaque source: drop the flat dark plate by luminance.
        out = rgba.load()
        w, h = rgba.size
        for y in range(h):
            for x in range(w):
                r, g, b, _ = out[x, y]
                v = max(r, g, b)
                if v <= 16:
                    alpha = 0
                elif v >= 58:
                    alpha = 255
                else:
                    alpha = int(255 * ((v - 16) / 42.0) ** 0.85)
                out[x, y] = (r, g, b, alpha)

    bbox = rgba.getchannel("A").getbbox()
    if bbox:
        rgba = rgba.crop(bbox)
    pad = int(max(rgba.size) * 0.03)
    canvas = Image.new("RGBA", (rgba.width + pad * 2, rgba.height + pad * 2), (0, 0, 0, 0))
    canvas.paste(rgba, (pad, pad))
    canvas.thumbnail((size, size), Image.LANCZOS)
    canvas.save(dst, "WEBP", quality=88, method=6)


def make_stone(src: Path, dst: Path) -> None:
    img = Image.open(src).convert("RGB")
    img = img.resize((1024, 1536), Image.LANCZOS)
    img = ImageEnhance.Brightness(img).enhance(0.94)
    img = ImageEnhance.Contrast(img).enhance(1.04)
    img.save(dst, "WEBP", quality=78, method=6)


def make_logo(src: Path, dst: Path, size: int = 560) -> None:
    img = Image.open(src).convert("RGB")
    img.thumbnail((size, size), Image.LANCZOS)
    img.save(dst, "WEBP", quality=85, method=6)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    cut_mark(Path("/tmp/mark_raw.png"), OUT / "blackbird_mark.webp")
    make_stone(Path("/tmp/stone_raw.jpg"), OUT / "blackbird_stone_bg.webp")
    make_logo(Path("/tmp/logo_raw.jpg"), OUT / "blackbird_logo.webp")
    for name in ("blackbird_mark.webp", "blackbird_stone_bg.webp", "blackbird_logo.webp"):
        print(name, (OUT / name).stat().st_size)
