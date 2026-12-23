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
  C. the claim asserts what the source only reports as a RUMOR;
  D. the claim says it was only PREVIEWED, and the source says the same
     thing was released then, with no pre-release stage or preview material
     (a trailer, first images) in sight (preview_conflict).
A source that merely does not mention status contradicts nothing.

hedge_upgrade() and hedge_dropped() refuse a claim that asserts what its
source only hedges: a modal made "will", "reportedly" made "officially",
"appears to be trying" made "is trying", "seemingly encouraged" made
"encouraged", "nearly doubled" made "doubled", "almost none" made "none",
and "within evaluation variance" dropped from a quality match. Pure.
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
                r"\blab\s+leaks?\b(?!\s+(?:theory|theories|hypothesis))",
                r"\bleak(?:ed|s|ing)?\s+(?:\w+\s+){0,2}(data|credentials|"
                r"passwords|information|records|keys|tokens|emails|prompts|"
                r"memory)\b",
                # Exfiltration, not a rumour: "Copilot leaked them to the
                # attacker-controlled server" read as a rumoured leak, and
                # rule C then refused a true sentence that said the exploit
                # "will instruct Copilot" (baseline 5, Copilot s3). Only by
                # WHERE it went: a pronoun object alone ("leaked them
                # online", "leaked it to a rival") is a press leak as often
                # as not, and a bare "server" is where leakers post ("posted
                # to a Discord server"). At most two words between, none a
                # participle, so "a leaked roadmap posted to" stays a leak.
                r"\bleak(?:ed|s|ing)?\b(?:\s+(?![\w'-]*ed\b)[\w'-]+){0,2}?\s+to\s+"
                r"(?:the\s+|an?\s+|their\s+|its\s+)?(?:[\w-]+\s+)?"
                r"(?:attacker|hacker|adversar|malicious|remote|external|third[- ]part)",
                # Speculative decoding: "approaches of speculation". The
                # "AI lab leak" above is an agent escaping its sandbox; the
                # lab-leak THEORY is still a hypothesis.
                r"\b(?:approach|method|technique|form|kind|type|variant|strateg)\w*"
                r"\s+(?:of|for)\s+speculation\b",
                r"\bspeculation\s+(?:length|depth|trees?|steps?|tokens?|budgets?|"
                r"windows?|heads?|rounds?)\b"),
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
# "Due to" gives a cause as often as a plan: "due to much more variance" deleted
# a true line in baseline 9. Only before one of these verbs does it accuse a
# line; whatever follows, it may clear one (_may_be_future).
_DUE_TO = r"due to(?= (?:be|begin|start|launch|ship|open|arrive|release|go|come|take|end)\b)"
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
    r"slated|scheduled (to|for)|" + _DUE_TO + r"|due (in|out|later|next)|arriving|arrives|"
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
                    reading = _realised_reading(text, m)
                    if reading is None:
                        continue
                    if reading == "announced":
                        found.add("announced")
                        cues.append(f"{_window_before(text, m.start())} {m.group(0)} "
                                    f"{_window_after(text, m.end())}".strip())
                        continue
                found.add(status)
                cues.append(m.group(0))
    return found, cues


def _realised_reading(text: str, m: re.Match) -> str | None:
    """How a realised cue at `m` reads: None when negated ("is not yet
    available"), "announced" when its time is later ("will be available
    next month"), else "realised"."""
    before = _window_before(text, m.start())
    clause = _month_may_as_june(re.split(r"[.!?;]\s", text[:m.start()])[-1])
    timed = " ".join(clause.split()[-4:])
    after = _window_after(text, m.end())
    if _NEGATION_RE.search(before):
        return None
    # The time may come first: "Next month, we release the beta."
    # "Soon after it launched" is the past, not a schedule.
    if _FUTURE_MODAL_RE.search(timed) or _FUTURE_TIME_RE.search(after) \
            or _FUTURE_TIME_RE.search(_SOON_AFTER_RE.sub("", timed)):
        return "announced"
    return "realised"


def status_of(text: str) -> set[str]:
    """The statuses `text` asserts, from records.STATUS_WORDS (never "n/a";
    an empty set when nothing is asserted)."""
    return _statuses(text)[0]


def is_future(text: str) -> bool:
    """Does `text` place something in the future?"""
    t = (text or "").replace("’", "'")
    return bool(_FUTURE_RE.search(t)) or is_scheduled(t)


def _may_be_future(text: str) -> bool:
    """is_future, or a "due to" that may be a plan ("due to hit shops")."""
    return is_future(text) or "due to" in (text or "").lower()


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


# ------------------------------------------------- previewed, but released
# Rule D. Baseline 5 planted "In May the FAA previewed a revised staffing
# target" where the cited span says "In May it released a revised 'full
# staffing target'"; FactCG scored it 0.88 and no rule read it, because
# "previewed" is neither future nor out. A preview is the stage BEFORE a
# release, so a claim that something was only previewed contradicts a source
# that says the same thing was released at the same time. Only that: the usual
# product cycle is preview then release, so the cited spans must not mention
# any pre-release stage at all, the two verbs must share their object, and the
# claim must name a time that is named beside the release (or the source must
# be the release itself, in the first person). "Announced" and
# "unveiled" are left out on purpose: writers use them for launches, and the
# sentence is usually true.
#
# "Teased" is left out too, and so is everything that is released AS the
# preview: releasing a trailer, first images or a short video IS teasing, so
# "Netflix teased the fifth season" against "Netflix released a trailer for
# the fifth season" is true, and a pre-release word anywhere in the cited
# spans silences the rule. "The same thing" means every content word of the
# claim's object is in the released object, names and version numbers whole:
# one shared generic word ("GPU", "Starlink") tied "previewed its Rubin GPU"
# to "launched its Blackwell Ultra GPU" in review.
_PREVIEW_CLAIM_RE = re.compile(
    r"\b(?:previewed|gave\s+(?:an?\s+)?preview\s+of)\b", re.I)
_RELEASE_VERB_RES = [_cue_re(p) for p in (
    "released", "launched", "published", "rolled out", "shipped",
    "we release", "we are releasing", "we're releasing",
    "we launch", "we are launching", "we're launching")]
_PRE_RELEASE_RE = re.compile(
    r"\b(?:preview\w*|teas(?:e|ed|es|er|ers|ing)|betas?|draft\w*|early\s+access|"
    r"unveil\w*|show(?:ed|s|ing|n)?\b|showcas\w*|demo(?:s|ed|ing|nstrat\w*)?\b|"
    r"reveal\w*|"
    r"introduc\w*|announc\w*|wwdc|i/o|keynote|prototyp\w*|sneak\s+peek|"
    r"first\s+look|early\s+look|ahead\s+of\s+(?:its|the)\s+(?:release|launch)|"
    # material released AS a preview
    r"trailers?|images?|footage|videos?|clips?|renders?|renderings?|glimpse\w*|"
    r"screenshots?|photos?|pictures?|concepts?|mock-?ups?|hint\w*|roadmaps?|"
    r"outlines?|excerpts?|samples?|preliminary|interim|"
    # or released to a few, which is how a preview is given
    r"testers?|trusted|limited|employees|insiders?|waitlists?|invit\w*|"
    r"red[- ]team\w*|alpha|experimental|canary|nightly|pilots?|trials?|testing)", re.I)
# Launches that are not releases: a rocket ("launched Starship V3 on its
# seventh test flight"), an inquiry, an attack.
_NOT_A_RELEASE_RE = re.compile(
    r"\blaunch(?:ed|es)?\b(?:\s+[\w'-]+){0,3}?\s+(?:satellites?|rockets?|missiles?|"
    r"probes?|spacecraft|crew|astronauts?|missions?|investigations?|inquir(?:y|ies)|"
    r"campaigns?|attacks?|offensives?|strikes?|raids?|lawsuits?|suits?|bids?|"
    r"appeals?|reviews?)\b|"
    r"\blaunch(?:ed|es)?\b[^.;!?]*?\b(?:from|flights?|orbit\w*|pad|lift-?off|"
    r"into\s+space|boosters?)\b", re.I)
_PASSIVE_BEFORE_RE = re.compile(r"\b(?:been|was|were|is|are|be|being)\s+(?:\w+\s+)?$", re.I)
_OBJECT_STOP = frozenset("""a an the of on in at to for from with by and or but as is are was
were be been being has have had its it this that these those their his her our your new
which who what when where while also now then today just only some all""".split())
# Where an object noun phrase ends ("a revised staffing target | calling
# for ..."). On the claim's side "of" does not end it ("the fifth season of
# Stranger Things" is one thing, and every word of it must be released); on
# the source's side it does, because what was released is the head ("an
# outline | of the AI bill", "the first images | of the film").
_NP_END = frozenset("""for from to in on at by with about as into during after before
alongside under over than that which who whom whose and or but while when where because
since through via across amid ahead including""".split())
_ANCHOR_RE = re.compile(
    r"\b(?:january|february|march|april|maymonth|june|july|august|september|"
    r"october|november|december|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|today|yesterday|tonight|(?:19|20)\d\d|"
    r"(?:last|this)\s+(?:week|month|year|spring|summer|fall|autumn|winter))\b", re.I)


def _anchors(text: str) -> set[str]:
    """The times `text` names; "May" only where it is the month."""
    t = _MONTH_MAY_RES[0].sub(lambda m: m.group(1) + "maymonth", text)
    for pattern in _MONTH_MAY_RES[1:]:
        t = pattern.sub(lambda m: "maymonth" + m.group(1), t)
    return {" ".join(a.lower().split()) for a in _ANCHOR_RE.findall(t)}


def _object_key(word: str) -> str:
    """A word as the object test compares it: a token carrying a digit
    whole ("18", "LFM2.5-2.6B", "Q4_0"), so a version is never matched by
    its family; a short capitalised token whole ("Model Y", "AI"); any
    other content word cut to five letters. "" for a stop word."""
    w = re.sub(r"^[^\w]+|[^\w]+$", "", word)
    lw = w.lower()
    if not lw or lw in _OBJECT_STOP:
        return ""
    if re.search(r"\d", lw) or (len(lw) <= 2 and w.isupper()):
        return lw
    return lw[:5] if len(lw) > 2 else ""


def _bare(word: str) -> str:
    return re.sub(r"^[^\w]+|[^\w]+$", "", word).lower()


def _object(text: str, m: re.Match, *, claim: bool) -> list[str]:
    """The object of the verb at `m`, as _object_key words in order: the
    subject when the verb is passive ("QAD Q4_0 GGUFs have been
    previewed"), else the noun phrase after it, ended by a preposition, a
    clause word or a participle ("target | calling for"), never by a
    gerund modifier ("staffing target"). For the claim it runs through
    "of" and, when passive, takes the whole subject; for the source it
    stops at "of" and keeps only the subject's last phrase, so a source
    can only ever offer fewer words."""
    if _PASSIVE_BEFORE_RE.search(text[:m.start()]):
        words = re.split(r"[.!?;:,]\s", text[:m.start()])[-1].split()
        aux = len(words) - 1
        while aux >= 0 and _bare(words[aux]) in _OBJECT_STOP:
            aux -= 1
        words = words[:aux + 1]
        if claim:
            words = words[-8:]
        else:
            bare = [_bare(w) for w in words]
            if "of" in bare:
                words, bare = words[:bare.index("of")], bare[:bare.index("of")]
            cut = max((i for i, b in enumerate(bare) if b in _NP_END), default=-1)
            words = words[cut + 1:]
        return [k for k in (_object_key(w) for w in words) if k]
    words = re.split(r"[.!?;:,](?:\s|$)", text[m.end():])[0].split()[:8]
    bare = [_bare(w) for w in words] + [""]
    out: list[str] = []
    for i, w in enumerate(words):
        if bare[i] in _NP_END or (not claim and bare[i] == "of"):
            break
        if len(bare[i]) > 5 and bare[i].endswith("ing") and (
                bare[i + 1] in _NP_END or bare[i + 1] in _OBJECT_STOP
                or not bare[i + 1] or bare[i + 1][0].isdigit()):
            break
        if (k := _object_key(w)):
            out.append(k)
    return out


def preview_conflict(claimed_text: str, span_texts: Iterable[str]) -> str | None:
    """Rule D: the claim says it was only previewed; a cited span says the
    same thing was released at the same time, and no cited span mentions
    any pre-release stage or preview material. None otherwise."""
    claim = (claimed_text or "").replace("’", "'")
    texts = [t.replace("’", "'") for t in span_texts if t]
    pm = _PREVIEW_CLAIM_RE.search(claim)
    if not pm or not texts or _NEGATION_RE.search(_window_before(claim, pm.start())):
        return None
    if status_of(claim) & REALISED or _may_be_future(claim):
        return None
    if any(_may_be_future(t) for t in texts):
        return None
    for t in texts:
        for pre in _PRE_RELEASE_RE.finditer(t):
            if not (pre.group(0).lower().startswith("draft") and _excluded("proposed", t, pre)):
                return None
    want = set(_object(claim, pm, claim=True))
    # One content word is not an identity ("previewed its chip").
    if len(want) < 2:
        return None
    times = _anchors(claim)
    for t in texts:
        if not times <= _anchors(t):
            continue
        for p in _RELEASE_VERB_RES:
            for m in p.finditer(t):
                if _excluded("available", t, m) or _realised_reading(t, m) != "realised":
                    continue
                if any(n.start() <= m.start() < n.end() for n in _NOT_A_RELEASE_RE.finditer(t)):
                    continue
                # With no time in the claim, "Apple previewed iOS 27" may be
                # about a preview months before "Apple released iOS 27 on
                # Monday". Only a launch post in the first person ("Today, we
                # release ...") leaves no earlier preview to describe.
                if not times and not m.group(0).lower().startswith("we"):
                    continue
                # Every word of the claim's object is in what was released,
                # and the claim names its head: "released iOS 27 release
                # notes" did not release what "previewed iOS 27" names.
                got = _object(t, m, claim=False)
                if got and want <= set(got) and got[-1] in want:
                    return (f"the claim says it was only {pm.group(0).lower()!r}, but "
                            f"the source says it was released "
                            f"({(_window_before(t, m.start(), 3) + ' ' + m.group(0)).strip()!r})")
    return None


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

    if claim_future and src_realised and not any(_may_be_future(t) for t in texts):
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
    return preview_conflict(claimed_text, texts)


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
    assert "rumored" not in status_of("Copilot leaked them to the attacker-controlled server.")
    assert "rumored" in status_of("An Apple employee leaked it to Bloomberg.")
    assert status_conflict("", ["In May it released a revised staffing target."],
                           claimed_text="In May the FAA previewed a revised staffing target.")
    assert status_conflict("", ["Apple released iOS 27 on Monday."],
                           claimed_text="Apple previewed iOS 27 in June.") is None
    print("status OK")


# ------------------------------------------------------------ hedge upgrades
# Baseline 4 caught 10 of 20 planted status flips, and the misses were nearly
# all one shape: the source HEDGES a verb and the sentence asserts it
# ("could raise" -> "will raise", "reportedly labeling" -> "officially
# labeled", "plans to review" -> "has already begun to review"). FactCG scored
# several above 0.5 and Granite called every one grounded: both read the
# proposition, and the proposition is the same. The test here is aligned on
# the VERB, so a hedge elsewhere in the span cannot convict an unrelated
# "will" (a span-wide hedge-vs-booster test flagged 11 true sentences of
# 2,640; aligned, none).

_HEDGE_MODALS = r"(?:could|might|may|can)"
_HEDGE_ADV = (r"(?:reportedly|allegedly|apparently|possibly|probably|potentially|"
              r"purportedly|supposedly)")
_FILL = r"(?:also\s+|potentially\s+|possibly\s+|eventually\s+|soon\s+|still\s+|now\s+)?"
_PLAN = (r"(?:plans?|planning|planned|aims?|aiming|intends?|intending|expects?|"
         r"expected|is set|are set|wants?|hopes?|hoping|seeks?|seeking|proposes?|proposed)")
_ATTRIBUTION_RE = re.compile(
    r"\b(?:report\w*|alleg\w*|according|said|says|claim\w*|sources?|believed|"
    r"appears?|apparently|purportedly|supposedly|suggest\w*)\b", re.I)
_SPEECH_BEFORE_RE = re.compile(
    r"\b(?:said|says|told|announced|stated|added|wrote|confirmed|explained|"
    r"argued|insisted|promised|warned)\b[^.;!?]*$", re.I)
_QUOTE_CHARS_RE = re.compile(r"[\"\u201c\u201d\u2018\u2019']")
_NOT_A_VERB = frozenset("been be to the a an his her its their that this".split())


def _plain(text: str) -> str:
    return _QUOTE_CHARS_RE.sub("", text or "")


def _verb(words: list[str]) -> str:
    """The verb phrase to align on: one word, or two after be/have/get."""
    w = words[0].lower()
    return " ".join(words[:2]).lower() if w in ("be", "have", "get") and len(words) > 1 else w


def _stem(word: str) -> str:
    """labeled / labeling / labels -> label: enough to align one verb."""
    return re.sub(r"(?:ing|ed|es|s)$", "", word.lower()) if len(word) > 5 else word.lower()


def _verb_re(v: str) -> str:
    head, _, rest = v.partition(" ")
    out = re.escape(_stem(head)) + r"\w*"
    return out + (r"\s+" + re.escape(_stem(rest)) + r"\w*" if rest else "")


def _hedged_modal(v: str, source: str) -> bool:
    """Does the source say could/might/may/can VERB? A "would" is hedged only
    outside reported speech: "she said it would be scrapped" is "will"."""
    if re.search(rf"\b{_HEDGE_MODALS}\s+(?:not\s+)?{_FILL}{_verb_re(v)}\b", source, re.I):
        return True
    for m in re.finditer(rf"\bwould\s+(?:not\s+)?{_FILL}{_verb_re(v)}\b", source, re.I):
        if not _SPEECH_BEFORE_RE.search(source[:m.start()]):
            return True
    return False


_SENT_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+")
_HEDGE_NEAR_RE = re.compile(rf"\b(?:{_HEDGE_ADV}|{_HEDGE_MODALS}|would|may|reported\w*|"
                            r"alleg\w*|said|says|according)\b", re.I)
_SUBJECT_STOP = frozenset("""have has had been being begun began begin that this these those
with from they their them will would also some more most than then into about after over
which where while there here what when were does done""".split())


def _root(word: str) -> str:
    """banned / banning / bans -> ban: _stem, then a doubled final consonant."""
    r = _stem(word)
    return r[:-1] if len(r) > 3 and r[-1] == r[-2] and r[-1] not in "aeiou" else r


def _content_words(text: str, verb_root: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", text.lower())
            if w not in _SUBJECT_STOP and not w.startswith(verb_root)}


def _said_plainly(v: str, claim: str, subject: str, hedged: str,
                  span_texts: Iterable[str], near: re.Pattern = _HEDGE_NEAR_RE) -> bool:
    """Do the spans also say VERB with no hedge, in a sentence that shares a
    content word with the claim's words before its verb AND shares more of
    the claim's content words than the hedged sentence does? Then the claim
    rests on that sentence, not the hedged one. Baseline 6 deleted "Schools,
    courts, restaurants and entertainment venues have begun banning Meta AI
    glasses", which the source says outright ("...schools, courts,
    restaurants, and entertainment venues, have begun to ban them"), because
    the NEXT span says the DEF CON hackers "reportedly banned" smart glasses.
    The same verb about the same company and a DIFFERENT event licenses
    nothing: "Apple acquired Beats in 2014" beside "Apple reportedly
    acquired the AI startup" shares only "Apple" with "Apple acquired the AI
    startup", where the hedged sentence shares all of it."""
    root = _root(v).lower()
    words = _content_words(subject, root)
    if not words:
        return False
    claim_words = _content_words(claim, root)
    bar = max(2, len(claim_words & _content_words(hedged, root)) + 1)
    verb = re.compile(rf"\b{re.escape(_root(v))}\w*\b", re.I)
    for text in span_texts:
        for sent in _SENT_SPLIT_RE.split(_plain(text)):
            sent_words = _content_words(sent, root)
            if not words & sent_words or len(claim_words & sent_words) < bar:
                continue
            for m in verb.finditer(sent):
                before = " ".join(re.findall(r"\S+", sent[:m.start()])[-3:])
                if not near.search(before):
                    return True
    return False


def _sentence_at(text: str, pos: int) -> str:
    """The sentence of `text` around offset `pos`."""
    start = 0
    for m in _SENT_SPLIT_RE.finditer(text):
        if m.start() >= pos:
            return text[start:m.start()]
        start = m.end()
    return text[start:]


def hedge_upgrade(claimed_text: str, span_texts: Iterable[str]) -> str | None:
    """Why the claim asserts what its source only hedges, or None.

    1. "will VERB" where the source says could/might/may VERB and never
       will VERB;
    2. "officially/definitely VERB" where the source says reportedly VERB;
    3. the source says "reportedly VERB", the claim has VERB and no hedge or
       attribution at all;
    4. "already" where the source only plans to VERB.
    """
    span_texts = list(span_texts)
    t = _plain(claimed_text)
    src = _plain(" ".join(span_texts))
    if not t.strip() or not src.strip():
        return None
    for m in re.finditer(rf"\b(will|is going to|are going to)\s+{_FILL}(\w+(?:\s+\w+)?)", t, re.I):
        v = _verb(m.group(2).split())
        if _hedged_modal(v, src) and not re.search(
                rf"\b(?:will|'ll|is going to|are going to|shall)\s+(?:not\s+)?{_FILL}{_verb_re(v)}\b",
                src, re.I):
            return f"the source hedges {v!r} with a modal; the sentence says {m.group(1)!r}"
    for m in re.finditer(r"\b(officially|definitely|certainly|formally)\s+(\w+)", t, re.I):
        v = m.group(2)
        if re.search(rf"\b{_HEDGE_ADV}\s+{_verb_re(v)}\b", src, re.I) \
                and not re.search(rf"\b{m.group(1)}\b", src, re.I):
            return f"the source only reports {v!r}; the sentence says {m.group(1)!r}"
    if not _ATTRIBUTION_RE.search(t) and not re.search(_HEDGE_ADV, t, re.I) \
            and not re.search(rf"\b(?:{_HEDGE_MODALS}|would)\b", t, re.I):
        for m in re.finditer(rf"\b({_HEDGE_ADV})\s+(\w+)", src, re.I):
            v = m.group(2)
            if v.lower() in _NOT_A_VERB:
                continue
            c = re.search(rf"\b{_verb_re(v)}\b", t, re.I)
            if c and not _said_plainly(v, t, t[:c.start()], _sentence_at(src, m.start()),
                                       span_texts):
                return (f"the source says {m.group(0)!r}; the sentence drops "
                        f"{m.group(1).lower()!r} and states it as fact")
    if re.search(r"\balready\b", t, re.I) and not re.search(r"\balready\b", src, re.I):
        for m in re.finditer(rf"\b{_PLAN}\s+to\s+(\w+)", src, re.I):
            if re.search(rf"\b{_verb_re(m.group(1))}\b", t, re.I):
                return f"the source says {m.group(0)!r}; the sentence says it has already happened"
    return None


# ------------------------------------------------------------ dropped hedges
# Baseline 7 planted a hedge drop in 24 stories and caught 3: "appears to be
# trying" said as "is trying", "seemingly encouraged" as "encouraged",
# "nearly doubled its prices" as "doubled its prices", "almost none of them"
# as "none of them". FactCG scored the true hedged lines and their mutants
# alike, and Granite called the mutants grounded. hedge_upgrade's rule 3
# looked only at "reportedly"-type adverbs and switched itself off whenever
# the line said "says", which nearly every line of a vendor post does; and a
# credit does not keep the speaker's own hedge ("OpenAI says the impact has
# been limited" for OpenAI's "appears to have been limited").
#
# Each rule aligns the hedge on the word it governs, as hedge_upgrade does.
# The constraints come from a replay of prototypes over every kept line of
# baselines 6 and 7: a noun after "appear to be" ("what appear to be
# screenshots") convicted "shared screenshots", and "appears to have been
# copied" convicted the attributive "the copied articles". So a participle
# after be needs a copula before it in the claim, a noun or adjective needs
# the copula AND the next word, a word used before a determiner's noun is
# never convicted, and the claim's subject must share a word with the hedged
# sentence's. A plain statement elsewhere in the article still licenses the
# line (_said_plainly), and a hedged duplicate never counts as plain.

_EPISTEMIC_SRC_RE = re.compile(
    r"\b(?P<cue>appears?|appeared|seems?|seemed)\s+to\s+(?:(?P<aux>be|have\s+been|have)\s+)?"
    r"(?P<art>(?:a|an|the)\s+)?(?P<w1>[a-z][\w-]*)(?:\s+(?P<w2>[a-z][\w-]*))?"
    r"|\b(?P<adv>seemingly|ostensibly|apparently)\s+(?P<a1>[a-z][\w-]*)(?:\s+(?P<a2>[a-z][\w-]*))?",
    re.I)
# What still hedges the claim: an epistemic word anywhere in it. A credit
# ("says", "according to", "reports") is not one.
_EPISTEMIC_KEPT_RE = re.compile(
    r"\b(?:appear\w*|seem\w*|apparent\w*|ostensib\w*|purported\w*|supposed\w*|reportedly|"
    r"alleged\w*|likely|unlikely|possibl\w*|probabl\w*|perhaps|maybe|may|might|could|would|"
    r"looks?\s+like|looked\s+like|looks?\s+to|suggest\w*|believ\w*|thinks?|thought|assess\w*|"
    r"estimat\w*|suspect\w*|presum\w*|unclear|unconfirmed|indicat\w*|evidently|reckon\w*|"
    r"guess\w*|purport\w*)\b", re.I)
_EPISTEMIC_NEAR_RE = re.compile(
    rf"{_HEDGE_NEAR_RE.pattern}|\b(?:appear\w*|seem\w*|ostensibl\w*|looks?\s+like)\b", re.I)
_COPULA = r"(?:is|are|was|were|be|been|being|has\s+been|have\s+been|had\s+been)"
_DETERMINERS = frozenset("the a an its their his her our your this that these those some any "
                         "every each no".split())
_IRREGULAR_PARTICIPLES = frozenset("""done made gone seen known shown taken given written built
held kept left lost paid sent sold told found thought brought bought caught taught run set put
cut hit hurt shut spread led met read won hidden stolen broken chosen spoken frozen driven
risen fallen grown thrown drawn worn torn sworn forgotten gotten begun become come overcome
had been""".split())
_IRREGULAR_PAST_OF = {"give": "gave", "take": "took", "make": "made", "come": "came",
                      "see": "saw", "get": "got", "go": "went", "do": "did", "know": "knew",
                      "find": "found", "become": "became", "leave": "left", "bring": "brought",
                      "hold": "held", "run": "ran", "lose": "lost", "keep": "kept",
                      "begin": "began", "tell": "told", "say": "said", "pay": "paid",
                      "send": "sent", "build": "built", "spend": "spent", "win": "won",
                      "fall": "fell", "grow": "grew", "rise": "rose", "think": "thought",
                      "feel": "felt", "mean": "meant", "write": "wrote", "buy": "bought",
                      "sell": "sold", "have": "had", "lead": "led", "draw": "drew"}
_FUNCTION_WORDS = frozenset("""to of in on at by for from with as and or but that than the a an
is are was were be been it its this these those""".split())


def _participle(word: str) -> bool:
    w = word.lower()
    return w in _IRREGULAR_PARTICIPLES or (len(w) > 4 and w.endswith(("ed", "en", "ing")))


def _forms(word: str) -> str:
    """A regex for the inflections of `word`, irregular pasts included."""
    w = word.lower()
    alts = [_verb_re(w)]
    if w in _IRREGULAR_PAST_OF:
        alts.append(re.escape(_IRREGULAR_PAST_OF[w]))
    return "(?:" + "|".join(alts) + ")"


def _content(word: str | None) -> bool:
    return bool(word) and len(word) >= 4 and word.lower() not in _FUNCTION_WORDS \
        and word.lower() not in _SUBJECT_STOP


def _attributive(claim: str, pos: int) -> bool:
    """Is the word at `pos` used before a noun, after a determiner ("the
    copied articles")?"""
    prev = re.findall(r"[A-Za-z]+", claim[:pos])[-1:]
    return bool(prev) and prev[0].lower() in _DETERMINERS


def _same_subject(claim_before: str, source_before: str, root: str) -> bool:
    return bool(_content_words(claim_before, root) & _content_words(source_before, root))


def _hedge_kept_or_plain(word: str, claim: str, pos: int, hedged: str,
                         article: list[str]) -> bool:
    return bool(_EPISTEMIC_KEPT_RE.search(claim)) or _said_plainly(
        word, claim, claim[:pos], hedged, article, near=_EPISTEMIC_NEAR_RE)


# "appear to" also means to show up to someone: "will appear to Plus
# subscribers first", "appears to all users", "appeared before the
# committee to answer questions". Only a verb after "to" makes it a hedge.
_NOT_AFTER_APPEAR_TO = frozenset("""all every each everyone everybody anyone anybody users user
people customers subscribers readers viewers visitors players members developers them him her
us me you some many most both few several any no""".split())
_APPEAR_BEFORE_RE = re.compile(
    r"\bappear\w*\s+(?:\w+\s+){0,3}?(?:before|in\s+court|in\s+front\s+of|at\s+(?:a|the)\s+hearing)\b"
    r"|\bbefore\s+(?:the\s+|a\s+)?(?:\w+\s+)?(?:committee|court|judge|congress|senate|panel|"
    r"lawmakers|parliament|jury|tribunal|commission|subcommittee)\b", re.I)
_CLAUSE_END_RE = re.compile(r"[,;:—–()]|\b(?:but|while|whereas|although|though|yet)\b", re.I)


def _object_words(text: str) -> list[str]:
    """The first content words after a predicate, up to its clause's end."""
    clause = _CLAUSE_END_RE.split(text, maxsplit=1)[0]
    return [w.lower()[:5] for w in re.findall(r"[A-Za-z][\w-]*", clause) if _content(w)][:3]


def _object_figures(text: str) -> set[str]:
    clause = re.split(r"[;:—–()]|,\s|\b(?:but|while|whereas|although|though|yet)\b",
                      text, maxsplit=1, flags=re.I)[0]
    return set(re.findall(r"\d[\d,.]*\d|\d", clause))


def _epistemic_drop(t: str, src: str, article: list[str]) -> str | None:
    for m in _EPISTEMIC_SRC_RE.finditer(src):
        start = m.start("cue") if m.group("cue") else m.start("adv")
        if re.search(r"(?:\bnot|n'?t|\bnever|\bno)\s+(?:\w+\s+)?$", src[max(0, start - 16):start], re.I):
            continue            # "does not appear to", "can't quite seem to": a hedge on a negation
        sent = _sentence_at(src, start)
        if m.group("cue") and not m.group("aux") and (
                m.group("art") or m.group("w1")[0].isupper()
                or m.group("w1").lower() in _NOT_AFTER_APPEAR_TO
                or (m.group("cue").lower().startswith("appear") and _APPEAR_BEFORE_RE.search(sent))):
            continue            # "appear to Plus subscribers": shown to them, not a hedge
        opens = [x.end() for x in _SENT_SPLIT_RE.finditer(src) if x.end() <= start]
        source_before = src[opens[-1] if opens else 0:start]
        if m.group("cue"):
            aux = " ".join((m.group("aux") or "").lower().split())
            w1, w2 = m.group("w1"), m.group("w2")
        else:
            aux, w1, w2 = "adverb", m.group("a1"), m.group("a2")
        if w1.lower() in _NOT_A_VERB or w1.lower() in ("have", "been", "being", "not") \
                or w1.lower().endswith("ly"):
            continue
        if aux in ("be", "have been"):
            if _participle(w1):
                pat = rf"\b{_COPULA}\s+(?:\w+ly\s+|not\s+|also\s+|still\s+|now\s+)?{_forms(w1)}\b"
            elif w2:
                pat = (rf"\b{_COPULA}\s+(?:(?:a|an|the)\s+)?{re.escape(w1)}\s+{re.escape(w2)}\b")
            else:
                continue
        elif aux == "have":
            if not _participle(w1):
                continue
            pat = rf"\b(?:has\s+|have\s+|had\s+)?{re.escape(w1)}\b"
        else:   # "appears to contain", "seemingly encouraged"
            pat = rf"\b{_forms(w1)}\b"
        if _content(w2) and not (aux in ("be", "have been") and not _participle(w1)):
            pat += rf"(?:\s+[\w-]+)?\s+{re.escape(w2)}\b"
        for c in re.finditer(pat, t, re.I):
            word_at = c.start() + (len(c.group(0)) - len(c.group(0).lstrip()))
            verb = re.search(rf"{_forms(w1)}|{re.escape(w1)}", c.group(0), re.I)
            vpos = c.start() + (verb.start() if verb else 0)
            if _attributive(t, vpos) or re.search(r"\bto\s+$", t[:vpos], re.I):
                continue
            if not _content(w2) and not _same_subject(t[:word_at], source_before, _root(w1)):
                continue
            said_obj = _object_words(src[m.end():])
            claim_obj = _object_words(t[c.end():])
            if said_obj and claim_obj and not set(said_obj) & set(claim_obj):
                continue        # "the first seems to have come from Iran, the second from Russia"
            said_fig, claim_fig = _object_figures(src[m.end():]), _object_figures(t[c.end():])
            if said_fig and claim_fig and not said_fig & claim_fig:
                continue        # "apparently scored 80%" says nothing of a line's "scored 70%"
            said = verb.group(0) if verb else w1
            if _hedge_kept_or_plain(said, t, vpos, sent, article):
                continue
            cue = m.group("cue") or m.group("adv")
            return (f"the source says {' '.join(m.group(0).split())!r}; the sentence drops "
                    f"{cue.lower()!r} and states it as fact")
    return None


# "nearly doubled its prices", "almost none of them": an approximator on a
# word, matched on the word AND the one after it, downward only (a dropped
# "more than doubled" leaves a weaker claim, not a wrong one).
_NEAR_WORD_RE = re.compile(
    r"\b(?P<h>nearly|almost|close\s+to|just\s+under|not\s+quite|virtually|practically)\s+"
    r"(?P<w>doubl\w*|tripl\w*|quadrupl\w*|halv\w*|twice|thrice|\w+fold|none|half)"
    r"\s+(?P<n>[\w-]+)", re.I)
# A downward hedge the claim may keep in other words: "fewer than half" for
# "nearly half".
_APPROX_BEFORE_RE = re.compile(
    r"\b(?:nearly|almost|about|around|roughly|approximately|near|close\s+to|some|more\s+than|"
    r"less\s+than|fewer\s+than|over|under|below|just|virtually|practically|not\s+quite|"
    r"not\s+even|short\s+of|shy\s+of|barely|upwards\s+of|more|less|fewer)\s+(?:\w+\s+)?$", re.I)


def _word_stem(word: str) -> str:
    w = word.lower()
    for stem in ("doubl", "tripl", "quadrupl", "halv"):
        if w.startswith(stem):
            return stem
    return w


def _near_word_drop(t: str, src: str, article: list[str]) -> str | None:
    for m in _NEAR_WORD_RE.finditer(src):
        w, nxt = m.group("w"), m.group("n")
        # Matched on what is doubled ("nearly doubled its PRICES"), not on
        # the word after the verb: "doubled its revenue" is another claim.
        obj = _object_words(src[m.start("n"):])[:1]
        if obj:
            pat = re.compile(rf"\b{re.escape(_word_stem(w))}\w*(?:\s+[^\s,;:.]+){{0,4}}?\s+"
                             rf"{re.escape(obj[0])}\w*", re.I)
        else:
            pat = re.compile(rf"\b{re.escape(_word_stem(w))}\w*\s+{re.escape(nxt)}\b", re.I)
        hits = [c for c in pat.finditer(t) if not _APPROX_BEFORE_RE.search(t[max(0, c.start() - 40):c.start()])]
        if not obj:
            opens = [x.end() for x in _SENT_SPLIT_RE.finditer(src) if x.end() <= m.start()]
            source_before = src[opens[-1] if opens else 0:m.start()]
            hits = [c for c in hits if _same_subject(t[:c.start()], source_before, _word_stem(w))]
        if not hits:
            continue
        flat = any(not _APPROX_BEFORE_RE.search(a[max(0, x.start() - 40):x.start()])
                   for a in map(_plain, article) for x in pat.finditer(a))
        if flat:
            continue
        return (f"the source says {' '.join(m.group(0).split())!r}; the sentence drops "
                f"{' '.join(m.group('h').lower().split())!r}")
    return None


# "match Q5_K_M quality within evaluation variance": the qualifier is the
# claim. Bound to the predicate and its object, so the same article's
# unqualified "match Q4_K_M quality" for other checkpoints licenses nothing.
_VARIANCE_RE = re.compile(
    r"\bwithin\s+(?:the\s+)?(?:[\w-]+\s+){0,2}(?:variance|noise|margin\s+of\s+error|error\s+bars?)\b",
    re.I)
_MATCH_RE = re.compile(r"\b(match(?:es|ed|ing)?|equal(?:s|led|ed|ling|ing)?)\s+([\w.-]+)", re.I)
_QUALIFIED_RE = re.compile(
    r"\b(?:variance|noise|margin|within|comparabl\w*|roughly|approximately|essentially|"
    r"effectively|statistically|on\s+par|nearly|almost|close\s+to|about|around|similar)\b", re.I)


def _qualifier_drop(t: str, src: str, article: list[str]) -> str | None:
    for sent in _SENT_SPLIT_RE.split(src):
        q = _VARIANCE_RE.search(sent)
        if not q:
            continue
        for p in _MATCH_RE.finditer(sent[:q.start()]):
            obj = p.group(2).rstrip(".,")
            pat = re.compile(rf"\bmatch\w*\s+{re.escape(obj)}\b|\bequal\w*\s+{re.escape(obj)}\b", re.I)
            for c in pat.finditer(t):
                clause = re.split(r"[;,]", t[c.start():])[0]
                if _QUALIFIED_RE.search(clause) or _QUALIFIED_RE.search(t[max(0, c.start() - 30):c.start()]):
                    continue
                plain = any(pat.search(s) and not _VARIANCE_RE.search(s)
                            and not _QUALIFIED_RE.search(s)
                            for a in article for s in _SENT_SPLIT_RE.split(_plain(a)))
                if plain:
                    continue
                return (f"the source says {' '.join((p.group(0) + ' ... ' + q.group(0)).split())!r}; "
                        f"the sentence drops {' '.join(q.group(0).split())!r}")
    return None


def hedge_dropped(claimed_text: str, span_texts: Iterable[str],
                  article_texts: Iterable[str] = ()) -> str | None:
    """Why the claim states as fact what its source hedges with "appears
    to", "seems to", "seemingly", "apparently", a downward "nearly" on a
    multiple or quantifier, or "within evaluation variance"; or None.

    `span_texts` are the spans the hedge must be in (the citation window);
    `article_texts` are where a plain statement of the same claim is looked
    for (the whole article: it licenses the line). Not switched off by a
    credit: "X says" does not keep X's own hedge."""
    span_texts = list(span_texts)
    t = _plain(claimed_text)
    src = _plain(" ".join(span_texts))
    if not t.strip() or not src.strip():
        return None
    article = list(article_texts) or span_texts
    return (_epistemic_drop(t, src, article) or _near_word_drop(t, src, article)
            or _qualifier_drop(t, src, article))


if __name__ == "__main__":
    assert hedge_dropped("OpenAI says the impact has been limited.",
                         ["The operation's impact appears to have been limited."])
    assert hedge_dropped("The impact was likely limited.",
                         ["The operation's impact appears to have been limited."]) is None
    assert hedge_dropped("One provider doubled its prices.", ["One provider nearly doubled its prices."])
    assert hedge_dropped("Sharing screenshots of offers.",
                         ["Sharing what appear to be screenshots of offers."]) is None
    print("hedge_dropped OK")
