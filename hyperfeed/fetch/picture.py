"""The picture an article offers for links to it, made small enough to serve.

It belongs to whoever the article credits, so it is shown with the outlet's
name, small, and for config.PICTURE_DAYS. The bytes come from a page nobody
here controls: they are decoded once, checked, and written out again as JPEG.
"""

from __future__ import annotations

import io
import warnings
from typing import Callable

from PIL import Image, ImageFile, ImageOps

from hyperfeed.fetch.client import FetchError, fetch
from hyperfeed.fetch.floor import Refused

WIDTH = 960
FORMATS = ("JPEG", "PNG", "WEBP", "AVIF")
LEAST = (400, 250)          # smaller is a logo, a face or a strip of something
SHAPES = (0.6, 2.4)         # width over height
MOST_PIXELS = 40_000_000
CREDITS = (315, 33432)      # EXIF Artist and Copyright: the owner's name stays on it


class NoPicture(Exception):
    """The article has none that can be shown."""


def picture(url: str, *, fetcher: Callable = fetch) -> dict:
    """{"data": JPEG bytes, "width", "height"}. Raises NoPicture."""
    try:
        got = fetcher(url)
        if got.status != 200:
            raise NoPicture(f"status {got.status}")
        parser = ImageFile.Parser()
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            parser.feed(got.body)
            if parser.image and parser.image.width * parser.image.height > MOST_PIXELS:
                raise NoPicture("too many pixels")
            image = parser.close()
        if image.format not in FORMATS:
            raise NoPicture(f"format {image.format}")
        exif = image.getexif()
        kept = Image.Exif()
        kept.update({k: exif[k] for k in CREDITS if k in exif})
        image = ImageOps.exif_transpose(image)
        w, h = image.size
        if w < LEAST[0] or h < LEAST[1] or not SHAPES[0] <= w / h <= SHAPES[1]:
            raise NoPicture(f"{w} by {h}")
        if "A" in image.getbands() or "transparency" in image.info:
            image = image.convert("RGBA")
            image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
        image = image.convert("RGB")
        if w > WIDTH:
            image = image.resize((WIDTH, round(h * WIDTH / w)), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        image.save(out, "JPEG", quality=72, optimize=True, exif=kept)
    except (Refused, FetchError) as exc:
        raise NoPicture(f"{type(exc).__name__}: {exc}") from exc
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise NoPicture(f"unreadable: {exc}") from exc      # what Pillow raises on a broken file
    return {"data": out.getvalue(), "width": image.width, "height": image.height}


if __name__ == "__main__":
    import sys
    made = picture(sys.argv[1])
    print(made["width"], made["height"], len(made["data"]))
