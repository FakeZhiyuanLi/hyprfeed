"""The public site: the days as plain files, for a server that holds nothing else.

A story leaves only if its interest is marked public and no line of it is marked
wrong. The article's own sentences, the feedback, the runs and the other
interests never do (tests/test_public.py).
"""

from __future__ import annotations

from django.template.loader import render_to_string

from hyperfeed import config
from hyperfeed.app.models import Briefing, Interest
from hyperfeed.storage import files
from hyperfeed.storage.files import read_bytes

FONT = ("schibsted-grotesk.woff2", "schibsted-grotesk-LICENSE.txt")


def _night(briefing: Briefing, items: list, interests: list[Interest]) -> dict:
    """What the night read, and what it made of it: one mark for each headline, newest first."""
    data = {(a.stage, a.key): a.data for a in briefing.run.artifacts.filter(stage__in=("gather", "sift"))}
    gathered = data.get(("gather", ""), {"items": [], "feeds": []})
    on_topic = {n for i in interests for n, score in data.get(("sift", str(i.id)), {}).items()
                if score >= config.ON_TOPIC}
    told = {i.url: i for i in items}
    heads = sorted(gathered["items"], key=lambda h: h["published"], reverse=True)
    return {"feeds": sum(not f["error"] for f in gathered["feeds"]), "headlines": len(heads),
            "on_topic": len(on_topic), "minutes": round(sum(a.seconds for a in briefing.run.artifacts.all()) / 60),
            "marks": [{"told": told.get(h["url"]), "on_topic": str(h["n"]) in on_topic} for h in heads]}


def days() -> list[dict]:
    """The days with something to show, newest first."""
    interests = list(Interest.objects.filter(public=True))
    out = []
    for b in Briefing.objects.select_related("run"):
        items = list(b.items.filter(interest__public=True).exclude(feedback__kind="wrong").select_related("interest"))
        if items:
            out.append({"date": b.date, "items": items, "night": _night(b, items, interests)})
    return out


def pages(root: str = "") -> dict[str, bytes]:
    """{path: content} of the whole site, its links starting at `root`."""
    made = days()
    base = {"root": root, "latest": made[0] if made else None,
            "interests": Interest.objects.filter(public=True, active=True)}

    def page(name: str, **more) -> bytes:
        return render_to_string(f"public/{name}", {**base, **more}).encode()
    out = {"index.html": page("day.html", day=base["latest"], front=True, before=made[1] if made[1:] else None),
           "archive/index.html": page("archive.html", days=made),
           "how/index.html": page("how.html"), "404.html": page("404.html"), "style.css": page("style.css"),
           **{name: read_bytes(config.PROJECT_ROOT / "hyperfeed/app/static" / name) for name in FONT}}
    for k, d in enumerate(made):
        out[f"d/{d['date']}/index.html"] = page(
            "day.html", day=d, after=made[k - 1] if k else None, before=made[k + 1] if made[k + 1:] else None)
    return out


def bundle() -> bytes:
    return files.tar_gz(pages())
