"""Release status and tense: is the thing announced, out, proposed, rumored?

v1 shipped "macOS 26.2 arriving in December" when the source said it had
already shipped — a sentence in the future tense about something in the
past. Nothing checked it, because no check read status words at all.

status_of() reads status cues; tense matters as much as the cue word, so an
availability cue under a future modal ("will be available next month") or a
negation ("is not yet available") does NOT count as available.

status_conflict() refuses only what the source contradicts:
  A. the claim puts it in the FUTURE, the source says it is already out,
     and the source says nothing about the future;
  B. the claim says it is OUT, the source does not, and the source says it
     is still future, proposed or rumored;
  C. the claim asserts what the source only reports as a RUMOR.
A source that merely does not mention status contradicts nothing. Pure.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from hyperfeed.records import STATUS_WORDS

# Cue words and phrases per status, as written. Matched case-insensitively at
# word boundaries, with simple inflection handled by listing the forms.
STATUS_LEXICON: dict[str, tuple[str, ...]] = {
    "announced": ("announce", "announced", "announces", "announcing",
                  "unveil", "unveiled", "unveils", "unveiling", "preview",
                  "previewed", "previews", "revealed", "introduced",
                  "plans to", "planning to", "will", "is set to", "are set to",
                  "is expected to", "are expected to", "upcoming", "arriving",
                  "coming soon", "slated"),
    "available": ("available", "launched", "launches", "released", "releases",
                  "rolls out", "rolled out", "rolling out", "now available",
                  "available now", "out now", "now live", "is live",
                  "went live", "generally available", "went on sale",
                  "is on sale", "can now", "now lets", "now offers",
                  # A launch post in the first person: "Today, we release QAD
                  # GGUFs." Bare "release"/"launch" is a noun as often as a
                  # verb ("the release adds"), so only after "we" is it read
                  # as one; without it baseline 3 let "will be available later
                  # this year" through against that sentence.
                  "we release", "we are releasing", "we're releasing",
                  "we launch", "we are launching", "we're launching",
                  "we open-source", "we are open-sourcing",
                  "we're open-sourcing"),
    "shipped": ("shipped", "shipping", "ships", "in production",
                "in full production", "mass production", "deployed",
                "delivered", "in use"),
    "proposed": ("proposed", "proposes", "proposal", "draft", "bill",
                 "would require", "would ban", "seeks to"),
    "reported": ("reported", "reports", "according to", "sources say",
                 "people familiar with"),
    "rumored": ("rumored", "rumoured", "rumor", "rumour", "reportedly",
                "leak", "leaked", "leaks", "leaker", "allegedly",
                "unconfirmed", "speculation"),
    "n/a": (),
}

REALISED = frozenset({"available", "shipped"})
HEDGES = frozenset({"rumored", "reported"})
# Announcement verbs in the past: something definite happened.
_PAST_ANNOUNCE_RE = re.compile(
    r"\b(announced|unveiled|previewed|revealed|introduced|confirmed)\b", re.I)

# Look-alikes per status that are not that status at all.
_EXCLUSIONS: dict[str, tuple[str, ...]] = {
    "rumored": (r"\b(data|memory|security|privacy|gas|oil|water)\s+leaks?\b",
                r"\bleak(?:ed|s|ing)?\s+(?:\w+\s+){0,2}(data|credentials|"
                r"passwords|information|records|keys|tokens|emails|prompts|"
                r"memory)\b"),
    "available": (r"\bpress releases?\b", r"\brelease notes\b",
                  r"\breleased (?:from|on bail)\b"),
    "proposed": (r"\bbill of materials\b", r"\b(electricity|phone|utility|"
                 r"power|energy|medical)\s+bills?\b", r"\bdraft(ed)? picks?\b",
                 # Speculative decoding: "DSpark draft models", "draft
                 # tokens". Not a "draft model law" or a "draft model contract".
                 r"\bdraft\s+(?-i:models?|tokens?|checkpoints?|decoders?|LLMs?)\b"
                 r"(?!\s+(?:laws?|rules?|codes?|clauses?|contracts?|contractual|"
                 r"agreements?|legislation|regulations?|provisions?|"
                 r"treat(?:y|ies)|bills?|acts?|frameworks?|polic(?:y|ies)|"
                 r"guidance|conventions?|specs?|specifications?|standards?|"
                 r"terms|templates?))"),
    "shipped": (r"\b(cargo|container|war|space)\s*ships\b",),
}

_NEGATION_RE = re.compile(
    r"\b(not|n't|never|no longer|yet to|without|cannot|isn't|aren't|wasn't|"
    r"weren't|hasn't|haven't|hadn't|won't|didn't|doesn't|don't)\b|n't\b", re.I)
_FUTURE_MODAL_RE = re.compile(
    r"\b(will|'ll|would|could|may|might|should|shall|to be|set to|expected to|"
    r"plans? to|planning to|going to|scheduled to|due to|aims? to|hopes? to|"
    r"intends? to|on track to|poised to|slated to)\b|'ll\b", re.I)
_FUTURE_TIME_RE = re.compile(
    r"\b(next (week|month|year|quarter|spring|summer|fall|autumn|winter|"
    r"january|february|march|april|may|june|july|august|september|october|"
    r"november|december)|later (this|next|in the) (year|month|week|quarter|"
    r"spring|summer|fall|autumn|winter)|later this|in the coming|"
    r"early next|starting next|by the end of next|soon)\b", re.I)
# The month, not the modal: "In May it released a revised target" made
# baseline 4 call a past release a plan and delete a true sentence. Decided
# by context, never by case: a headline's "May Be Available" is the modal,
# and so is "This may be available". The month is RENAMED (to June), not
# removed, so "Next May" stays a future time.
_MONTH_MAY_RES = (
    re.compile(r"(\b(?:in|on|by|since|until|till|through|from|during|before|"
               r"after|early|late|mid|last|next|of)[\s-]+)may\b", re.I),
    re.compile(r"\bmay(\s+\d{1,2}\b)", re.I),
    re.compile(r"\bmay(,?\s+(?:19|20)\d\d\b)", re.I),
)


def _month_may_as_june(text: str) -> str:
    text = _MONTH_MAY_RES[0].sub(lambda m: m.group(1) + "June", text)
    for pattern in _MONTH_MAY_RES[1:]:
        text = pattern.sub(lambda m: "June" + m.group(1), text)
    return text
_SOON_AFTER_RE = re.compile(r"\bsoon\s+(after|afterwards?|thereafter)\b", re.I)
# Future cues anywhere in the text: the claim or source talks about later.
# Not a partnership that carries on: "OpenAI and AWS will continue working
# together" places no release in the future, and reading it as one made
# baseline 4 refuse "GPT-5.6 model family now available in Kiro". Only that
# shape: "will remain unavailable until March", "will still ship in March"
# and "will continue to roll out" ARE the future.
_ONGOING = (r"(?!\s+(?:continue|keep)\s+(?:to\s+)?(?:work(?:ing)?|"
            r"collaborat\w*|partner\w*)\b"
            r"(?![^.;!?]*\b(?:ship|releas|launch|roll(?:s|ing|ed)?\s+out|"
            r"deliver|bring|make\s+\w+\s+available)\w*))")
_FUTURE_RE = re.compile(
    r"\b(will" + _ONGOING + r"|won't|going to|plans? to|planning to|set to|expected to|"
    r"slated|scheduled (to|for)|due (to|in|out|later|next)|arriving|arrives|"
    r"arrive|coming (soon|later|next|in|to|this)|upcoming|forthcoming|"
    r"on track to|aims? to|later this (year|month|week|quarter|spring|summer|"
    r"fall|autumn|winter)|next (week|month|year|quarter|spring|summer|fall|"
    r"autumn|winter)|in the coming)\b|\w'll\b" + _ONGOING, re.I)

# A present-tense release verb with a date ("launches in December", "ships
# this fall") is AMBIGUOUS: headline English for a scheduled release, or a
# historical present for one that happened. v1 shipped "arriving in December"
# for a thing that shipped LAST December; this is the same sentence with a
# different verb. Correctness fails closed, so a claim worded this way reads
# as BOTH out and coming, and conflicts with a source that is definite either
# way; "will ship" or "shipped" says which. "launched in December" (past) and
# "ships every month" (habitual) are not scheduled.
_WHEN = (r"(?:(?:early|late|mid|mid-|later in|by)\s*)?(?:january|february|march|"
         r"april|may|june|july|august|september|october|november|december|"
         r"spring|summer|fall|autumn|winter|the (?:spring|summer|fall|autumn|"
         r"winter|first|second|third|fourth|coming)\b|q[1-4]\b|(?:19|20)\d\d\b)")
_SCHEDULED_RE = re.compile(
    r"\b(?:launches|ships|releases|arrives|debuts|lands|rolls out|goes on sale|"
    r"hits (?:stores|shelves)|comes out|becomes available|is out|opens)\b"
    r"(?:\s+[\w.'-]+){0,4}?\s+(?:in|on|this|by|from|starting|later this|"
    r"come)\s+" + _WHEN, re.I)


def _cue_re(phrase: str) -> re.Pattern:
    words = r"\s+".join(re.escape(w) for w in phrase.split())
    if phrase == "bill":
        return re.compile(r"(?-i:\bbill\b)")  # never "Bill Gates"
    return re.compile(rf"(?<![\w'-]){words}(?![\w-])", re.I)


_CUES: dict[str, list[re.Pattern]] = {
    status: [_cue_re(p) for p in phrases] for status, phrases in STATUS_LEXICON.items()
}
_EXCLUSION_RES = {k: [re.compile(p, re.I) for p in v] for k, v in _EXCLUSIONS.items()}


def _excluded(status: str, text: str, m: re.Match) -> bool:
    for ex in _EXCLUSION_RES.get(status, ()):
        for e in ex.finditer(text):
            if e.start() <= m.start() < e.end() or m.start() <= e.start() < m.end():
                return True
    return False


def _window_before(text: str, pos: int, words: int = 4) -> str:
    before = re.split(r"[.!?;]\s", text[:pos])[-1]
    return " ".join(before.split()[-words:])


def _window_after(text: str, pos: int, words: int = 7) -> str:
    after = re.split(r"[.!?;](\s|$)", text[pos:])[0]
    return " ".join(after.split()[:words])


def _statuses(text: str) -> tuple[set[str], list[str]]:
    """Statuses in `text`, plus the cue phrases that produced them."""
    found: set[str] = set()
    cues: list[str] = []
    text = (text or "").replace("’", "'")
    for status, patterns in _CUES.items():
        for pattern in patterns:
            for m in pattern.finditer(text):
                if _excluded(status, text, m):
                    continue
                if status in REALISED:
                    before = _window_before(text, m.start())
                    clause = _month_may_as_june(re.split(r"[.!?;]\s", text[:m.start()])[-1])
                    timed = " ".join(clause.split()[-4:])
                    after = _window_after(text, m.end())
                    if _NEGATION_RE.search(before):
                        continue
                    # The time may come first: "Next month, we release the beta."
                    # "Soon after it launched" is the past, not a schedule.
                    if _FUTURE_MODAL_RE.search(timed) or _FUTURE_TIME_RE.search(after) \
                            or _FUTURE_TIME_RE.search(_SOON_AFTER_RE.sub("", timed)):
                        found.add("announced")
                        cues.append(f"{before} {m.group(0)} {after}".strip())
                        continue
                found.add(status)
                cues.append(m.group(0))
    return found, cues


def status_of(text: str) -> set[str]:
    """The statuses `text` asserts, from records.STATUS_WORDS (never "n/a";
    an empty set when nothing is asserted)."""
    return _statuses(text)[0]


def is_future(text: str) -> bool:
    """Does `text` place something in the future?"""
    t = (text or "").replace("’", "'")
    return bool(_FUTURE_RE.search(t)) or is_scheduled(t)


def is_scheduled(text: str) -> bool:
    """A present-tense release verb with a date: "launches in December".
    Ambiguous between scheduled and done (see _SCHEDULED_RE)."""
    t = (text or "").replace("’", "'")
    return any(not re.search(r"\blast\b", m.group(0), re.I)
               for m in _SCHEDULED_RE.finditer(t))


def _realised_cue(texts: Iterable[str]) -> str:
    for t in texts:
        found, cues = _statuses(t)
        if found & REALISED:
            for status, patterns in _CUES.items():
                if status not in REALISED:
                    continue
                for p in patterns:
                    m = p.search(t.replace("’", "'"))
                    if m and not _excluded(status, t, m):
                        return _window_before(t, m.start(), 3) + " " + m.group(0)
    return ""


def status_conflict(claimed_status: str, span_texts: Iterable[str], *,
                    claimed_text: str = "") -> str | None:
    """A problem when the source contradicts the claimed status, else None.

    `claimed_status` is one of records.STATUS_WORDS (a fact's status, or ""
    for a sentence); `claimed_text` is the claim's own wording, whose tense
    is read too. `span_texts` are the source spans to judge against.
    """
    if claimed_status and claimed_status not in STATUS_WORDS:
        return f"unknown status {claimed_status!r}"
    texts = [t for t in span_texts if t]
    text_status = status_of(claimed_text)
    claim = ({claimed_status} - {"n/a", ""}) | text_status
    plain = (claimed_text or "").replace("’", "'")
    base_future = bool(_FUTURE_RE.search(plain)) and not (text_status & REALISED)
    base_realised = bool(claim & REALISED) and not (
        claimed_status not in REALISED and base_future)
    # An ambiguous scheduled present reads both ways, unless the claim's own
    # status field says which it means.
    ambiguous = is_scheduled(plain)
    claim_future = base_future or (ambiguous and claimed_status not in REALISED)
    if ambiguous and claimed_status in ("announced", "proposed", "rumored"):
        claim_realised = False
    else:
        claim_realised = base_realised or ambiguous
    claim_hedged = bool(claim & HEDGES)

    src: set[str] = set()
    for t in texts:
        src |= status_of(t)
    src_future = any(is_future(t) for t in texts)
    src_realised = bool(src & REALISED)

    if claim_future and src_realised and not src_future:
        cue = _realised_cue(texts)
        return (f"the claim puts it in the future, but the source says it is "
                f"already out ({cue.strip()!r})")
    if claim_realised and not src_realised and (
            src_future or src & {"proposed", "rumored"}):
        said = sorted(src & {"announced", "proposed", "rumored"}) or ["future"]
        return (f"the claim says it is {'/'.join(sorted(claim & REALISED)) or 'out'}, "
                f"but the source only says {'/'.join(said)}")
    if ("rumored" in src and not src_realised
            and not any(_PAST_ANNOUNCE_RE.search(t) for t in texts)
            and not claim_hedged
            and (claim & {"announced", "available", "shipped"} or claim_future)):
        return ("the source reports this only as a rumor or leak; the claim "
                "states it as fact")
    return None


if __name__ == "__main__":
    assert status_of("Apple shipped macOS 26.2 last December.") == {"shipped"}
    assert "available" not in status_of("It will be available next month.")
    assert "available" not in status_of("It is not yet available in Europe.")
    assert "rumored" not in status_of("Grok leaked user data through prompts.")
    assert status_of("Today, we release QAD Q4_0 GGUFs.") == {"available"}
    assert "available" not in status_of("We will release the weights next month.")
    assert "available" not in status_of("Next month, we release the beta.")
    assert status_of("Soon after it launched, sales took off.") == {"available"}
    assert "available" not in status_of("The release adds a redesigned Control Center.")
    assert status_conflict("announced", ["Apple shipped macOS 26.2 last December."],
                           claimed_text="macOS 26.2 is arriving in December.")
    assert status_conflict("shipped", ["Apple shipped macOS 26.2 last December."],
                           claimed_text="Apple shipped macOS 26.2.") is None
    assert status_conflict("available", ["The model will be available next month."],
                           claimed_text="The model is available now.")
    assert status_conflict("announced", ["Apple reportedly plans to launch a foldable."],
                           claimed_text="Apple plans to launch a foldable.")
    assert status_conflict("rumored", ["Apple reportedly plans to launch a foldable."],
                           claimed_text="Apple reportedly plans a foldable.") is None
    print("status OK")
