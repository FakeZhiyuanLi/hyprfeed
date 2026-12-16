"""What a niche IS, and which ones exist.

A niche is one morning briefing: its own feeds, its own sense of what matters,
its own episode. Two niches on one morning are two runs and two episodes —
never two halves of one, because a listener subscribes to a subject, not to a
pipeline.

ONE NICHE TODAY. `tech` is the only entry, and the registry exists so adding
the second is a data change rather than a refactor: `sources.py` already gates
fetching by domain, `find` already works from a feed list, and everything
downstream reads artifacts that never mention the subject. What a second niche
actually needs is its own feeds and its own standard for what makes a story
matter — both of which live here.

The `slug` is the identity everywhere else: the run directory, the podcast
feed and the episode file all key on it, so it must not change once episodes
have shipped under it.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Niche:
    """One briefing's subject, sources and standing editorial instruction."""

    slug: str
    title: str
    # Shown in the podcast feed, and the basis for the spoken open.
    description: str
    # Handed to the ranker as what "matters" here. A markets niche would score
    # a rate decision above a product launch; tech does the reverse.
    ranking_guidance: str


# NO FEED URLS HERE. They live in sources.json, tagged with the niche they
# belong to, and `sources.feeds_for(slug)` is how a niche gets them. Listing
# them here as well put a second copy of every domain in the tree — which
# `test_only_sources_contains_domain_literals` rejected, and rightly: the
# allowlist is what decides whether a URL may be fetched, and a domain in two
# places is a domain that will eventually disagree with itself.
TECH = Niche(
    slug="tech",
    title="Tech Briefing",
    description="The morning's technology news, in about fifteen minutes.",
    ranking_guidance=(
        "Does this change what someone can do today (a real, available "
        "release)? Are there hard numbers: benchmarks, prices, counts, dates? "
        "Is it an actual release, not an announcement of a future "
        "announcement? Is there controversy or a surprising result?"
    ),
)

# slug -> Niche. The registry is the whole API; nothing else enumerates them.
NICHES = {niche.slug: niche for niche in (TECH,)}

DEFAULT_NICHE = TECH.slug


def get(slug: str) -> Niche:
    try:
        return NICHES[slug]
    except KeyError:
        raise ValueError(
            f"unknown niche {slug!r}; defined: {sorted(NICHES)}") from None


def slugs() -> list[str]:
    return sorted(NICHES)


def for_run(run) -> Niche:
    """The niche this run belongs to.

    Recorded as an artifact at the start of the run rather than passed down
    the stage signatures: STAGES callables take only a Run, and a briefing's
    subject is a FACT ABOUT THE RUN — which is also what feed.py needs later
    to file the episode under the right show. Defaults for runs made before
    the registry existed.
    """
    if run.exists("niche"):
        return get(run.read("niche")["slug"])
    return get(DEFAULT_NICHE)


if __name__ == "__main__":
    from storage import sources

    for slug in slugs():
        niche = get(slug)
        feeds = sources.feeds_for(slug)
        print(f"{niche.slug}: {niche.title} — {len(feeds)} feeds")
        for feed in feeds:
            print(f"    {feed}")
    try:
        get("nonexistent")
    except ValueError as e:
        print(f"unknown niche rejected: {e}")
    print("niches OK")
