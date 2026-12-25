"""The public site: the days as plain files, for a server that holds nothing else.

A story leaves only if its interest is marked public and no line of it is marked
wrong. The article's own sentences, the feedback, the runs and the other
interests never do (tests/test_public.py).
"""

from __future__ import annotations

from itertools import groupby

from django.db.models import Sum
from django.template.loader import render_to_string
from django.utils.text import slugify

from hyperfeed import config
from hyperfeed.app.models import Briefing, Interest
from hyperfeed.storage import files

EARLIER = 7        # days listed under the latest one on the front page


def _night(briefing: Briefing, interests: list[Interest]) -> dict:
    """What the night looked for, in the words of that day, how much it read and how much was on topic."""
    data = {(a.stage, a.key): a.data for a in briefing.run.artifacts.filter(stage__in=("gather", "sift", "rank"))}
    gathered = data.get(("gather", ""), {"items": [], "feeds": []})
    on_topic = {n for i in interests for n, score in data.get(("sift", str(i.id)), {}).items()
                if score >= config.ON_TOPIC}
    topics = [data["rank", str(i.id)]["interest"] for i in interests if ("rank", str(i.id)) in data]
    return {"topics": topics, "feeds": sum(not f["error"] for f in gathered["feeds"]), "headlines": len(gathered["items"]),
            "on_topic": len(on_topic), "minutes": round((briefing.run.artifacts.aggregate(s=Sum("seconds"))["s"] or 0) / 60)}


def days() -> list[dict]:
    """The days with something to show, newest first."""
    interests = list(Interest.objects.filter(public=True))
    out = []
    for b in Briefing.objects.select_related("run"):
        items = list(b.items.filter(interest__public=True).exclude(feedback__kind="wrong").select_related("interest", "picture"))
        for i in items:
            i.path = f"d/{b.date}/{i.order}-{slugify(' '.join(i.headline.split()[:8]))}"
            i.image = f"{i.path}.jpg" if hasattr(i, "picture") else ""
        if items:
            out.append({"date": b.date, "items": items, "night": _night(b, interests)})
    return out


def pages(root: str = "") -> dict[str, bytes]:
    """{path: content} of the whole site, its links starting at `root`."""
    made = days()
    base = {"root": root, "latest": made[0] if made else None,
            "interests": Interest.objects.filter(public=True, active=True)}

    def page(name: str, **more) -> bytes:
        return render_to_string(f"public/{name}", {**base, **more}).encode()
    out = {"index.html": page("day.html", day=base["latest"], front=True, earlier=made[1:1 + EARLIER]),
           "how/index.html": page("how.html"), "404.html": page("404.html"), "style.css": page("style.css"),
           "theme.js": page("theme.js")}
    # A page a month: one page of every day would grow without end.
    months = [{"first": m, "days": list(ds)} for m, ds in groupby(made, key=lambda d: d["date"].replace(day=1))]
    out["archive/index.html"] = page("archive.html", month=months[0] if months else None, older=months[1:], front=True)
    for k, m in enumerate(months):
        out[f"archive/{m['first']:%Y-%m}/index.html"] = page(
            "archive.html", month=m, after=months[k - 1] if k else None, before=months[k + 1] if months[k + 1:] else None)
    for k, d in enumerate(made):
        out[f"d/{d['date']}/index.html"] = page(
            "day.html", day=d, after=made[k - 1] if k else None, before=made[k + 1] if made[k + 1:] else None)
        for i, following in zip(d["items"], [*d["items"][1:], None]):
            out[f"{i.path}/index.html"] = page("story.html", day=d, i=i, next=following)
            if i.image:
                out[i.image] = bytes(i.picture.data)
    return out


def bundle() -> bytes:
    return files.tar_gz(pages())
