"""The articles' pictures: what is taken, what is left, and when it goes."""

from __future__ import annotations

import io
from datetime import timedelta
from types import SimpleNamespace

import pytest
from PIL import Image

from hyperfeed.fetch.client import FetchError
from hyperfeed.fetch.extract import article_text
from hyperfeed.fetch.picture import NoPicture, picture
from tests.test_harness import SPANS_A, SPANS_B
from tests.test_night import DAY, World, make, web  # noqa: F401  (fixtures)


def drawn(w=1200, h=800, kind="PNG", mode="RGB", **how) -> bytes:
    out = io.BytesIO()
    Image.new(mode, (w, h), 200 if mode == "L" else None).save(out, kind, **how)
    return out.getvalue()


def served(body: bytes, status: int = 200):
    return lambda url: SimpleNamespace(status=status, body=body, final_url=url)


def test_a_picture_is_made_small_and_keeps_only_its_owners_name():
    exif = Image.Exif()
    exif.update({315: "Jo Doe", 33432: "Jo Doe 2026", 271: "Camera"})
    got = picture("https://example.com/a.jpg", fetcher=served(drawn(kind="JPEG", exif=exif)))
    image = Image.open(io.BytesIO(got["data"]))
    assert (got["width"], got["height"]) == image.size == (960, 640) and image.format == "JPEG"
    assert dict(image.getexif()) == {315: "Jo Doe", 33432: "Jo Doe 2026"}
    for body in (drawn(mode="RGBA"), drawn(kind="WEBP"), drawn(kind="AVIF"), drawn(mode="L")):
        assert picture("https://example.com/a", fetcher=served(body))["width"] == 960


@pytest.mark.parametrize("fetcher", [
    served(drawn(796, 206)), served(drawn(120, 120)), served(drawn(kind="GIF")), served(b"<html>"), served(b""),
    served(drawn()[:200]), served(drawn(), 404), served(drawn(9000, 5000, mode="L"))],
    ids=["strip", "small", "gif", "page", "empty", "cut", "missing", "huge"])
def test_what_cannot_be_shown_is_left_out(fetcher):
    with pytest.raises(NoPicture):
        picture("https://example.com/a.jpg", fetcher=fetcher)


def test_an_image_address_is_read_from_the_page_and_made_whole():
    body = "".join(f"<p>The council voted on Monday to rebuild the old bridge, part {n} of the plan.</p>" for n in range(8))
    page = f'<html><head><title>T</title><meta property="og:image" content="/i/a.jpg"></head><body><article>{body}</article></body></html>'
    assert article_text(page.encode(), "https://example.com/news/1")["image"] == "https://example.com/i/a.jpg"


class Illustrated(World):
    """Every article offers a picture at `image`."""
    image, broken = "/p{}.png", False

    def fetch(self, url):
        if url.endswith(".png"):
            if self.broken:
                raise FetchError("down")
            return SimpleNamespace(status=200, body=drawn(), final_url=url)
        got = super().fetch(url)
        head = f'<meta property="og:image" content="{self.image.format(url[-1])}"></head>'.encode()
        return SimpleNamespace(**{**vars(got), "body": got.body.replace(b"</head>", head)})


def test_a_night_brings_pictures_and_the_site_shows_them_with_a_credit(make, web):   # noqa: F811
    from hyperfeed.app import public
    from hyperfeed.app.models import Interest
    a, b = make(Illustrated(("Harbor ships Tern 3", SPANS_A), ("Mill opens", SPANS_B))).items.all()
    assert a.picture.width == 960 and b.picture.url == "https://example.com/p1.png"
    assert not any(k.endswith(".jpg") for k in public.pages())      # the interest is private
    Interest.objects.update(public=True)
    pages = public.pages()
    [shown] = [k for k in pages if k.endswith(".jpg") and f"/{a.order}-" in k]
    story = pages[shown.removesuffix(".jpg") + "/index.html"].decode()
    assert pages[shown] == bytes(a.picture.data) and f'src="/{shown}"' in pages["index.html"].decode()
    assert f'src="/{shown}"' in story and "Image: <a" in story
    assert web.get(f"/public/{shown}")["Content-Type"] == "image/jpeg"
    web.post(f"/items/{a.id}/feedback", {"kind": "wrong", "line": a.lines[0]["text"]})
    assert shown not in public.pages()                              # it goes with its story


def test_no_story_waits_for_a_picture_and_the_next_start_tries_again(make):          # noqa: F811
    world = Illustrated(("Harbor ships Tern 3", SPANS_A))
    world.broken = True
    [item] = (briefing := make(world)).items.all()
    assert briefing.run.status == "done" and not hasattr(item, "picture")
    world.broken = False
    make(world)
    assert briefing.items.get().picture.width == 960


def test_a_picture_used_twice_is_shown_once_and_goes_after_a_month(make):            # noqa: F811
    from hyperfeed import config
    from hyperfeed.app.models import Picture
    world = Illustrated(("Harbor ships Tern 3", SPANS_A), ("Mill opens", SPANS_B))
    world.image = "/logo.png"
    make(world)
    assert Picture.objects.count() == 1
    make(World(("Seen", []),), DAY + timedelta(days=config.PICTURE_DAYS - 1))
    assert Picture.objects.count() == 1
    make(World(("Seen", []),), DAY + timedelta(days=config.PICTURE_DAYS))
    assert Picture.objects.count() == 0
