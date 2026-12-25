from __future__ import annotations

import mimetypes
from datetime import date, time

from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import register_converter
from django.utils import timezone
from django.views.decorators.http import conditional_page, require_GET, require_POST

from hyperfeed.app import public
from hyperfeed.app.models import Briefing, Feedback, Interest, Item, Run


class DateConverter:
    regex = r"\d{4}-\d{2}-\d{2}"

    def to_python(self, value: str) -> date:
        return date.fromisoformat(value)      # a ValueError is "no such page"

    def to_url(self, value: date) -> str:
        return value.isoformat()


register_converter(DateConverter, "date")

READY_BY = time(6, 45)


def _page(request, day: date, *, status: int = 200) -> HttpResponse:
    briefing = Briefing.objects.filter(date=day).first()
    items = list(briefing.items.prefetch_related("feedback")) if briefing else []
    for item in items:
        item.given = {f.kind for f in item.feedback.all()}
        wrong = {f.line for f in item.feedback.all() if f.kind == "wrong"}
        lines = {x["text"]: x["cites"] for x in [{"text": item.headline, "cites": []}, *item.bullets, *item.lines]}
        item.checked = [(text, [item.cited[str(n)] for n in cites], text in wrong) for text, cites in lines.items()]
    return render(request, "day.html", {
        "day": day, "items": items, "briefing": briefing, "kinds": Feedback.STORY,
        "run": (made := Run.objects.filter(date=day).first()),
        "failed": sum(not a.data.get("drop", "nothing new").startswith("nothing new")
                      for a in made.artifacts.filter(stage="story")) if made else 0,
        "before": Briefing.objects.filter(date__lt=day).first(),
        "after": Briefing.objects.filter(date__gt=day).last(),
    }, status=status)


@require_GET
def today(request):
    return _page(request, timezone.localdate())


@require_GET
def day(request, day: date):
    if not Run.objects.filter(date=day).count():
        raise Http404
    return _page(request, day)


@require_GET
def archive(request):
    return render(request, "archive.html", {"briefings": Briefing.objects.prefetch_related("items")[:120]})


def interests(request):
    if request.method == "POST":
        text = " ".join(request.POST.get("text", "").split())
        if text:
            Interest.objects.create(text=text[:500])
        return redirect("interests")
    return render(request, "interests.html", {"interests": Interest.objects.all()})


@require_POST
def interest(request, pk: int):
    it = get_object_or_404(Interest, pk=pk)
    if "toggle" in request.POST:
        it.active = not it.active
    elif text := " ".join(request.POST.get("text", "").split()):
        it.text, it.public = text[:500], "public" in request.POST
    it.save()
    return redirect("interests")


@require_POST
def feedback(request, pk: int):
    """Given once more, it is taken back."""
    item = get_object_or_404(Item, pk=pk)
    kind = request.POST.get("kind")
    if kind not in dict(Feedback.KINDS):
        raise Http404
    line = request.POST.get("line", "") if kind == "wrong" else ""
    if line not in ("", item.headline, *(x["text"] for x in [*item.bullets, *item.lines])):
        raise Http404
    given, new = Feedback.objects.get_or_create(item=item, kind=kind, line=line)
    if not new:
        given.delete()
    return redirect(f"/d/{item.briefing.date}#s{item.order}")


@require_GET
def run(request, day: date):
    r = get_object_or_404(Run, date=day)
    steps = list(r.artifacts.all())
    by = {}
    for a in steps:
        by.setdefault(a.stage, []).append(a)
    ranked = [{"interest": a.data["interest"], "rows": a.data["rows"]} for a in by.get("rank", [])]
    return render(request, "run.html", {
        "run": r, "gather": by["gather"][0].data if "gather" in by else None, "ranked": ranked,
        "tried": by.get("story", []), "cut": by["group"][0].data.get("cut", []) if "group" in by else [],
        "wrong": Feedback.objects.filter(kind="wrong", item__briefing__date=day), "minutes": sum(a.seconds for a in steps) / 60})


@require_GET
def preview(request, path: str = ""):
    """The public site as it will be, for the owner."""
    made = public.pages(root="/public")
    name = path if path in made else f"{path}index.html"
    if name not in made:
        raise Http404
    return HttpResponse(made[name], content_type=mimetypes.guess_type(name)[0] or "application/octet-stream")


@require_GET
@conditional_page
def bundle(request):
    """What the public server collects (services/vps1/): nothing is sent when it has this copy."""
    return HttpResponse(public.bundle(), content_type="application/gzip")


@require_GET
def healthz(request):
    """503 once a morning is due and has no story: what LabMon watches."""
    now = timezone.localtime()
    late = now.time() >= READY_BY and not Item.objects.filter(briefing__date=now.date()).count()
    return HttpResponse("no briefing today\n" if late else "ok\n", status=503 if late else 200,
                        content_type="text/plain")
