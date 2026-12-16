"""Does the claim hang its figure on the RIGHT name?

A model gets the number right and the name nearly right. run6 shipped
"Gemini Robotics 2 identifies the key moments in a task with almost 90%
accuracy" when the article credits that 90% to Gemini Robotics ER 2 — one of
the three models that "Gemini Robotics 2" is the family name for. The checker
marked it SUPPORTED and `absorbed_into_report` then promoted the wrong name
into the notes as verified fact.

Presence is not the test, and this is why the obvious check does not work:
"Gemini Robotics 2" DOES appear in that article. What is false is the
attribution — the source attaches 90% to a different name. So the unit of
comparison is (figure, name): find the material's own sentences carrying the
claim's figure, and require the claim's name to be one the material used
THERE.

Only a NEAR MISS is refuted — two names sharing a leading token but not
equal, which is what a dropped or invented qualifier looks like. A name
sharing nothing with the material's is far more likely to be honest
paraphrase ("the model", "Google's robot") than a misattribution, and
refusing to guess leaves it for the checker. Deterministic checks earn their
veto by being right every time; this one buys that by declining the
ambiguous case.
"""

import re

from checks import sentences

# A proper name: capitalised or all-caps tokens, with version numbers and
# hyphenated identifiers allowed inside. `[A-Z][a-zA-Z]+` alone misses
# ARC-AGI-3 and stops before the "2" in "Gemini Robotics 2", which is exactly
# the token that distinguishes one product from another.
_NAME_RE = re.compile(
    r"\b[A-Z][\w-]*(?:\s+(?:[A-Z][\w-]*|v?\d+(?:\.\d+)*))*")

# Sentence-initial words that are not names. A single capitalised token is
# never treated as a name anyway (see _MIN_NAME_TOKENS), so this only has to
# stop these words from ANCHORING a longer run.
_NOT_NAME_STARTS = frozenset("""
the this that these those it its a an one two three but and or so then there
here he she they we you i if when while as at in on for from with without by
of to over under after before during each every both either neither
""".split())

# One capitalised word is a sentence opener as often as a name, and treating
# "The" or "Google" as an entity produces noise rather than findings.
_MIN_NAME_TOKENS = 2

_FIGURE_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def names_in(text: str) -> list[str]:
    """Proper names of two or more tokens, in order of appearance."""
    found = []
    for match in _NAME_RE.finditer(text or ""):
        tokens = match.group(0).strip().split()
        if len(tokens) < _MIN_NAME_TOKENS:
            continue
        # Drop a leading sentence-opener: "The same model scores" must not
        # anchor the name "The same model".
        while tokens and tokens[0].lower() in _NOT_NAME_STARTS:
            tokens = tokens[1:]
        # A run may hold more than one name, joined by a title.
        for part in _split_on_joiners(tokens):
            if len(part) >= _MIN_NAME_TOKENS:
                found.append(" ".join(part))
    return found


# Words that JOIN two names rather than belonging to either. A greedy run of
# capitalised tokens swallows a title whole — "OpenAI Chief Executive Sam
# Altman" is ONE name to the regex — so a correct claim naming only "OpenAI"
# matched nothing the source said there, and a deterministic veto turned that
# into a refutation of a true sentence. Splitting the run recovers both names
# and refutes neither.
_NAME_JOINERS = frozenset("""
chief executive officer president founder co-founder cofounder director
head lead researcher scientist engineer spokesperson spokesman spokeswoman
professor doctor dr mr mrs ms senator representative secretary minister
vice deputy senior junior former ceo cto cfo coo vp
""".split())


def _split_on_joiners(tokens: list[str]) -> list[list[str]]:
    """One capitalised run, cut into the names it actually contains."""
    parts, current = [], []
    for token in tokens:
        if token.lower().strip(".") in _NAME_JOINERS:
            if current:
                parts.append(current)
            current = []
            continue
        current.append(token)
    if current:
        parts.append(current)
    return parts


def figures_in(text: str) -> set[str]:
    """Measured numbers, comma separators removed so 5,000 == 5000.

    A VERSION NUMBER IS PART OF THE NAME, NOT A MEASUREMENT. Counting the "2"
    in "Gemini Robotics 2" as a figure made the family-name sentence ("Gemini
    Robotics 2 includes three models") look like it carried the claim's
    number, so the claim matched there and the real 90% sentence was never
    consulted — the misattribution passed. Names are masked out first.
    """
    # MASKED BY SPAN, never by string replacement. `names_in` rebuilds a name
    # by joining its tokens with single spaces, while the pattern matched them
    # across whatever whitespace the source used — and scraped article text is
    # wrapped. "Gemini Robotics 2 includes\nthree models" yielded the name
    # "Gemini Robotics 2", found no such substring, silently masked nothing,
    # and handed back "2" as a FIGURE: the version-number-as-measurement
    # failure this function exists to prevent, reintroduced by the mask.
    source = text or ""
    masked = list(source)
    for match in _NAME_RE.finditer(source):
        for i in range(*match.span()):
            masked[i] = " "
    return {m.group(0).replace(",", "").rstrip(".")
            for m in _FIGURE_RE.finditer("".join(masked))}


def _is_near_miss(claimed: str, actual: str) -> bool:
    """Same thing named differently, rather than two different things.

    Sharing the first token is the signal: "Gemini Robotics 2" against
    "Gemini Robotics ER 2" is a dropped qualifier, where "ER 2" against
    "Ars Technica" is simply two names.
    """
    if claimed.lower() == actual.lower():
        return False
    return claimed.lower().split()[0] == actual.lower().split()[0]


def _canonical(name: str, known: list[str]) -> str:
    """Expand a short form to the longest name it is a token-suffix of.

    An article introduces "Gemini Robotics ER 2" once and then writes "ER 2".
    Compared literally, the short form shares no leading token with the
    claim's "Gemini Robotics 2", so the near-miss test declined and the
    misattribution passed. Resolving the shorthand first is what makes the
    two comparable.
    """
    tokens = name.lower().split()
    longest = name
    for candidate in known:
        candidate_tokens = candidate.lower().split()
        if len(candidate_tokens) > len(longest.split()) \
                and candidate_tokens[-len(tokens):] == tokens:
            longest = candidate
    return longest


def misattribution(claim_text: str, source_text: str) -> str | None:
    """The name this claim hangs its figure on, if the source used another.

    Judged against the SOURCE, never against the report notes. The notes are
    derived and can carry the very error being looked for: run6's report said
    "Gemini Robotics ER 2 ... almost 90 percent" in `numbers` and "Gemini
    Robotics 2 ... up to 90% accuracy" in `lede`, so including the notes let
    the wrong name vouch for itself and the claim passed.

    Returns a reason naming both, or None when the claim is consistent with
    the source, carries no figure or no name, or names something the source
    never associated with that figure at all.
    """
    claim_names = names_in(claim_text)
    claim_figures = figures_in(claim_text)
    if not claim_names or not claim_figures:
        return None

    # Only the source's own sentences carrying one of this claim's figures
    # can say who the figure belongs to.
    all_names = names_in(source_text or "")
    relevant_names: list[str] = []
    for sentence in sentences.split(source_text or ""):
        if figures_in(sentence) & claim_figures:
            relevant_names.extend(_canonical(n, all_names)
                                  for n in names_in(sentence))
    if not relevant_names:
        return None

    lowered = {n.lower() for n in relevant_names}
    for claimed in claim_names:
        if claimed.lower() in lowered:
            return None  # the claim names something the material named there

    # Nothing matched. Refute only where a near miss explains it.
    for claimed in claim_names:
        for actual in relevant_names:
            if _is_near_miss(claimed, actual):
                figure = sorted(claim_figures)[0]
                return (f"the source attributes {figure} to {actual!r}, "
                        f"not to {claimed!r}")
    return None


if __name__ == "__main__":
    SOURCE = (
        "Gemini Robotics 2 includes three models. Gemini Robotics ER 2 "
        "identifies key moments with almost 90 percent accuracy. Google notes "
        "that Gemini Robotics ER 2 can classify video frame completeness with "
        "almost 60 percent accuracy."
    )

    shipped = ("Gemini Robotics 2 identifies the key moments in a task with "
               "almost 90% accuracy.")
    reason = misattribution(shipped, SOURCE)
    assert reason, "run6's shipped misattribution must be caught"
    print(f"caught: {reason}")

    correct = ("Gemini Robotics ER 2 identifies the key moments with almost "
               "90% accuracy.")
    assert misattribution(correct, SOURCE) is None, "the true name must pass"
    print("correct attribution passes")

    # A name the material never tied to the figure is left for the model.
    assert misattribution("The robot arm hits 90% accuracy.", SOURCE) is None
    print("unnamed paraphrase is left to the checker")

    # No figure means there is nothing to attribute.
    assert misattribution("Gemini Robotics 2 is a family of models.", SOURCE) is None
    print("figureless claim passes")

    print(f"\nnames_in: {names_in(SOURCE)}")
    print(f"figures_in: {sorted(figures_in(SOURCE))}")
    print("entities OK")
