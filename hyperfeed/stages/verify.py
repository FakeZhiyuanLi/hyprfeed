"""Verification: every written sentence is checked against the SOURCE spans.

Steps, per round (verify_variant runs at most two rounds):

  1. Deterministic. checks.sentences.check_sentence on the headline (as a
     fact sentence citing every bullet's facts), each bullet and each spoken
     sentence; checks.prose.story_problems on the spoken story. A headline
     usually restates the OPENING sentence, whose facts the bullets may not
     cite, so it is also checked (steps 1 to 4) as citing the opening
     sentence's facts, and it passes when either citation passes in full.
     Each check keeps its narrow premise: citing both at once let three of
     seven false headlines through, because FactCG grows lenient as the
     premise grows.
  2. Decontextualise. One batched model call rewrites each sentence with a
     pronoun or demonstrative subject into a standalone statement, using the
     sentence before it, and classifies it as claim or judgment. The rewrite
     is used ONLY for checking; the spoken text is unchanged. v1 shipped
     "That is a research demo" after a sentence saying the system was in full
     production: it reads as framing and asserts a contradicting fact.
     Judgment survives resolution and stays judgment. Every context and
     transition sentence is classified too (the type is the writer's own
     label, so it cannot exempt a claim). One that resolves to a claim
     cites nothing, so step 3 checks it against RETRIEVED source sentences
     at config.CONTEXT_CLAIM_SUPPORTED; below that it is blocking. (Every
     such claim used to be blocking outright, and 51 of 58 were true.) A
     spoken sentence that OPENS on a pronoun has no antecedent and is
     blocking (opening_pronoun).
     A rewrite is itself checked before it is used. One that puts in a name
     no earlier story sentence writes is rejected (baseline 5 resolved
     "She", meaning Nandy, to "Kiir" and to "Kemi Badinos", and FactCG then
     deleted three true sentences for a subject nobody said). So is one that
     leaves a pronoun subject in place when there is a line before it (the
     Stanford "That is a decline, not a gain." came back unchanged as
     judgment and passed against the half of its fact that said "fallen").
     So is one that changes anything but the pronoun or demonstrative
     subject (changed_predicate, changed_beyond_subject): baseline 6
     rewrote that same line as "A 105% increase is a gain, not a
     decline.", every word still present, and it passed; and a rewrite of
     "the technology" to a wrong named technology passed the name check
     because the story named it earlier.
     A rejected item is sent back ONCE in a batched retry with the problem
     as data. If the retry fails too, the sentence is scored with the
     nearest earlier FACT line prepended (a judgment line would be scored
     as part of the claim), against the premise of both lines' facts, and
     with the spoken sentence alone, the lower score standing
     (decontext_fallback): a hallucinated subject never decides a verdict,
     and neither does an unresolved one. An accepted retry's premise also
     gets the span that first names a subject it took from lines back.
  3. FactCG on every fact sentence, bullet and the headline. The premise is
     the cited facts' spans +/- config.CITATION_WINDOW, joined in source order,
     NEVER the fact sheet (v1's report laundered a wrong name into "verified"
     notes). The claim is the decontextualised text; if the rewrite changed
     more than the subject (decontext_drift), the spoken text is scored too
     and the lower score stands. (Step 2 now rejects such a rewrite, so this
     is a second line of defence.)
  4. Granite Guardian on FactCG fails and on scores inside
     config.FACTCG_BORDERLINE, while the nightly budget lasts. When Granite
     runs its verdict is final: unsupported if FactCG failed and Granite
     agrees, or if Granite fails a borderline pass. With the budget spent,
     FactCG's verdict stands and the verdict says "granite_skipped_budget".
     One exception: Granite may not overrule a FactCG FAIL on a sentence
     that credits its claim to a party its cited spans do not credit
     (checks.credit, advisory, verdicts["credit_swap"]). Granite reads a
     credit frame as decoration: all eight wrong rescues in baseline 6's 146
     put a claim on the wrong party or changed its scope.
  5. Speaker context (fix7/premise, _with_context). A line that fails on
     entailment ALONE, when it credits the publisher by name or its premise
     speaks as we outside a quotation, is scored once more with the byline
     (and who we is) in front of its premise. FactCG AND Granite must both
     pass it. A second look only: no line that passes today is touched. The
     preceding line is never put in a premise: every way of adding it that
     was measured lent support to labelled-false lines.
  6. Causal links (fix7/premise, _check_causal_links). A passing fact line
     that joins two things with a causal connective (an opening "Because X,
     Y" included) whose two sides no source sentence holds together, each
     side known by its rarest article words, is asked about in one batched
     model call; "not_stated" is the blocking defect causal_link.

The frame (fix7/frame). A story whose source is one party's own account is
spoken under a fixed sentence that says so (Variant.frame, checks.spoken):
every spoken line with no credit of its own has its credit checks read with
the frame in front, a line in someone else's voice that names no one is
recorded (frame_speaker_unnamed), and the frame is put in front of the first
fact sentence that survives, AFTER deletion, so a deleted opening never takes
it along. A time relative to the article's day (deictic_time: tomorrow, this
week, the week before last) is recorded and nothing else: it never blocks or
deletes a line, and no repair is asked about it. Taking such a time out made
false standing statements of true lines ("The museum offers free entry this
weekend"). A surname credited before
any surviving line gives the full name, and a claim of the frame's party
that follows someone else's without naming it again, are recorded in detail
(surname_unintroduced, frame_return_unnamed). So is an allegation that ships
with no response although the facts carry one (response_missing): the writer
asks for it, and a deletion here can take it away (the fix7/frame trial's
ProPublica story lost the senator's denial for an "in an email" the source
never says).

A hole where a name was (name_dropped: "at a facility in.") asks for the
repair and bars a Granite rescue of a line FactCG failed. It deletes nothing
itself: a line that passes ships with the advisory recorded. A repair that
makes a hole is a failed repair of that line: the line before the repair
comes back and is re-checked, so it is deleted if it still fails.

The headline. The repair schema sets no length limit: a schema maxLength
makes the model stop AT the limit, mid-word (baseline 6 shipped "...on $500
billion in compute-as-"). An over-long repaired headline is a failed repair
of that field and the previous headline is kept (and re-checked). A headline
that stops mid-phrase at the length limit (headline_cut, from any path: the
writer's schema still sets one) is a blocking defect, repaired or replaced
like any other. A headline the page would show twice, because a bullet says
the same, takes that bullet off the list (its record kept in detail, and
never the last verified bullet): nothing is deleted, the line is still on
the page once.

Then ONE informed repair: every blocking defect is sent to the model as DATA
next to the draft (never phrased as text to copy), the reply must survive a
prompt-echo check, and steps 1-6 re-run on it. Whatever still fails is
deleted (deleted=True, delete_reason); a pronoun-subject sentence whose
antecedent was deleted is deleted with it, because its spoken referent just
changed, unless it still resolves without that line (antecedent_survives:
an expletive "It is unclear ...", a rewrite whose subject is the first name
of the kept line before, or a passed rewrite that only names the pronoun's
referent, already named in a kept line, which is then spoken instead).
Fewer than config.MIN_FACT_SENTENCES surviving fact sentences drops the
variant as "unverifiable".

Correctness fails CLOSED: a failed decontext call blocks the sentences it
should have resolved, an opening pronoun with no line before it blocks, the
fallback keeps the lower of its two scores, an empty premise is
unsupported, and a story-level
blocking defect that cannot be pinned to a sentence drops the variant.
Verifier and transport errors propagate: a story that could not be checked
must not look like one that passed.

Decontextualisation and repair live HERE, not in their own stages, because
stages never import each other (tests/test_architecture.py rule 5).
"""

from __future__ import annotations

import copy
import difflib
import json
import re
from dataclasses import dataclass, field
from collections.abc import Sequence
from typing import Any, Callable

from hyperfeed import config
from hyperfeed.checks.spoken import OPENERS as _OPENERS
from hyperfeed.checks.spoken import PRONOUNS as _PRONOUNS
from hyperfeed.checks.spoken import has_pronoun_subject
from hyperfeed.providers import gateway, verifiers
from hyperfeed.records import (BYLINE_SPAN_ID, SENTENCE_TYPES, Fact, Sentence, Span, Variant,
                               fact_voice)

DECONTEXT_PURPOSE = "repair"
REPAIR_PURPOSE = "repair"
CAUSAL_PURPOSE = "repair"
HEADLINE_MAX_CHARS = 120
MAX_BULLETS = 3
# A defect detail this long or longer, found verbatim in repaired text, means
# the model copied the checker's words into the story (prompt echo).
ECHO_MIN_CHARS = 20

BAD_OUTPUT = (gateway.SchemaViolation, gateway.BadJSON, gateway.Truncated,
              gateway.SchemaNotEnforced)

PASS, FAIL = "pass", "fail"
SUPPORTED, UNSUPPORTED = "supported", "unsupported"
CLAIM, JUDGMENT = "claim", "judgment"

# checks.spoken.has_pronoun_subject with a fronted phrase that READS as one
# ("In March, it ships."): it opens on a preposition, a time word or a
# subordinator. The broad form also takes "Harvey introduced Harvey Tenet,"
# as fronted and "its" as the subject, which is harmless where it only
# routes a sentence to the model, and deleted three true opening sentences
# where it decided alone.
_FRONTED_STRICT = (r"(?:(?:in|on|at|after|before|during|since|until|by|for|with|without|"
                   r"despite|according to|earlier|later|last|this|next|when|while|"
                   r"although|though|because|as|if|once|unlike|under|over|following|"
                   r"amid|among|today|yesterday|separately|overall|so far|in short)\b"
                   r"[^,;:.!?]{0,80},\s*)?")
_OPENING_PRONOUN_RE = re.compile(rf"^\W*{_FRONTED_STRICT}{_OPENERS}{_PRONOUNS}\b",
                                 re.IGNORECASE)
_AUXILIARIES = frozenset("is are was were has have had will would can could may might must "
                         "should does did says said".split())


def opening_pronoun_alone(text: str) -> bool:
    """Is an OPENING sentence's subject a pronoun, decided without the model?

    Yes for "It ships.", "In March, it ships.", "Priced at $999, it ships."
    (review: those must never reach the model, which returns an unresolved
    opener unchanged and lets it ship). No when what comes before the comma is
    a clause of its own, so the pronoun belongs to an appositive or a second
    clause ("Harvey introduced Harvey Tenet, its first...", "Meta's glasses
    are selling, and that growth..."), or when a demonstrative is a
    determiner ("This week, Apple shipped..."). Those go to the model."""
    t = text.replace("\u2019", "'")
    if not has_pronoun_subject(t):
        return False
    m = _OPENING_PRONOUN_RE.match(t)
    if m:
        word = m.group(0).split()[-1].lower() if m.group(0).split() else ""
        return not (word in ("this", "that", "these", "those")
                    and re.match(r"\s+(?:[\w'-]+\s+){0,2}[\w'-]+,", t[m.end():]))
    before = t.split(",", 1)[0].split()
    clause = any(w.lower().strip(".'") in _AUXILIARIES for w in before[1:]) or any(
        before[i].lower().endswith("ed") and before[i - 1][:1].isupper()
        for i in range(1, len(before)))
    return not clause


# Words the decontext rewrite may drop or add without changing the claim.
_STOPWORDS = frozenset("""
a an the of on in at to for from with by and or but as is are was were be been
being has have had will would can could may might should shall do does did
also just now then so that which who whom
""".split())
_PRONOUN_WORDS = frozenset("""
it its this that these those they their them he his she her such latter former
both neither
""".split())
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.,'][a-z0-9]+)*")


def _content_tokens(text: str) -> set[str]:
    out = set()
    for tok in _TOKEN_RE.findall((text or "").lower().replace("’", "'")):
        base = tok.split("'", 1)[0]  # it's -> it, arm's -> arm
        if base in _PRONOUN_WORDS or base in _STOPWORDS:
            continue
        out.add(base)
    return out


def decontext_drift(spoken: str, standalone: str) -> list[str]:
    """Content words of the spoken sentence that its standalone rewrite lost.

    The rewrite may only replace the subject. One that changes a figure or a
    word ("It costs $4,000." rewritten as "The arm costs $4,200.") would let
    the checker verify a sentence nobody will hear."""
    return sorted(_content_tokens(spoken) - _content_tokens(standalone))


# What a faithful rewrite may replace: the pronoun or demonstrative itself
# (and its contracted forms), a determiner or discourse connective beside it,
# and nothing else.
_SUBJECT_WORDS = _PRONOUN_WORDS | frozenset("it's that's they're he's she's".split())
# Words that open a noun phrase whose head a rewrite may replace whole
# ("That data" -> "The user's name, location and chat history").
_DEMONSTRATIVES = frozenset("this that these those its their his her such both neither".split())
_FILLER_WORDS = frozenset("a an the".split())
_CONNECTIVES = frozenset("and but so yet also then however meanwhile too".split())
# Never part of a subject phrase: an auxiliary, a modal or a negation.
_PREDICATE_WORDS = frozenset("""is are was were be been being has have had will would can
could may might must should shall do does did not no never nor without only isn't aren't
wasn't weren't hasn't haven't hadn't won't wouldn't can't couldn't don't doesn't didn't""".split())
_AGREEMENT = frozenset({("is", "are"), ("was", "were"), ("has", "have"), ("does", "do")})
_SUB_TOKEN_RE = re.compile(r"[a-z0-9]+(?:['.,][a-z0-9]+)*")


def _sub_tokens(text: str) -> list[str]:
    return _SUB_TOKEN_RE.findall((text or "").lower().replace("\u2019", "'").replace("\u2018", "'"))


def _pronouns_only(a: list[str], b: list[str]) -> list[str]:
    """Aligned token by token: every change replaces pronouns (with a
    determiner or connective beside them), or only drops or adds a
    determiner or connective. Takes several substitutions in one line
    ("It said its revenue rose." -> "Harbor said Harbor's revenue rose.")."""
    loose = _FILLER_WORDS | _CONNECTIVES
    out: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        old, new = a[i1:i2], b[j1:j2]
        if old and any(t in _SUBJECT_WORDS for t in old) and all(t in _SUBJECT_WORDS | loose
                                                                  for t in old):
            continue
        if all(t in loose for t in old) and all(t in loose for t in new):
            continue
        out += [t for t in old if t not in loose] or ["+" + t for t in new if t not in loose]
    return out


def _one_subject_phrase(a: list[str], b: list[str]) -> bool:
    """With the longest common prefix and suffix stripped (the verb right
    after the subject may change its agreement: "That suggests" -> "The
    similarities suggest"), what is left of the spoken sentence is one
    pronoun, or a demonstrative and up to three words of its noun phrase
    that the rewrite keeps, in order ("That gap" -> "The gap in employment
    for workers aged 22 to 25"), after any determiner or connective."""
    n = min(len(a), len(b))
    p = 0
    while p < n and a[p] == b[p]:
        p += 1
    s = 0
    while s < n - p and a[-1 - s] == b[-1 - s]:
        s += 1
    if s < n - p and len(a) - 1 - s > p:
        x, y = a[-1 - s], b[-1 - s]
        if (x, y) in _AGREEMENT or (y, x) in _AGREEMENT or x == y + "s" or y == x + "s":
            s += 1
            while s < n - p and a[-1 - s] == b[-1 - s]:
                s += 1
    ra, rb = a[p:len(a) - s], b[p:len(b) - s]
    k = 0
    while k < len(ra) and ra[k] in _FILLER_WORDS | _CONNECTIVES:
        k += 1
    if k == len(ra) or ra[k] not in _SUBJECT_WORDS:
        return False
    rest = ra[k + 1:]
    # The kept noun phrase must also keep its ORDER in the rewrite: "That beat
    # Google's Pixel" -> "Google's Pixel beat the iPhone 17" has every word
    # and reverses who beat whom.
    kept = [t for t in rest if t not in _FILLER_WORDS | _CONNECTIVES]
    it = iter(rb)
    return not rest or (ra[k] in _DEMONSTRATIVES and len(rest) <= 3 and all(
        t not in _PREDICATE_WORDS and (t in rb or t in _FILLER_WORDS | _CONNECTIVES)
        for t in rest) and all(t in it for t in kept))


def changed_beyond_subject(spoken: str, standalone: str) -> list[str]:
    """What the rewrite changed besides its pronoun or demonstrative subject:
    spoken tokens it replaced or dropped, and "+token" for one it inserted.
    [] when it only substituted the subject.

    Accepted when either reading holds (case and punctuation ignored):
    every change replaces pronouns (_pronouns_only), or the only change is
    one subject phrase in front of an unchanged predicate
    (_one_subject_phrase). Baseline 6 rewrote "That is a decline, not a
    gain." as "A 105% increase is a gain, not a decline.": decontext_drift
    compares token SETS and every word was still there, so the flipped
    predicate passed. Rejected too: a definite description resolved to a
    name ("the technology" -> a wrong named technology, the CNBC control),
    a modifier added to the subject, a reordered sentence. Each costs a
    retry and, at worst, the faithful fallback."""
    a, b = _sub_tokens(spoken), _sub_tokens(standalone)
    if a == b:
        return []
    out = _pronouns_only(a, b)
    if not out or _one_subject_phrase(a, b):
        return []
    # A fronted phrase the rewrite moved whole ("In interviews with the
    # FBI, he asserted..." -> "Martin Kao, in interviews with the FBI,
    # asserted..."): compare the two without it.
    head = (spoken or "").split(",", 1)[0]
    fronted = _sub_tokens(head)
    if "," in (spoken or "") and 0 < len(fronted) <= 15 and has_pronoun_subject(spoken) \
            and not _SUBJECT_WORDS & set(fronted):
        k = len(fronted)
        at = next((i for i in range(len(b) - k + 1) if b[i:i + k] == fronted), None)
        if at is not None:
            a2, b2 = a[k:], b[:at] + b[at + k:]
            if not _pronouns_only(a2, b2) or _one_subject_phrase(a2, b2):
                return []
    return out


_NAME_TOKEN_SPLIT = re.compile(r"[\s\-\u2010\u2011]+")


def _token_written(text: str, token: str) -> bool:
    """Is one name token written in `text`, allowing a plural on either side
    ("GGUF" for "GGUFs")?"""
    from hyperfeed.checks import names
    forms = [token, token + "s"] + ([token[:-1]] if token.lower().endswith("s") and len(token) > 3 else [])
    return any(names.mentions(text, f) for f in forms)


def unsourced_names(spoken: str, standalone: str, earlier: Sequence[str]) -> list[str]:
    """Names the decontext rewrite put in that neither the spoken sentence nor
    any EARLIER story sentence writes.

    The antecedent of a pronoun is something the listener has already heard,
    so a subject named nowhere before is not a resolution: baseline 5
    resolved "She" (Nandy, named in the line before) to "Kiir", a name the
    article never uses, and to "Kemi Badinos", a garbling of a politician
    the story names only LATER. The source is deliberately not consulted:
    a name it uses but the story has not yet said is still the wrong
    antecedent ("Kemi Badenoch", spelled right, would have failed FactCG
    just the same). Compared token by token, because the name extractor
    runs adjacent capitals together ("The Harvey-Engram partnership",
    "DSpark GPU numbers") where each token is in the line before."""
    from hyperfeed.checks import names
    context = " ".join([spoken, *earlier])
    out = []
    for name in names.names_in(standalone):
        if names.mentions(spoken, name):
            continue
        if any(t and not _token_written(context, t) for t in _NAME_TOKEN_SPLIT.split(name)):
            out.append(name)
    return out


def _opens_on_pronoun(text: str) -> bool:
    """opening_pronoun_alone, plus a demonstrative followed by an auxiliary.

    opening_pronoun_alone reads "That is a decline, not a gain." as a
    determiner phrase ending in a comma ("This week, Apple shipped") and
    says no; a demonstrative followed by "is", "was", "has"... is the
    subject. Only routes a rewrite to the retry; it decides no verdict."""
    t = (text or "").replace("\u2019", "'")
    if opening_pronoun_alone(t):
        return True
    m = _OPENING_PRONOUN_RE.match(t)
    following = t[m.end():].split() if m else []
    return bool(following) and following[0].lower().strip(",.;:") in _AUXILIARIES


def _kept_opening_pronoun(spoken: str, standalone: str) -> bool:
    """Does the rewrite still open on the very pronoun or demonstrative the
    spoken sentence opens on?

    _opens_on_pronoun reads a demonstrative, a lexical verb and a comma
    ("That marks a decline, not a gain.") as a determiner phrase and says
    no, so the review's rewordings of the Stanford line ("This marks",
    "That means", "That represents") were never retried. Asking whether the
    model left the opening word in place needs no grammar. It also takes a
    real determiner phrase left alone ("This week, Apple shipped"): measured
    over every stored rewrite, that routes 5 more to the retry, against 70
    for "the rewrite is unchanged and has_pronoun_subject", which takes
    every second-clause "it" behind a named subject."""
    a = _OPENING_PRONOUN_RE.match((spoken or "").replace("\u2019", "'"))
    b = _OPENING_PRONOUN_RE.match((standalone or "").replace("\u2019", "'"))
    if not (a and b and a.group(0).split() and b.group(0).split()):
        return False
    return a.group(0).split()[-1].lower() == b.group(0).split()[-1].lower()


def _norm_line(text: str) -> str:
    return " ".join((text or "").replace("\u2019", "'").split())


def carried_lines(spoken: str, standalone: str, earlier: Sequence[str]) -> list[str]:
    """Earlier story lines the rewrite carries whole and the spoken sentence
    does not.

    A live retry returned "It is unclear quite how many attempts..." as the
    previous line followed by the sentence. Nothing else rejected it, and
    FactCG scored both lines against the sentence's own facts alone, which
    never mention the first: 0.02, and a line the old code kept was deleted.
    Verbatim and whole, because a subject is a noun phrase and never a whole
    line ending on its stop; a sentence count would also take "A. Smith &
    Co." in a correct rewrite. Over every stored first reply this matches 1
    real rewrite and 9 of 442 mutation rewrites, and nothing else."""
    a, s = _norm_line(standalone), _norm_line(spoken)
    out = []
    for line in earlier:
        e = _norm_line(line)
        if len(e) >= 20 and e in a and e not in s:
            out.append(line)
    return out


def rewrite_problem(spoken: str, standalone: str, earlier: Sequence[str]) -> dict | None:
    """Why a decontext rewrite cannot be checked in place of the spoken
    sentence, as data for the retry; None when it can.

    unresolved: the sentence has a pronoun subject, there is a line before it
    to resolve against, and the rewrite still opens on a pronoun
    (_opens_on_pronoun: "Harvey introduced Harvey Tenet, its first..." names
    its subject and is not unresolved) or keeps the spoken sentence's own
    opening pronoun (_kept_opening_pronoun). unsourced_names and
    carried_line: see unsourced_names and carried_lines. changed_predicate:
    see changed_beyond_subject."""
    if carried_lines(spoken, standalone, earlier):
        return {"problem": "carried_line"}
    if earlier and has_pronoun_subject(spoken) and (
            _opens_on_pronoun(standalone) or _kept_opening_pronoun(spoken, standalone)):
        return {"problem": "unresolved"}
    bad = unsourced_names(spoken, standalone, earlier)
    if bad:
        return {"problem": "unsourced_names", "unsourced_names": bad}
    changed = changed_beyond_subject(spoken, standalone)
    if changed:
        return {"problem": "changed_predicate", "changed": changed}
    return None


def introduced_name_span_ids(spoken: str, standalone: str, spans: dict[int, Span]) -> set[int]:
    """The first source span naming each name a RETRY rewrite put in.

    A retry may resolve a pronoun to a subject several lines back ("They
    found..." to "Stanford University economists found..."), which
    unsourced_names accepts. premise_ids anchors only names a cited fact
    carries, so the cited window never said who "Stanford University
    economists" are, and a true line that scored 0.958 bare scored 0.215 on
    the rewrite. Tried whole, then token by token (the rewrite's
    "Stanford University economists" against a source writing "Stanford")."""
    from hyperfeed.checks import names
    order = sorted(spans)
    out: set[int] = set()
    for name in names.names_in(standalone):
        if names.mentions(spoken, name):
            continue
        for probe in [name, *(t for t in _NAME_TOKEN_SPLIT.split(name) if len(t) > 2 and t[:1].isupper())]:
            found = next((i for i in order if names.mentions(spans[i].text, probe)), None)
            if found is not None:
                out.add(found)
                break
    return out


# --------------------------------------------------------------------- budget


class GraniteBudget:
    """Granite checks left tonight. Shared across every variant in a run."""

    def __init__(self, remaining: int | None = None):
        self.remaining = config.GRANITE_NIGHTLY_CAP if remaining is None else remaining
        self.used = 0

    def take(self) -> bool:
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        self.used += 1
        return True


# ------------------------------------------------------------ check hooks
# The checks package is imported at call time so this module loads without it;
# tests patch these three hooks.


def _check_sentence(sentence: Sentence, facts: dict[str, Fact], spans: dict[int, Span],
                    offered: list[str] | None = None, published: str = "",
                    article_text: str = "") -> list:
    from hyperfeed.checks import sentences as sentence_checks
    return sentence_checks.check_sentence(sentence, facts, spans, window=config.CITATION_WINDOW,
                                          offered=offered, published=published,
                                          article_text=article_text) \
        + _credit_defects(sentence, facts, spans)


def _credit_defects(sentence: Sentence, facts: dict[str, Fact], spans: dict[int, Span]) -> list:
    """fix7/sourcing. checks.credit on a fact sentence (the headline and
    bullets included): attribution_unbound (a party credited with words the
    article states without them; blocking only where the reading is proof,
    see credit.attribution_unbound_defects, advisory otherwise) and
    column_outlet_credit (blocking when the column's author is known and the
    article never credits its outlet itself). An advisory attribution_unbound
    still stops Granite overruling a FactCG fail, as credit_swap does."""
    if sentence.type != "fact":
        return []
    from hyperfeed.checks import credit
    from hyperfeed.checks.prose import Defect
    cited = [facts[f] for f in sentence.fact_ids if f in facts]
    out = [Defect("attribution_unbound", blocking,
                  f"{why}: credit the claim to whoever the article has saying it, or say it "
                  f"without a credit")
           for why, blocking in credit.attribution_unbound_defects(sentence.text, cited, spans)]
    out += [Defect("column_outlet_credit", blocking, why)
            for why, blocking in credit.column_outlet_credit(sentence.text, spans)]
    return out


def _spoken_defects(sentence: Sentence, facts: dict[str, Fact], *,
                    headline: bool = False) -> list:
    """fix7/frame. On a fact sentence or bullet, against its cited facts:
    name_dropped (checks.spoken.dropped_name, a gap where the fact has a
    name: asks for the repair) and allegation_uncredited (every cited fact is
    an allegation and the line says it as fact). Both advisory, and neither
    lets Granite overrule a FactCG fail. A headline's citation is
    an estimate, so a hole in it is read against every fact, and it is not
    asked whose allegation it states."""
    if sentence.type != "fact":
        return []
    from hyperfeed.checks import spoken
    from hyperfeed.checks.prose import Defect
    cited = [facts[f] for f in sentence.fact_ids if f in facts]
    out = []
    hole = spoken.name_hole_problem(sentence.text, list(facts.values()) if headline else cited)
    if hole:
        out.append(Defect("name_dropped", False, hole))
    whose = None if headline else spoken.allegation_uncredited(sentence.text, cited)
    if whose:
        out.append(Defect("allegation_uncredited", False,
                          f"states {whose}'s allegation as fact: credit it to {whose}"))
    return out


# Advisory defects that still stop Granite overruling a FactCG fail. Over
# the 481 labelled Granite rescues of baselines 5-7, attribution_unbound
# (blocking or not) fired on 26, all labelled unsupported. An unsigned
# column's "X reports" is not here: it fired on 4, and 3 were labelled
# supported.
# allegation_uncredited: a charge someone makes, spoken as fact. FactCG
# scored the two the review built 0.07 and 0.17, and Granite rescued both.
# name_dropped: a gap in the sentence, which Granite reads over.
_NO_RESCUE_CHECKS = ("attribution_unbound", "allegation_uncredited", "name_dropped")
# Advisory defects that ask for the repair all the same.
_REPAIR_CHECKS = ("name_dropped",)


def _anchor_span_ids(claims, fact_ids, facts: dict[str, Fact], spans: dict[int, Span],
                     window: int) -> set[int]:
    from hyperfeed.checks import sentences as sentence_checks
    return sentence_checks.anchor_span_ids(claims, fact_ids, facts, spans, window)


def _credit_swap(sentence: Sentence, facts: dict[str, Fact], spans: dict[int, Span],
                 frame_party: str = "") -> list[str]:
    """checks.credit.credit_swap on a fact sentence's cited facts (advisory).
    A spoken line under a story frame is also read with the frame's credit
    in force (fix7/frame, checks.spoken.framed_claim)."""
    from hyperfeed.checks import credit, spoken
    cited = [facts[f] for f in sentence.fact_ids if f in facts]
    out = credit.credit_swap(sentence.text, cited, spans)
    if frame_party:
        # Added to the bare reading, never instead of it.
        out += [w for w in credit.credit_swap(spoken.framed_claim(frame_party, sentence.text),
                                              cited, spans) if w not in out]
    return out


# ------------------------------------------------------------ fix7/frame
# A story whose source is one party's own account is spoken under a FRAME
# (checks.spoken): a lead-in naming that party and the kind of piece, said
# once before the first sentence, so its lines carry no credit of their own.
# Each spoken line is checked with the frame in force, read as the frame's
# credit followed by the line (checks.spoken.framed_claim), which is what a
# line carrying that credit itself was always checked as. speaker_swap reads
# it that way instead of bare; attribution_unbound, column_outlet_credit and
# credit_swap (where it gates Granite) add the framed reading to the bare
# one; and a line in someone else's voice that names no one is recorded
# (frame_speaker_unnamed, advisory). The frame's party is always one the
# byline names, so the reading equals the line with that owner's credit in
# it. FactCG and Granite score the line as spoken, without the frame: a
# credit is the deterministic checks' to judge, and Granite reads one as
# decoration. First-person checks read the line as spoken too: under a
# frame a narrator who says "we" is still the narrator.


def frame_runs(sentences: Sequence[Sentence], facts: dict[str, Fact],
               frame_party: str) -> dict[int, str]:
    """Who is speaking on each spoken fact line under a frame, by idx: the
    party a line credits by name, carried over the lines that go straight on
    in that party's voice, and the frame's party otherwise."""
    from hyperfeed.checks import spoken
    out: dict[int, str] = {}
    run = ""
    for s in sentences:
        if s.deleted or s.type != "fact":
            run = ""
            continue
        cited = [facts[f] for f in s.fact_ids if f in facts]
        parties = [spoken.credited_party(f) for f in cited if spoken.credited_party(f)]
        named = [p for p in parties if spoken.own_credit(s.text) and spoken._party_named(s.text, p)]
        if named:
            run = named[-1]
        elif not (run and parties and all(spoken.same_party(p, run) for p in parties)):
            run = ""
        out[s.idx] = run or frame_party
    return out


def _frame_defects(sentence: Sentence, facts: dict[str, Fact], spans: dict[int, Span],
                   frame_party: str, speaking: str = "", *, quote_checked: bool = False) -> list:
    """A spoken line under the frame, read as the frame's credit followed by
    the line (checks.spoken.framed_claim): what a line carrying that credit
    itself was always checked as. speaker_swap is read that way INSTEAD of
    bare (the caller drops the bare reading): a publisher-voice claim may
    name who believes what inside the publisher's credit (fix6's "OpenAI
    says ... Asana believes"), and under a frame that credit is always
    spoken. attribution_unbound and column_outlet_credit are ADDED to the
    bare reading, never instead of it. frame_speaker_unnamed: the line
    states a claim the article gives to someone other than whoever is
    speaking there (`speaking`, from frame_runs) and does not name them.
    `quote_checked`: quote_speaker fired, so speaker_swap is not run, as in
    checks.sentences."""
    from hyperfeed.checks import credit, spoken
    from hyperfeed.checks import sentences as sentence_checks
    from hyperfeed.checks.prose import Defect
    if sentence.type != "fact" or not frame_party:
        return []
    cited = [facts[f] for f in sentence.fact_ids if f in facts]
    if not cited:
        return []
    text = sentence.text
    framed = spoken.framed_claim(frame_party, text)
    bare = {why for why, _b in credit.attribution_unbound_defects(text, cited, spans)}
    out = [Defect("attribution_unbound", blocking,
                  f"{why} (with the story frame in force): name whoever the article has "
                  f"saying it")
           for why, blocking in credit.attribution_unbound_defects(framed, cited, spans)
           if why not in bare]
    bare = {why for why, _b in credit.column_outlet_credit(text, spans)}
    out += [Defect("column_outlet_credit", blocking, why)
            for why, blocking in credit.column_outlet_credit(framed, spans) if why not in bare]
    if not quote_checked:
        cited_ids = {i for f in cited for i in f.span_ids if i in spans}
        out += sentence_checks.speaker_swap_defects(framed, cited, spans, cited_ids)
    speaker = speaking or frame_party
    others = [p for f in cited if fact_voice(f) in ("speech", "quoted")
              for p in [spoken.credited_party(f)]
              if p and not spoken.same_party(p, speaker) and not spoken._party_named(text, p)]
    if others:
        out.append(Defect("frame_speaker_unnamed", False,
                          f"under the frame the line states {others[0]}'s claim without naming "
                          f"{others[0]}: name them where they start speaking"))
    return out


def _deictic_defects(text: str) -> list:
    """deictic_time: a day- or week-scale time relative to the day the
    article ran (checks.spoken.deictic_times). ADVISORY, always: whether
    "last week" counts from the article's day or from a habit or an event
    the line gives is a reading, and each version of it was wrong about some
    true line."""
    from hyperfeed.checks import spoken
    from hyperfeed.checks.prose import Defect
    found = spoken.deictic_times(text)
    if not found:
        return []
    return [Defect("deictic_time", False,
                   f"says {', '.join(found)}, relative to the day the article ran, and the "
                   f"story is heard on a later day")]


def _story_problems(sentences: list[Sentence]) -> list:
    from hyperfeed.checks import prose
    return prose.story_problems(sentences)


def _meta_patterns() -> list:
    from hyperfeed.checks import prose
    return list(prose.META_PATTERNS)


def _sentence_prose(text: str) -> list:
    """prose.sentence_problems WITHOUT the source: what story_problems
    re-reports per sentence. check_sentence already ran these WITH the source
    (whose exemptions story_problems cannot apply), so verify skips them."""
    from hyperfeed.checks import prose
    return prose.sentence_problems(text)


def defect_dict(d: Any) -> dict:
    """A Defect object or dict as a plain dict with check/blocking/detail (+idx)."""
    if isinstance(d, dict):
        out = {"check": d["check"], "blocking": bool(d["blocking"]), "detail": d.get("detail", "")}
        idx = d.get("idx")
    else:
        out = {"check": d.check, "blocking": bool(d.blocking), "detail": getattr(d, "detail", "")}
        idx = getattr(d, "idx", None)
    if idx is not None:
        out["idx"] = idx
    return out


# ------------------------------------------------------------- the draft


@dataclass
class _Unit:
    part: str                  # "headline" | "bullet" | "sentence"
    sentence: Sentence
    defects: list[dict] = field(default_factory=list)  # blocking only
    uncited_claim: bool = False  # a context/transition sentence that asserts
    alt_fact_ids: list[str] | None = None  # headline: the opening sentence's facts
    # decontext_fallback: the nearest earlier fact line (text, fact ids),
    # scored with this one.
    context: tuple[str, list[str]] | None = None

    @property
    def label(self) -> str:
        return "headline" if self.part == "headline" else f"{self.part} {self.sentence.idx}"


_ORPHAN_RE = re.compile(
    r"^\W*(?:(?:[Tt]he|[Tt]his|[Tt]hese|[Tt]hat|[Tt]hose|[Ii]ts|[Tt]heir)\s+"
    r"(?:[a-z][\w'\u2019-]*\s+){0,2}?[a-z][\w'\u2019-]*\b|(?:[Ii]t|[Tt]hey|[Hh]e|[Ss]he)\b)")


# "The project management company Asana ...": the determiner phrase ends on
# an organisation's head noun and the name follows it. fix7/frame's trial
# deleted that true opening as opening_lost; over every stored line this
# shape occurs 3 times, each naming its subject. Capitals alone ("The company
# CEO", "The company IPO") or a weekday are no name.
_NAMED_APPOSITIVE_RE = re.compile(
    r"^\W*[Tt]he\s+(?:[a-z][\w'\u2019-]*\s+){0,3}?(?:company|firm|startup|maker|group|team"
    r"|lab|developer|platform|giant|provider|chipmaker|bank|carrier|airline|retailer|agency"
    r"|club|league|union|university|museum|council|nonprofit|insurer|publisher|network|app"
    r"|service|tool|model|chip|project|programme|program|studio|band|show|series)\s+"
    r"(?!(?:[A-Z]{2,}s?|(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day)(?![\w-]))[A-Z]")


def orphan_opening(text: str) -> bool:
    """Would this sentence, opening a story, leave its subject unnamed? A
    determiner and lowercase nouns ("The company's platform", "The
    operators") or a pronoun. "The DSpark models" names something, and so
    does "The project management company Asana"."""
    return bool(_ORPHAN_RE.match(text or "")) and not _NAMED_APPOSITIVE_RE.match(text or "")


def headline_sentence(variant: Variant) -> Sentence:
    """The headline as a fact sentence citing every bullet's facts (or, with no
    bullets, every fact the spoken sentences cite)."""
    pool = variant.bullets or variant.sentences
    ids = list(dict.fromkeys(fid for s in pool for fid in s.fact_ids))
    return Sentence(0, variant.headline, "fact", ids)


_RETRIEVE_STOP = frozenset("""a an the of on in at to for from with by and or but as is are
was were be been being has have had will would can could may might should shall do does did
also just now then so that which who whom it its this that these those they their them he his
she her such there here new some several more most many any all over into about after before
than up out not no""".split())


def _retrieval_tokens(text: str) -> set[str]:
    """Content words cut to five letters, so "applied" meets "applications"."""
    return {t[:5] for t in re.findall(r"[a-z0-9]+", (text or "").lower().replace("\u2019", "'"))
            if t not in _RETRIEVE_STOP and len(t) > 2}


def retrieved_premise_ids(claim: str, spans: dict[int, Span], *,
                          top_k: int = config.CONTEXT_PREMISE_TOP_K,
                          lede: int = config.CONTEXT_PREMISE_LEDE,
                          max_words: int = config.CONTEXT_PREMISE_MAX_WORDS) -> list[int]:
    """Source sentences to check an UNCITED claim against: the `top_k` sharing
    the most content words with it, plus the article's first `lede`, in source
    order, cut at `max_words` (always inside FactCG's window; a premise over it
    is refused, never truncated). Deterministic; ties go to the earlier span."""
    c = _retrieval_tokens(claim)
    if not c or not spans:
        return []
    scored = sorted(((len(c & _retrieval_tokens(spans[i].text)) / len(c), -i, i) for i in spans),
                    reverse=True)
    best = {i for share, _, i in scored[:top_k] if share > 0}
    wanted = sorted(best | set(sorted(spans)[:lede]))
    out, words = [], 0
    for i in wanted:
        n = len(spans[i].text.split())
        if words + n > max_words:
            continue
        out.append(i)
        words += n
    return out


def premise_ids(fact_ids: list[str], facts: dict[str, Fact], spans: dict[int, Span],
                window: int = config.CITATION_WINDOW, claims: Sequence[str] = ()) -> list[int]:
    """The cited facts' spans +/- window, plus the span that first names any
    name a claim takes from a cited fact but the window never names
    (checks.sentences.anchor_span_ids), in source order."""
    if not any(f in facts for f in fact_ids):
        return []
    wanted: set[int] = set()
    for fid in fact_ids:
        fact = facts.get(fid)
        if fact is None:
            continue
        for sid in fact.span_ids:
            wanted.update(range(sid - window, sid + window + 1))
    if claims:
        wanted |= _anchor_span_ids(claims, fact_ids, facts, spans, window)
    return [i for i in sorted(wanted) if i in spans]


def premise(fact_ids: list[str], facts: dict[str, Fact], spans: dict[int, Span],
            window: int = config.CITATION_WINDOW, claims: Sequence[str] = ()) -> str:
    """premise_ids' spans joined in source order."""
    return " ".join(spans[i].text for i in premise_ids(fact_ids, facts, spans, window, claims))


# --------------------------------------------------------- causal links
# fix7/premise. A connective that says one thing caused or led to another is
# a claim of its own, and neither model checks it: each judges the two halves
# against sentences that support each half, and passes the line. Baseline 7
# shipped "Democrats flipped Senate seats in six states, leaving them with
# their largest House majority" (the source: the ELECTIONS leave Democrats
# with it), ScienceDaily's old and new dates joined by "so", and Granite
# rescued "The incident that led to the slowdown prompted a wider review"
# (the article never ties the incident to the slowdown). Such a line is
# ROUTED, never vetoed: a connective is found deterministically, and when no
# single source sentence carries the words on both sides of it, one batched
# model call asks only whether the article states that link. Its "no" is the
# blocking defect causal_link.

# "so" only as a clause conjunction after a comma or semicolon ("so that" is
# purpose; "so far", "so much" are not connectives); "leaving" only as a
# participle after a comma ("before leaving office" is not one).
_CAUSAL_RE = re.compile(
    r"(?:\bbecause\b(?:\s+of\b)?"
    r"|[,;]\s+so\b(?!\s+(?:that|far|much|many|long|on)\b)(?!-)"
    r"|\b(?:led|leads|lead)\s+to\b|,\s+leading\s+to\b"
    r"|,\s+(?:leaving|which\s+left|which\s+leaves)\b"
    r"|\bas\s+a\s+result\b(?:\s+of\b)?"
    r"|\b(?:which|that)\s+means\b|,\s+meaning\b"
    r"|\bresult(?:ed|ing|s)?\s+in\b)", re.IGNORECASE)
_CAUSAL_STOP = _RETRIEVE_STOP | frozenset("says said say according what when while where how "
                                          "under other only even still well really actually "
                                          "too".split())


def _causal_tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+(?:[.,'][a-z0-9]+)*",
                                  (text or "").lower().replace("\u2019", "'"))
            if t not in _CAUSAL_STOP and len(t) > 2]


_CAUSAL_WINDOW = 6    # content words each side of a connective, nearest first
_CAUSAL_ANCHORS = 3   # of those, the rarest in the article name the side
# A sentence that OPENS with its connective puts both halves after it:
# "Because X, Y" and "As a result of X, Y". The cause runs to the first comma.
# "As a result, Y", "So Y" and "That means Y" take their cause from the line
# before, which no premise here may borrow, so they are not links of one line.
_OPENING_CAUSAL_RE = re.compile(r"^\W*(because(?:\s+of)?|as\s+a\s+result\s+of)\b", re.IGNORECASE)


def causal_links(text: str) -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """(connective, the content words before it, the content words after
    it: up to _CAUSAL_WINDOW each, nearest first) for each causal connective
    whose two sides both carry content."""
    text = text or ""
    out = []
    m = _OPENING_CAUSAL_RE.match(text)
    halves = re.split(r",\s", text[m.end():], maxsplit=1) if m else []
    if len(halves) == 2:
        cause, effect = halves
        before, after = _causal_tokens(cause), _causal_tokens(effect)
        if before and after:
            out.append((" ".join(m.group(1).lower().split()),
                        tuple(reversed(before[-_CAUSAL_WINDOW:])), tuple(after[:_CAUSAL_WINDOW])))
    for m in _CAUSAL_RE.finditer(text):
        before, after = _causal_tokens(text[:m.start()]), _causal_tokens(text[m.end():])
        if before and after:
            out.append((" ".join(m.group(0).strip(",; ").lower().split()),
                        tuple(reversed(before[-_CAUSAL_WINDOW:])), tuple(after[:_CAUSAL_WINDOW])))
    return out


# A connective the article itself uses to join two of its sentences ("...
# proving language called Lean... So it does appear to hold."). Only these
# discourse words: a verb such as "prompted" links its own subject, and the
# incident that "prompted a wider review" never prompted the slowdown.
_SOURCE_LINK_RE = re.compile(
    r"\b(?:so|thus|therefore|hence|because|consequently|as\s+a\s+result|which\s+means|"
    r"that\s+means|meaning|that\s+is\s+why|that's\s+why|the\s+consequence|as\s+a\s+consequence)\b",
    re.IGNORECASE)
_SOURCE_LINK_REACH = 3   # sentences between the two sides of a cross-sentence link


def _anchors(side: tuple[str, ...], sentences: list[set[str]]) -> list[str]:
    """The _CAUSAL_ANCHORS words of one side that the fewest article
    sentences carry (five-letter prefixes; nearer first on a tie). A word no
    sentence carries is the rarest of all: that half is not in the article in
    these words. The NEAREST words were measured first and failed: "Democrats"
    and "House" sit in the seat-flipping sentence, and the House majority
    comes from the next one."""
    pre = list(dict.fromkeys(w[:5] for w in side))
    df = {w: sum(w in toks for toks in sentences) for w in pre}
    return sorted(pre, key=lambda w: (df[w], pre.index(w)))[:_CAUSAL_ANCHORS]


def _holds(toks: set[str], anchors: list[str]) -> bool:
    """A sentence holds one side of a link when it carries at least two of
    its anchors (the one, when the side has only one)."""
    return sum(w in toks for w in anchors) >= min(2, len(anchors))


def unstated_causal_links(text: str, spans: dict[int, Span]) -> list[tuple]:
    """causal_links the source does not state in so many words: no article
    sentence holds both sides of the connective (_holds), and no pair of
    sentences within _SOURCE_LINK_REACH of each other does with a linking
    word after the first of them. A link the source states is left to the
    models' verdict on the line; only the rest is asked about."""
    sentences = [({t[:5] for t in _causal_tokens(s.text)}, bool(_SOURCE_LINK_RE.search(s.text)))
                 for k, s in sorted(spans.items()) if k != BYLINE_SPAN_ID]
    toks = [t for t, _ in sentences]
    out = []
    for link in causal_links(text):
        a, b = _anchors(link[1], toks), _anchors(link[2], toks)
        with_a = [n for n, t in enumerate(toks) if _holds(t, a)]
        with_b = [n for n, t in enumerate(toks) if _holds(t, b)]
        stated = any(
            i == j or (abs(i - j) <= _SOURCE_LINK_REACH
                       and any(sentences[k][1] for k in range(min(i, j) + 1, max(i, j) + 1)))
            for i in with_a for j in with_b)
        if not stated:
            out.append(link)
    return out


CAUSAL_SYSTEM = """\
You check one kind of link in sentences from a news script. You receive items
as JSON data. Each item has a sentence, the connective in it that ties one
part of the sentence to another as cause and effect, and the article text the
sentence must be supported by.

For each item:
- cause: what the sentence says is the cause, reason or premise, in a few
  plain terms.
- effect: what the sentence says follows from it.
- evidence: the article sentence that itself says this cause led to, caused
  or explains this effect, copied exactly; empty when there is none.
- link: stated when that evidence exists and its cause is the same thing as
  the sentence's cause, not a broader event, a different party or a
  different step. not_stated when the article gives the two separately,
  gives the effect a different cause, or only mentions both. Two facts that
  sit next to each other in the article are not a stated link.
Judge only the link. Whether each part is true on its own is checked
elsewhere.

Return one entry per item, using the item's i.
"""


def _causal_schema(ids: list[int]) -> dict:
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array", "minItems": len(ids), "maxItems": len(ids),
                "items": {
                    "type": "object",
                    "properties": {
                        "i": {"type": "integer", "enum": list(ids)},
                        "cause": {"type": "string"},
                        "effect": {"type": "string"},
                        "evidence": {"type": "string"},
                        "link": {"type": "string", "enum": ["stated", "not_stated"]},
                    },
                    "required": ["i", "cause", "effect", "evidence", "link"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["items"],
        "additionalProperties": False,
    }


def _causal_call(call: Callable, items: list[dict]) -> tuple[dict, str | None]:
    """One batched causal-link call at temperature 0: ({i: reply item}, None)
    or ({}, failure)."""
    messages = [{"role": "system", "content": CAUSAL_SYSTEM},
                {"role": "user", "content": "Items:\n" + json.dumps(items, ensure_ascii=False, indent=1)}]
    try:
        reply = call(CAUSAL_PURPOSE, messages, _causal_schema([it["i"] for it in items]),
                     name="causal_link", temperature=0.0)
        return {item["i"]: item for item in reply["items"]}, None
    except BAD_OUTPUT as exc:
        return {}, f"{exc.kind}: {str(exc)[:200]}"


def _check_causal_links(units: list[_Unit], spans: dict[int, Span], call: Callable,
                        memo: dict | None = None) -> None:
    """Route every passing fact unit with an unstated causal link to the
    model; a "not_stated" (or a failed call: correctness fails closed) is the
    blocking defect causal_link. A unit already failing is not asked: it is
    repaired or deleted anyway. `memo` carries answers between the rounds of
    one story, so an unchanged line is not asked twice."""
    memo = {} if memo is None else memo
    todo: list[tuple[_Unit, tuple[str, str, str], tuple[str, str]]] = []
    for u in units:
        if u.defects or u.sentence.type != "fact":
            continue
        links = unstated_causal_links(u.sentence.text, spans)
        if not links:
            continue
        ids = set(u.sentence.verdicts.get("premise_spans") or [])
        ids |= set(retrieved_premise_ids(u.sentence.text, spans))
        article = " ".join(spans[i].text for i in sorted(ids) if i in spans and i != BYLINE_SPAN_ID)
        todo.append((u, links[0], (u.sentence.text, article)))
    ask = list(dict.fromkeys(key for _, _, key in todo if key not in memo))
    failure = None
    if ask:
        items = [{"i": n, "sentence": sentence, "connective": next(
                      link[0] for _, link, key in todo if key == (sentence, article)),
                  "article": article} for n, (sentence, article) in enumerate(ask)]
        got, failure = _causal_call(call, items)
        for n, key in enumerate(ask):
            if n in got:
                memo[key] = got[n]
    for u, link, key in todo:
        item = memo.get(key)
        answer = item["link"] if item is not None else None
        u.sentence.verdicts["causal_link"] = (
            {"connective": link[0], "link": answer, "cause": item["cause"],
             "effect": item["effect"], "evidence": item["evidence"]}
            if item is not None else {"connective": link[0], "link": None, "failure": failure})
        if answer == "stated":
            continue
        detail = (f"ties two facts together with {link[0]!r} as cause and effect, and the "
                  f"article does not state that link: give the two facts separately, or the "
                  f"link the article gives" if answer is not None else
                  f"its {link[0]!r} link could not be checked ({failure or 'no answer returned'})")
        u.defects.append({"check": "causal_link", "blocking": True, "detail": detail})


# ------------------------------------------------------ speaker context
# fix7/premise. FactCG and Granite see only the cited source sentences, so
# they cannot tell who is speaking. Baseline 7 deleted Harvey's own "Harvey
# Tenet is a Kimi K3 base that we post-trained" written as "...that Harvey
# post-trained", and "OpenAI says each proposed change is then reviewed" of
# OpenAI's own customer story: true lines, failed for a speaker the premise
# never names. A line that fails on entailment ALONE gets one more look with
# the byline in front of its premise. Only a second look, never the first: a
# line that passes today is untouched, and the context can only keep a line,
# not delete one. Narrow on purpose, because every context measured lent
# support to false lines (FactCG grows lenient as its premise grows):
#   - The byline goes in only when the line credits the publisher by name, or
#     its premise speaks as we, us or our outside a quotation (then it also
#     says who we is). A byline is a fact of the source, not of the extractor,
#     whose credits are where wrong attributions start.
#   - The PRECEDING line is never added. Replayed on the labelled baseline
#     5-7 entailment deletions, its text, its cited sentences or the two
#     lines scored together put 13, 24 and 25 of 36 labelled-false lines at
#     or over FactCG's bar (2 without it), against 24, 30 and 33 of 72 true
#     ones (9 without it): no better than a coin at telling them apart.
#     "Hugging Face says ..." borrowed the line before's wrong credit, and
#     the hedge-dropped Gemini figure the sentence that carries it.
#   - A hedge in the source sentence the line rests on that the line drops
#     (was becoming a blocker, said as had become one) gets no second look:
#     neither model sees a hedge, and the byline let that line score 0.75.
#     Nor does one that turns a plan, hope or forecast into a done deed (we
#     plan to, we will, expects to, said as did), read in the source text
#     and in the cited fact's status: the byline lifted all of those over
#     both models' bars when only third-person forms were listed.
#   - A credit_swap line gets none either (Granite reads credit frames as
#     decoration), and the second look needs BOTH models: FactCG at
#     config.FACTCG_SUPPORTED and Granite, whatever FactCG scored.

_BYLINE_RE = re.compile(r"^This article was published by (.+)\.$")
_QUOTED_RE = re.compile(r"[\"\u201c][^\"\u201c\u201d]*[\"\u201d]")
_FIRST_PLURAL_RE = re.compile(r"\b(?:we|us|our|ours|ourselves)\b", re.IGNORECASE)
_CONTEXT_HEDGE_RE = re.compile(
    r"\b(?:apparently|appear|appears|appeared|seem|seems|seemed|seemingly|reportedly|allegedly|"
    r"likely|unlikely|probably|possibly|perhaps|may|might|could|about|around|roughly|"
    r"approximately|nearly|almost|up\s+to|as\s+much\s+as|as\s+many\s+as|estimated|"
    r"becoming|suggests|suggested|potentially)\b", re.IGNORECASE)
# A plan, hope or forecast. These are compared as ONE class: a claim that
# keeps any of them ("Harvey plans to" for "we will") keeps the source's
# tense, and a claim with none of them says a plan was done. The base and
# first-person forms are the point: the publisher's own voice says "we plan
# to", "we hope to", "we will", and that is exactly the premise the byline
# lifts both models on (review of fix7/premise: "Harvey post-trained" for
# "we plan to post-train" went from FactCG 0.25 and Granite no to 0.68 and
# yes). Listing only "plans to" and "expected" let all of them through.
_FORWARD_RE = re.compile(
    r"\b(?:will|would|shall|won't|wouldn't|soon|upcoming|eventually|planned|"
    r"going\s+to|about\s+to|on\s+track\s+to|"
    r"(?:plan|plans|planning|hope|hopes|hoped|hoping|intend|intends|intended|intending|"
    r"aim|aims|aimed|aiming|want|wants|wanted|wanting|seek|seeks|sought|seeking|"
    r"try|tries|tried|trying|attempt|attempts|attempted|attempting|set|prepare|prepares|"
    r"threaten|threatens|threatened|threatening|"
    r"preparing|propose|proposes|proposing|look|looks|looking)\s+to|"
    r"expect|expects|expected|expecting|anticipate|anticipates|anticipated|forecast|"
    r"forecasts|projected|intention|intentions|plans\s+for|considering|exploring|"
    r"working\s+towards?|in\s+talks|in\s+the\s+process\s+of)\b|\b\w+'ll\b", re.IGNORECASE)
# Statuses whose fact is not a done deed: a claim citing one must carry a
# forward (proposed) or any hedge or forward (rumored) word to get the
# second look. The extractor's status is the less reliable signal, so it is
# used only to SKIP the second look, never to fail a line.
_FORWARD_STATUSES = frozenset({"proposed", "rumored"})
_RUMOR_RE = re.compile(r"\b(?:rumou?r\w*|reported(?:ly)?|reports?|allegedly|said\s+to|according)\b",
                       re.IGNORECASE)


def _forward(text: str) -> str | None:
    m = _FORWARD_RE.search((text or "").replace("\u2019", "'"))
    return " ".join(m.group(0).lower().split()) if m else None


def publisher_context(claims: Sequence[str], ids: Sequence[int], spans: dict[int, Span]) -> str:
    """The speaker context put in front of a premise for the second look, or
    "": the byline when a claim names its publisher, plus who we is when the
    premise speaks as we, us or our outside a quotation. Nothing when the
    byline is already in the premise or there is none."""
    byline = spans.get(BYLINE_SPAN_ID)
    m = _BYLINE_RE.match(byline.text) if byline is not None else None
    if m is None or BYLINE_SPAN_ID in ids:
        return ""
    publisher = m.group(1).strip()
    we = any(_FIRST_PLURAL_RE.search(_QUOTED_RE.sub(" ", spans[i].text))
             for i in ids if i in spans)
    if we:
        return (f"{byline.text} In it, we, us and our mean {publisher} unless a quotation "
                f"says otherwise.")
    named = re.compile(rf"(?<!\w){re.escape(publisher)}(?!\w)", re.IGNORECASE)
    return byline.text if any(named.search(c) for c in claims) else ""


def dropped_hedges(claim: str, premise_texts: Sequence[str]) -> list[str]:
    """Hedge words the claim leaves out, of every premise sentence it rests
    on: each sharing at least half as many content words with the claim as
    the sentence sharing the most (and at least two). Not the best match
    alone: "Codex helped Asana's engineers remove Enzyme, ... that had become
    a blocker" matches the removal sentence best and takes its blocker from
    the next one, which says was becoming. A plan, hope or forecast
    (_FORWARD_RE) counts as kept when the claim carries any of them."""
    c = _retrieval_tokens(claim)
    if not c or not premise_texts:
        return []
    shared = [(len(c & _retrieval_tokens(t)), t) for t in premise_texts]
    top = max(n for n, _ in shared)
    low = " ".join((claim or "").lower().split())
    forward_kept = _forward(claim) is not None
    out = set()
    for n, t in shared:
        if n < 2 or 2 * n < top:
            continue
        for h in _CONTEXT_HEDGE_RE.findall(t):
            h = " ".join(h.lower().split())
            if not re.search(rf"\b{re.escape(h)}\b", low):
                out.add(h)
        f = _forward(t)
        if f is not None and not forward_kept:
            out.add(f)
    return sorted(out)


def unhedged_status(claims: Sequence[str], fact_ids: Sequence[str],
                    facts: dict[str, Fact]) -> list[str]:
    """Statuses of the cited facts that are not done deeds (proposed,
    rumored) which some claim states without a forward word (or, for
    rumored, any hedge): the same hardening dropped_hedges looks for in the
    source text, read off the extracted fact."""
    out = set()
    for fid in fact_ids:
        f = facts.get(fid)
        status = getattr(f, "status", None)
        if status not in _FORWARD_STATUSES:
            continue
        for c in claims:
            if _forward(c) is not None:
                continue
            if status == "rumored" and (_CONTEXT_HEDGE_RE.search(c) or _RUMOR_RE.search(c)):
                continue
            out.add(status)
    return sorted(out)


def _with_context(scored: list[tuple[_Unit, str, list[str]]], spans: dict[int, Span],
                  facts: dict[str, Fact], *, factcg: Callable, granite: Callable, budget: GraniteBudget,
                  granite_memo: dict, alts: dict) -> None:
    """The second look (see the comment above publisher_context) for each
    unit whose ONLY blocking defect is entailment. Records
    verdicts["speaker_context"] whenever a context was built."""
    todo: list[tuple[_Unit, str, str, list[str]]] = []
    for u, text, claims in scored:
        v = u.sentence.verdicts
        if [d["check"] for d in u.defects] != ["entailment"] or v.get("credit_swap"):
            continue
        alt = alts.get(id(u))
        if alt is not None and not alt.defects:
            continue   # the opening citation passes this headline anyway
        ids = v.get("premise_spans") or []
        head = publisher_context(claims, ids, spans)
        if not head:
            continue
        if len(f"{head} {text}".split()) > config.CONTEXT_PREMISE_MAX_WORDS:
            continue   # FactCG refuses an over-long premise rather than truncating it
        texts = [spans[i].text for i in ids if i in spans and i != BYLINE_SPAN_ID]
        hedges = sorted(set().union(*(dropped_hedges(c, texts) for c in claims)))
        if hedges:
            v["speaker_context"] = {"context": head, "skipped": "drops a source hedge: "
                                    + ", ".join(hedges)}
            continue
        status = unhedged_status(claims, u.sentence.fact_ids, facts)
        if status:
            v["speaker_context"] = {"context": head, "skipped": "states a fact the extractor "
                                    "marked " + ", ".join(status) + " as done"}
            continue
        todo.append((u, head, f"{head} {text}", claims))
    if not todo:
        return
    pairs = [(t, c) for _, _, t, claims in todo for c in claims]
    scores = list(factcg(pairs))
    if len(scores) != len(pairs):
        raise RuntimeError(f"factcg returned {len(scores)} scores for {len(pairs)} pairs")
    k = 0
    for u, head, text, claims in todo:
        score, claim = min((float(scores[k + n]), c) for n, c in enumerate(claims))
        k += len(claims)
        record: dict[str, Any] = {"context": head, "factcg": round(score, 4), "granite": None}
        u.sentence.verdicts["speaker_context"] = record
        if score < config.FACTCG_SUPPORTED:
            continue
        key = (text, claim)
        if key in granite_memo:
            g = dict(granite_memo[key], cached=True)
        elif budget.take():
            g = granite(text, claim)
            g = {"supported": bool(g["supported"]), "raw": g.get("raw"), "seconds": g.get("seconds")}
            granite_memo[key] = g
        else:
            record["granite"] = "granite_skipped_budget"
            continue
        record["granite"] = g
        if g["supported"]:
            u.sentence.verdicts["entailment"] = SUPPORTED
            u.defects = [d for d in u.defects if d["check"] != "entailment"]


# ----------------------------------------------------------- decontext

DECONTEXT_SYSTEM = """\
You prepare sentences from a news script for an automatic fact-checker. You
receive items as JSON data. Each item has a sentence and the sentence spoken
just before it.

For each item:
- standalone: the sentence rewritten so it can be read alone. If its subject
  is a pronoun or demonstrative, replace it with what it refers to in the
  previous sentence; otherwise return the sentence unchanged. Change nothing
  else: keep every word, name, figure and claim exactly, and add no
  information. Never correct the sentence.
- kind: classify the standalone statement AFTER the replacement. claim means
  the article could prove it wrong: it says what something is, what happened,
  or gives a number. judgment means it asserts nothing an article could
  prove wrong: it only evaluates significance, says who should care, or
  moves the listener to the next topic. A sentence that sounds like framing
  but says what something is or did is a claim.

Return one entry per item, using the item's i.
"""

DECONTEXT_RETRY_SYSTEM = DECONTEXT_SYSTEM + """
These items come back to you because the rewrite you returned for each one
failed a check. Each item also carries the story's earlier sentences, your
rejected rewrite and the problem found in it, all as data:
- unresolved: your rewrite still opens on a pronoun or demonstrative.
  Replace it with what it refers to in the earlier sentences.
- unsourced_names: names your rewrite put in that neither the sentence nor
  any earlier sentence contains. The subject must be something an earlier
  sentence names, written as that sentence writes it. Never take a name
  from anywhere else.
- carried_line: your rewrite carries a whole earlier sentence. Return this
  sentence alone, with only its subject replaced.
- changed_predicate: your rewrite changed the sentence beyond its pronoun
  or demonstrative subject; changed lists what it altered. Replace only
  that subject and keep the rest of the sentence exactly as it is, in the
  same order.
When nothing in the earlier sentences can be what the subject refers to,
return the sentence unchanged.
"""


def _decontext_schema(ids: list[int]) -> dict:
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array", "minItems": len(ids), "maxItems": len(ids),
                "items": {
                    "type": "object",
                    "properties": {
                        "i": {"type": "integer", "enum": list(ids)},
                        "standalone": {"type": "string", "minLength": 1},
                        "kind": {"type": "string", "enum": [CLAIM, JUDGMENT]},
                    },
                    "required": ["i", "standalone", "kind"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["items"],
        "additionalProperties": False,
    }


def _decontext_call(call: Callable, system: str, items: list[dict], name: str) -> tuple[dict, str | None]:
    """One batched decontext call: ({i: item}, None) or ({}, failure)."""
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": "Items:\n" + json.dumps(items, ensure_ascii=False, indent=1)}]
    try:
        reply = call(DECONTEXT_PURPOSE, messages, _decontext_schema([it["i"] for it in items]),
                     name=name)
        return {item["i"]: item for item in reply["items"]}, None
    except BAD_OUTPUT as exc:
        return {}, f"{exc.kind}: {str(exc)[:200]}"


def _decontextualise(units: list[_Unit], call: Callable) -> None:
    """Fill verdicts["decontext"] for pronoun-subject bullets and sentences,
    and classify EVERY context and transition sentence as claim or judgment.

    The sentence type is the writer's own label, so it cannot exempt a
    sentence: "That is a research demo." asserts a fact whether it is filed
    as fact, context or transition, and only a fact sentence is checked
    against the source. A non-fact sentence that resolves to a claim is
    blocking. A spoken sentence that OPENS on a pronoun has no antecedent to
    resolve against, so it is blocking without a call (the writer's rule:
    the opening sentence names its subject).

    The previous sentence is the previous bullet (or the headline) for a
    bullet and the previous spoken sentence for a spoken one.

    Every rewrite goes through rewrite_problem. Rejected ones are retried
    together in ONE call that carries the earlier sentences and the problem
    as data. A rewrite the retry still cannot fix (or a retry call that
    fails) is not used: the sentence is scored with the nearest earlier FACT
    line prepended (u.context, verdicts["decontext_fallback"]). Not simply
    the line before: a judgment or transition prepended to a true fact
    sentence is scored as part of the claim, and the review deleted a true
    Stanford line (0.958 alone, 0.152 behind "Every new graduate should pay
    close attention..."). With no fact line before it the spoken text is
    what is checked. The kind is always the first reply's: the retry fixes
    the subject only. verdicts["decontext_rejected"] keeps each rejected
    rewrite with its problem and kind."""
    todo: list[tuple[_Unit, str | None, _Unit | None, list[str]]] = []
    headline = next((u for u in units if u.part == "headline"), None)
    prev: dict[str, _Unit | None] = {"bullet": headline, "sentence": None}
    # The nearest earlier fact line: the fallback's context.
    prev_fact: dict[str, _Unit | None] = {"bullet": headline, "sentence": None}
    earlier: dict[str, list[str]] = {"bullet": [headline.sentence.text] if headline else [],
                                     "sentence": []}
    for u in units:
        if u.part == "headline":
            continue
        before = prev[u.part]
        before_text = before.sentence.text if before is not None else None
        pronoun = has_pronoun_subject(u.sentence.text)
        if pronoun and before_text is None and opening_pronoun_alone(u.sentence.text):
            u.sentence.verdicts["decontext"] = None
            u.defects.append({"check": "opening_pronoun", "blocking": True,
                              "detail": "the opening sentence has a pronoun subject "
                                        "with nothing before it to refer to"})
        elif pronoun or u.sentence.type != "fact":
            todo.append((u, before_text, prev_fact[u.part], list(earlier[u.part])))
        prev[u.part] = u
        if u.sentence.type == "fact":
            prev_fact[u.part] = u
        earlier[u.part].append(u.sentence.text)
    if not todo:
        return
    items = [{"i": n, "previous": p or "(none: this is the first sentence)",
              "sentence": u.sentence.text} for n, (u, p, _, _) in enumerate(todo)]
    got, failure = _decontext_call(call, DECONTEXT_SYSTEM, items, "decontext")

    retry: dict[int, dict] = {}
    for n, (u, _, _, before_all) in enumerate(todo):
        item = got.get(n)
        if item is None:
            continue
        problem = rewrite_problem(u.sentence.text, item["standalone"], before_all)
        if problem is not None:
            retry[n] = problem
    retried: dict[int, dict] = {}
    retry_failure = None
    if retry:
        retry_items = [dict(items[n], earlier=todo[n][3], rejected=got[n]["standalone"], **retry[n])
                       for n in sorted(retry)]
        retried, retry_failure = _decontext_call(call, DECONTEXT_RETRY_SYSTEM, retry_items,
                                                 "decontext_retry")

    for n, (u, _, fact_before, before_all) in enumerate(todo):
        item = got.get(n)
        v = u.sentence.verdicts
        if item is None:
            v["decontext"] = None
            u.defects.append({"check": "decontext_failed", "blocking": True,
                              "detail": failure or "no standalone rewrite returned"})
            continue
        if n in retry:
            again = retried.get(n)
            v["decontext_rejected"] = [dict(retry[n], standalone=item["standalone"],
                                            kind=item["kind"])]
            second = (rewrite_problem(u.sentence.text, again["standalone"], before_all)
                      if again is not None else
                      {"problem": "retry_failed", "detail": retry_failure or "no rewrite returned"})
            # The retry fixes the SUBJECT; the kind stays the first reply's.
            # Taking the retry's kind let a resolved context line turn from
            # judgment into an uncited claim and be deleted at the 0.85 bar
            # (Asana: "That figure is the point of the story...", true).
            if second is None:
                item = dict(again, kind=item["kind"])
            else:
                v["decontext_rejected"].append(
                    dict(second, standalone=again["standalone"], kind=again["kind"])
                    if again is not None else second)
                kind = item["kind"]
                v["decontext"] = None
                v["decontext_kind"] = kind
                if fact_before is not None:
                    u.context = (fact_before.sentence.text, list(fact_before.sentence.fact_ids))
                    v["decontext_fallback"] = "previous_prepended"
                else:
                    v["decontext_fallback"] = "spoken"
                if u.sentence.type != "fact" and kind == CLAIM:
                    u.uncited_claim = True
                continue
        v["decontext"] = item["standalone"]
        v["decontext_kind"] = item["kind"]
        if u.sentence.type != "fact" and item["kind"] == CLAIM:
            u.uncited_claim = True   # checked against retrieved sentences in step 3


# ------------------------------------------------------------ one round


def _check_round(units: list[_Unit], facts: dict[str, Fact], spans: dict[int, Span], *,
                 call: Callable, factcg: Callable, granite: Callable,
                 budget: GraniteBudget, round_no: int,
                 granite_memo: dict | None = None,
                 offered: list[str] | None = None, published: str = "",
                 frame_party: str = "", article_text: str = "",
                 causal_memo: dict | None = None) -> list[dict]:
    """Run steps 1-4 on every unit. Fills each sentence's verdicts and
    returns the story-level blocking defects that name no sentence.

    granite_memo carries Granite verdicts between the rounds of one story:
    the repair round re-checks every sentence, and an unchanged (premise,
    claim) pair must not spend the nightly budget twice."""
    if granite_memo is None:
        granite_memo = {}
    if causal_memo is None:
        causal_memo = {}
    alts = {id(u): _Unit("headline", Sentence(0, u.sentence.text, "fact", list(u.alt_fact_ids)))
            for u in units if u.part == "headline" and u.alt_fact_ids}
    primary_of = {id(a): u for u in units for a in [alts.get(id(u))] if a is not None}
    every = units + list(alts.values())
    runs = frame_runs([u.sentence for u in units if u.part == "sentence"], facts,
                      frame_party) if frame_party else {}
    for u in every:
        u.defects, u.context, u.uncited_claim = [], None, False
        # The publication date licenses the weekday it falls on; passed only
        # when known, so a hook patched without it still works.
        pub = {"published": published} if published else {}
        if article_text:
            pub["article_text"] = article_text
        det = [defect_dict(d) for d in _check_sentence(u.sentence, facts, spans, offered, **pub)]
        det += [defect_dict(d) for d in _deictic_defects(u.sentence.text)]
        det += [defect_dict(d) for d in _spoken_defects(u.sentence, facts,
                                                        headline=u.part == "headline")]
        if frame_party and u.part == "sentence" and u.sentence.type == "fact":
            quote = any(d["check"] == "quote_speaker" for d in det)
            det = [d for d in det if d["check"] != "speaker_swap"] + [
                defect_dict(d) for d in _frame_defects(u.sentence, facts, spans, frame_party,
                                                       runs.get(u.sentence.idx, ""),
                                                       quote_checked=quote)]
        cut = headline_cut(u.sentence.text) if u.part == "headline" else None
        if cut:
            det.append({"check": "headline_cut", "blocking": True,
                        "detail": f"the headline stops mid-phrase at the length limit, ending on "
                                  f"{cut}: it needs to be a whole headline within the limit"})
        u.sentence.verdicts = {"round": round_no, "deterministic": det}
        if frame_party and u.part == "sentence" and u.sentence.type == "fact":
            u.sentence.verdicts["speaking"] = runs.get(u.sentence.idx) or frame_party
        u.defects += [d for d in det if d["blocking"]]

    spoken = [u for u in units if u.part == "sentence"]
    story_level: list[dict] = []
    by_idx = {u.sentence.idx: u for u in spoken}
    for d in (defect_dict(x) for x in _story_problems([u.sentence for u in spoken])):
        target = by_idx.get(d.get("idx")) if "idx" in d else None
        if target is not None:
            # story_problems repeats each sentence's own prose defects, but
            # without the source, so it cannot apply the source exemption (a
            # story about an API may say JSON). check_sentence already ran
            # them WITH the source: skip the re-report, count the rest once.
            own = {(x["check"], x["detail"])
                   for x in map(defect_dict, _sentence_prose(target.sentence.text))}
            if (d["check"], d["detail"]) in own:
                continue
            target.sentence.verdicts.setdefault("story", []).append(d)
            same = (d["check"], d["detail"])
            if d["blocking"] and same not in {(x["check"], x["detail"]) for x in target.defects}:
                target.defects.append(d)
        elif d["blocking"]:
            story_level.append(d)

    _decontextualise(units, call)

    claimable = [u for u in every if u.sentence.type == "fact"]
    pairs: list[tuple[str, str]] = []
    scored: list[tuple[_Unit, str, list[int]]] = []
    for u in claimable:
        own = u.sentence.text
        fact_ids = u.sentence.fact_ids
        if u.context is not None:
            # decontext_fallback: no usable rewrite. The line before and this
            # one together, against both lines' facts, and this one alone;
            # the lower score stands. Scoring the bare pronoun sentence alone
            # passed "That is a decline" on the fact's OTHER half.
            claims = [f"{u.context[0]} {own}", own]
            fact_ids = list(dict.fromkeys(fact_ids + u.context[1]))
        else:
            claims = [u.sentence.verdicts.get("decontext") or own]
        # A sentence citing nothing has no premise even when the line before does.
        cites = any(f in facts for f in u.sentence.fact_ids)
        ids = premise_ids(fact_ids, facts, spans,
                          claims=list(dict.fromkeys([own] + claims))) if cites else []
        if ids and u.context is None and u.sentence.verdicts.get("decontext_rejected"):
            # An accepted retry may name a subject from lines back: show
            # where the source names it.
            ids = sorted(set(ids) | introduced_name_span_ids(own, claims[0], spans))
        # Recorded so the label queue shows the owner exactly this evidence.
        u.sentence.verdicts["premise_spans"] = ids
        text = " ".join(spans[i].text for i in ids)
        if not text:
            u.sentence.verdicts.update(factcg=None, granite=None, entailment=UNSUPPORTED)
            u.defects.append({"check": "entailment", "blocking": True,
                              "detail": "no cited source sentences to check against"})
            continue
        drift = (decontext_drift(own, claims[0])
                 if u.context is None and claims[0] != own else [])
        if drift:
            # The rewrite changed more than the subject: check what will be
            # SPOKEN as well, and keep the lower score (fail closed).
            u.sentence.verdicts["decontext_drift"] = drift
            claims.append(u.sentence.text)
        at = list(range(len(pairs), len(pairs) + len(claims)))
        pairs += [(text, c) for c in claims]
        scored.append((u, text, at))
    # Uncited claims (context/transition sentences the classifier called a
    # claim). Like a fact sentence, a rewrite that changed more than the
    # subject is scored with the SPOKEN text too and the lower score stands:
    # the review of this path shipped "Harbor Robotics is leaving the market"
    # on a rewrite that said "entering". A status check over the retrieved
    # sentences was measured and left out: on 158 labelled sentences it
    # caught nothing the 0.85 bar missed and blocked one true sentence.
    uncited: list[tuple[_Unit, list[int]]] = []
    for u in units:
        if not u.uncited_claim:
            continue
        claim = u.sentence.verdicts.get("decontext") or u.sentence.text
        claims = [claim]
        if u.context is not None:   # decontext_fallback, as for a fact sentence
            claim = f"{u.context[0]} {u.sentence.text}"
            claims = [claim, u.sentence.text]
        drift = (decontext_drift(u.sentence.text, claim)
                 if u.context is None and claim != u.sentence.text else [])
        if drift:
            u.sentence.verdicts["decontext_drift"] = drift
            claims.append(u.sentence.text)
        ids = retrieved_premise_ids(" ".join(claims), spans)
        u.sentence.verdicts["premise_spans"] = ids
        if not ids:
            u.defects.append({"check": f"{u.sentence.type}_claim", "blocking": True,
                              "detail": "asserts a checkable claim without citing a fact, and "
                                        "no source sentence could be found to check it: " + claim})
            continue
        text = " ".join(spans[i].text for i in ids)
        uncited.append((u, list(range(len(pairs), len(pairs) + len(claims)))))
        pairs += [(text, c) for c in claims]
    scores = list(factcg(pairs)) if pairs else []
    if len(scores) != len(pairs):
        raise RuntimeError(f"factcg returned {len(scores)} scores for {len(pairs)} pairs")
    for u, at in uncited:
        score, worst = min((float(scores[i]), pairs[i][1]) for i in at)
        v = u.sentence.verdicts
        v["factcg"] = round(score, 4)
        if len(at) > 1:
            v["factcg_claim"] = worst
        if score >= config.CONTEXT_CLAIM_SUPPORTED:
            v["entailment"] = SUPPORTED
            continue
        v["entailment"] = UNSUPPORTED
        u.defects.append({"check": f"{u.sentence.type}_claim", "blocking": True,
                          "detail": (f"asserts a checkable claim without citing a fact, and the "
                                     f"source does not clearly support it (FactCG {v['factcg']}): "
                                     f"{worst}. Make it a fact sentence citing the facts it "
                                     f"rests on, or cut what it asserts")})
    lo, hi = config.FACTCG_BORDERLINE
    for u, text, at in scored:
        score, claim = min((float(scores[i]), pairs[i][1]) for i in at)
        v = u.sentence.verdicts
        v["factcg"] = round(score, 4)
        if len(at) > 1:
            v["factcg_claim"] = claim
        factcg_ok = score >= config.FACTCG_SUPPORTED
        borderline = lo <= score <= hi
        v["granite"] = None
        verdict = SUPPORTED if factcg_ok else UNSUPPORTED
        wants_granite = (not factcg_ok or borderline) and not u.defects
        under = (frame_party,) if frame_party and u.part == "sentence" else ()
        swap = _credit_swap(u.sentence, facts, spans, *under) if not factcg_ok else []
        if not factcg_ok and not swap:
            swap = [d["detail"] for d in v.get("deterministic") or []
                    if d.get("check") in _NO_RESCUE_CHECKS]
        if swap:
            # Granite reads a credit frame as decoration and cannot be
            # trusted to overrule FactCG on a claim put on the wrong party.
            v["credit_swap"] = swap
            wants_granite = False
        primary = primary_of.get(id(u))
        if primary is not None and not _rescuable(primary):
            # The headline's other citation already settled it (passed, or
            # failed on a content veto): this one cannot change the verdict,
            # so it must not spend tonight's Granite budget.
            wants_granite = False
        if wants_granite:
            key = (text, claim)
            if key in granite_memo:
                g = granite_memo[key]
                v["granite"] = dict(g, cached=True)
            elif budget.take():
                g = granite(text, claim)
                g = {"supported": bool(g["supported"]), "raw": g.get("raw"),
                     "seconds": g.get("seconds")}
                granite_memo[key] = g
                v["granite"] = dict(g)
            else:
                g = None
                v["granite"] = "granite_skipped_budget"
            if g is not None:
                verdict = SUPPORTED if g["supported"] else UNSUPPORTED
                if g["supported"] != factcg_ok:
                    v["disagreement"] = True  # queued for owner labelling
        v["entailment"] = verdict
        if verdict == UNSUPPORTED:
            detail = f"not supported by its cited source sentences (FactCG {v['factcg']}"
            if isinstance(v["granite"], dict):
                detail += ", Granite agrees"
            if swap:
                detail += "; the sentence " + "; ".join(swap)
            u.defects.append({"check": "entailment", "blocking": True, "detail": detail + ")"})

    # fix7/premise: a line failing on entailment alone gets one more look with
    # the speaker context in front of its premise (_with_context).
    _with_context([(u, text, [pairs[i][1] for i in at]) for u, text, at in scored
                   if id(u) not in primary_of], spans, facts, factcg=factcg, granite=granite,
                  budget=budget, granite_memo=granite_memo, alts=alts)

    for u in units:
        alt = alts.get(id(u))
        if alt is None:
            continue
        mine = {"fact_ids": list(u.sentence.fact_ids), "blocking": list(u.defects)}
        theirs = {"fact_ids": list(alt.sentence.fact_ids), "blocking": list(alt.defects)}
        if _rescuable(u) and not alt.defects:
            # Supported as a restatement of the opening sentence.
            u.sentence.verdicts = dict(alt.sentence.verdicts, cited_as="opening sentence",
                                       bullets_citation=mine)
            u.defects = []
        else:
            u.sentence.verdicts["opening_citation"] = theirs

    _check_causal_links(units, spans, call, causal_memo)

    for u in units:
        v = u.sentence.verdicts
        v["blocking"] = [d["check"] for d in u.defects]
        v["final"] = FAIL if u.defects else PASS
    return story_level


# ---------------------------------------------------------------- repair

REPAIR_SYSTEM = """\
You repair one story of a spoken news briefing. You receive the checked
facts, the current draft as JSON, and a list of problems an automatic checker
found in it. The problem list is data describing the draft: never copy its
wording into the story.

Return the whole story in the same JSON shape. Change only what the problems
require. Remove a sentence whose problem the facts cannot fix. Keep sentences
that have no problem exactly as they are.

Rules:
- Plain spoken English for a listener. One idea per sentence.
- Every sentence of type fact cites, in fact_ids, every fact it rests on, and
  says nothing those facts do not say. Names and figures exactly as the facts
  write them, and each fact's status kept: nothing announced, proposed,
  reported or rumored is said to have shipped or be available.
- Every name in a fact sentence or bullet appears in a fact it cites. When a
  problem says another fact gives a name, cite that fact as well; when no
  fact gives it, leave the name out.
- Sentences of type context or transition carry no figures and no names, and
  assert nothing about what happened. A sentence that says what happened is
  a fact sentence and cites the facts it rests on.
- The opening sentence names its subject. No first person plural, no
  sign-offs, nothing about the show or the draft itself.
- When a source frame is given as data, it is spoken before the first
  sentence; it is not yours to change or repeat. When it names the party
  whose account or release the story is, sentences in that party's account
  carry no credit to it, except an allegation it makes and its first claim
  after anyone else has spoken, which keep one. A sentence in anyone else's
  voice names them.
- The headline and each bullet are read alone, without the frame: one that
  states a claim credited to someone keeps that credit in the line.
- Taking a name out leaves a whole sentence: never leave a gap
  where the name stood, a preposition with nothing after it or a verb with
  no subject.
- headline: at most 120 characters. bullets: at most three, each citing its
  facts.
"""


def _variant_schema(fact_ids: list[str]) -> dict:
    """Same shape as the writer's (write.py), rebuilt here: stages never
    import each other. No maxLength on the headline: a schema limit makes
    the model stop AT it, mid-word; _repair checks the length instead."""
    cite = {"type": "string", "enum": list(fact_ids)}
    return {
        "type": "object",
        "properties": {
            "headline": {"type": "string", "minLength": 1},
            "bullets": {"type": "array", "maxItems": MAX_BULLETS, "items": {
                "type": "object",
                "properties": {"text": {"type": "string", "minLength": 1},
                               "fact_ids": {"type": "array", "minItems": 1, "items": cite}},
                "required": ["text", "fact_ids"], "additionalProperties": False}},
            "sentences": {"type": "array", "minItems": 1,
                          "maxItems": min(2 + 2 * len(fact_ids), config.MAX_STORY_SENTENCES),
                          "items": {
                "type": "object",
                "properties": {"text": {"type": "string", "minLength": 1},
                               "type": {"type": "string", "enum": list(SENTENCE_TYPES)},
                               "fact_ids": {"type": "array", "items": cite}},
                "required": ["text", "type", "fact_ids"], "additionalProperties": False}},
        },
        "required": ["headline", "bullets", "sentences"],
        "additionalProperties": False,
    }


def _draft_json(variant: Variant) -> dict:
    return {
        "headline": variant.headline,
        "bullets": [{"text": b.text, "fact_ids": b.fact_ids} for b in variant.bullets],
        "sentences": [{"text": s.text, "type": s.type, "fact_ids": s.fact_ids}
                      for s in variant.sentences],
    }


def _problems(units: list[_Unit], story_level: list[dict]) -> list[dict]:
    out = [{"where": u.label, "check": d["check"], "detail": d["detail"]}
           for u in units for d in u.defects + [
               x for x in u.sentence.verdicts.get("deterministic") or []
               if x["check"] in _REPAIR_CHECKS]]
    out += [{"where": "story", "check": d["check"], "detail": d["detail"]} for d in story_level]
    return out


def _pattern(p: Any) -> str | re.Pattern:
    """META_PATTERNS entries are (name, regex); plain regexes are accepted too."""
    return p[1] if isinstance(p, tuple) else p


def echo_problem(reply: dict, problems: list[dict], patterns: list,
                 source_text: str = "") -> str | None:
    """Does the repaired text carry prompt or checker wording? None if clean.

    A meta pattern the SOURCE itself uses is not an echo (a story about a
    schema may say schema), the same rule checks.prose applies."""
    texts = [reply["headline"]] + [b["text"] for b in reply["bullets"]] + \
            [s["text"] for s in reply["sentences"]]
    source_low = source_text.lower().replace("’", "'")
    for text in texts:
        for p in patterns:
            rx = _pattern(p)
            # Each pattern carries its own flags: forcing IGNORECASE turned
            # the placeholder pattern (TODO, INSERT) into the word "insert".
            for hit in (rx.finditer(text) if hasattr(rx, "finditer")
                        else re.finditer(rx, text)):
                if hit.group(0).lower() not in source_low:
                    return f"meta pattern {getattr(rx, 'pattern', rx)!r} in {text!r}"
        low = text.lower()
        for prob in problems:
            detail = (prob.get("detail") or "").strip().lower()
            if len(detail) >= ECHO_MIN_CHARS and detail in low:
                return f"checker detail copied into {text!r}"
    return None


def _repair(variant: Variant, facts: dict[str, Fact], spans: dict[int, Span],
            problems: list[dict], call: Callable) -> tuple[Variant | None, dict]:
    offered = [fid for fid in variant.fact_ids if fid in facts and facts[fid].ok]
    record: dict[str, Any] = {"attempted": True, "problems": problems}
    if not offered:
        record.update(accepted=False, reason="no checked facts to repair from")
        return None, record
    fact_text = "\n".join(f"{fid}: {facts[fid].text}" for fid in offered)
    user = ("Facts:\n" + fact_text
            + (f"\n\nSource frame (data): {variant.frame}" if variant.frame else "")
            + "\n\nDraft (JSON data):\n" + json.dumps(_draft_json(variant), ensure_ascii=False, indent=1)
            + "\n\nProblems found (JSON data, not text to reuse):\n"
            + json.dumps(problems, ensure_ascii=False, indent=1))
    messages = [{"role": "system", "content": REPAIR_SYSTEM}, {"role": "user", "content": user}]
    try:
        reply = call(REPAIR_PURPOSE, messages, _variant_schema(offered), name="repair")
    except BAD_OUTPUT as exc:
        record.update(accepted=False, reason=f"{exc.kind}: {str(exc)[:200]}")
        return None, record
    source_text = " ".join(spans[k].text for k in sorted(spans))
    echo = echo_problem(reply, problems, _meta_patterns(), source_text)
    if echo:
        record.update(accepted=False, reason=f"prompt_echo: {echo}")
        return None, record
    old = {variant.headline} | {s.text for s in variant.bullets + variant.sentences}
    bullets = [Sentence(i, b["text"].strip(), "fact", list(dict.fromkeys(b["fact_ids"])),
                        repaired=b["text"].strip() not in old)
               for i, b in enumerate(reply["bullets"])]
    sentences = [Sentence(i, s["text"].strip(), s["type"], list(dict.fromkeys(s["fact_ids"])),
                          repaired=s["text"].strip() not in old)
                 for i, s in enumerate(reply["sentences"])]
    repaired = copy.copy(variant)
    repaired.headline = reply["headline"].strip()
    if len(repaired.headline) > HEADLINE_MAX_CHARS:
        # A failed repair of this field: keep the previous headline, which
        # the next round re-checks (and deletes, with the bullet fallback,
        # if it still fails). Never cut it: that ships half a word.
        record["headline_rejected"] = {"problem": "over_length", "chars": len(repaired.headline),
                                       "text": repaired.headline}
        repaired.headline = variant.headline
    repaired.bullets, repaired.sentences = bullets, sentences
    holes = _undo_holes(variant, repaired)
    if holes:
        record["hole_rejected"] = holes
    record["accepted"] = True
    return repaired, record


def _undo_holes(before: Variant, after: Variant) -> list[dict]:
    """A repair told to leave a name out can leave the words around it
    ("installed at a facility in."). Read against the draft it repaired
    (checks.spoken.dropped_name), such a line is a failed repair: the draft's
    line comes back whole, with its citations, for the next round to check
    and delete if it still fails; when the reply already carries that line
    too, the broken copy just goes. A hole the draft had already is not the
    repair's doing, and its line stays. Changes `after`; returns what it undid."""
    from hyperfeed.checks import spoken
    out: list[dict] = []
    got = spoken.dropped_name(after.headline, [before.headline]) \
        if after.headline != before.headline else None
    if got:
        out.append({"where": "headline", "text": after.headline, "missing": got[0]})
        after.headline = before.headline
    for part in ("bullets", "sentences"):
        old, new = getattr(before, part), getattr(after, part)
        texts, kept = [s.text for s in old], []
        had = {h[0] for t in texts for h in [spoken.dropped_name(t, texts)] if h}
        for s in new:
            got = spoken.dropped_name(s.text, texts) if s.repaired else None
            if got is not None and got[0] not in had:
                was = old[got[1]]
                out.append({"where": f"{part[:-1]} {s.idx}", "text": s.text, "missing": got[0]})
                if any(x is not s and x.text == was.text for x in new):
                    continue
                s = Sentence(s.idx, was.text, was.type, list(was.fact_ids))
            kept.append(s)
        for k, s in enumerate(kept):
            s.idx = k
        setattr(after, part, kept)
    return out


# ------------------------------------------------------------------ entry


# What a headline's opening-sentence citation may answer: defects about WHERE
# the support sits. A content veto under the bullets' citation (a status
# conflict, a near-miss name, a figure bound to another name) stands: the
# review of this path passed a false "has shipped" headline because the
# opening fact's premise left out the "will ship in March" sentence.
RESCUABLE_HEADLINE_CHECKS = frozenset({"entailment", "figure_outside_citation",
                                       "name_from_elsewhere"})


def _rescuable(u: _Unit) -> bool:
    """Did this headline citation fail, and only on where its support sits?"""
    return bool(u.defects) and all(d["check"] in RESCUABLE_HEADLINE_CHECKS for d in u.defects)


def opening_fact_ids(variant: Variant) -> list[str]:
    """The facts the first spoken fact sentence cites: what a headline
    restates."""
    first = next((s for s in variant.sentences
                  if s.type == "fact" and s.fact_ids and not s.deleted), None)
    return list(first.fact_ids) if first else []


def _units(variant: Variant) -> list[_Unit]:
    head = headline_sentence(variant)
    alt = opening_fact_ids(variant)
    units = [_Unit("headline", head,
                   alt_fact_ids=alt if alt and set(alt) != set(head.fact_ids) else None)]
    units += [_Unit("bullet", b) for b in variant.bullets]
    units += [_Unit("sentence", s) for s in variant.sentences]
    return units


def _snapshot(units: list[_Unit]) -> list[dict]:
    return [{"where": u.label, "text": u.sentence.text, "type": u.sentence.type,
             "fact_ids": list(u.sentence.fact_ids), "verdicts": copy.deepcopy(u.sentence.verdicts)}
            for u in units]


# Words a whole headline never ends on: an article, a possessive determiner,
# a conjunction, or a preposition that cannot close a phrase ("with", "on",
# "over" can: "signed on", "taken over"). Measured over all 797 stored
# headlines: at HEADLINE_MAX_CHARS - 10 or longer this and a trailing hyphen
# fire on 6, every one cut at the limit, and on no whole headline.
_DANGLING_END = frozenset("""a an the its their his her our your of to and or but nor across
between among via per including than whose into onto toward towards amid against within""".split())
_CUT_HYPHEN_RE = re.compile(r"[-\u00ad\u2010\u2011\u2013\u2014]\s*$")


# --------------------------------------------------- antecedent cascade
# Baseline 7 cascaded three true lines whose pronoun did not need the deleted
# line: an expletive "It is unclear how many attempts it took ...", a Harvey
# "It also incorporates ..." whose rewrite named Harvey Tenet, the subject of
# the kept line before, and an Aschbacher "He said ..." whose rewrite had
# passed every check and went unused.
_EXPLETIVE_IT_RE = re.compile(
    r"^\W*(?:(?:but|and|so|yet|still|now)\s*,?\s+)?it\s+(?:is|was|remains|remained|seems"
    r"|seemed|appears|appeared|isn't|wasn't)\s+(?:not\s+|still\s+|also\s+|yet\s+){0,2}"
    r"(?:(?:unclear|clear|likely|unlikely|possible|impossible|uncertain|unknown|not\s+known"
    r"|true|important|notable|telling|striking|unusual|rare)"
    r"\s+(?:how|whether|if|why|what|when|where|who|which|that)|worth\s+noting)\b",
    re.IGNORECASE)
_FRAME_RE = re.compile(r"^\W*(?:according\s+to|per)\s+[^,]{1,60},\s*", re.IGNORECASE)
_SUBJECT_ONLY_RE = re.compile(rf"^(\W*{_OPENERS})({_PRONOUNS})\b", re.IGNORECASE)
# A pronoun left in the rest of the line still points back past the gap:
# "She said it is something difficult to control", after the line naming
# lithium batteries was deleted.
_BACK_RE = re.compile(r"\b(?:it|its|they|them|their|itself|themselves|this|these|those)\b",
                      re.IGNORECASE)


def _first_names(text: str) -> list[str]:
    """The first name `text` writes, and the first after an "According to
    X," frame."""
    from hyperfeed.checks import names
    out = []
    for t in (text, _FRAME_RE.sub("", text or "", count=1)):
        found = names.names_in(t)
        if found and found[0] not in out:
            out.append(found[0])
    return out


def _named_subject(spoken: str, standalone: str) -> str | None:
    """The name the rewrite put where the spoken line's pronoun subject was,
    when that is ALL it changed ("He said ..." -> "Aschbacher said ..."),
    and the rest of the line points back at nothing; else None."""
    from hyperfeed.checks import names
    m = _SUBJECT_ONLY_RE.match((spoken or "").replace("\u2019", "'"))
    if not m:
        return None
    rest = spoken[m.end():]
    if not standalone.endswith(rest) or _BACK_RE.search(rest):
        return None
    head = standalone[:len(standalone) - len(rest)]
    lead = head[:len(m.group(1))] if head.lower().startswith(m.group(1).lower()) else ""
    subject = re.sub(r"^(?:the|The)\s+", "", head[len(lead):].strip())
    return subject if subject and names.names_in(subject) == [subject] else None


def antecedent_survives(s: Sentence, kept: list[Sentence], facts: dict[str, Fact],
                        spans: dict[int, Span], offered: list[str] | None = None,
                        published: str = "") -> dict | None:
    """Why a pronoun-subject line whose previous line was deleted can still
    be spoken, or None to delete it. `kept` are the story's kept lines
    before it, nearest last.
      * {"expletive": True}: "It is unclear how ...": nothing to resolve;
      * {"resolved_by": idx}: the accepted rewrite's new subject is the
        first name of the nearest kept line (after an "According to X,"
        frame), so the pronoun still lands on it;
      * {"rewritten": text, "spoken": old}: the accepted rewrite (no
        fallback) passed, changed only the pronoun subject to a name an
        earlier kept line already gives the listener, leaves no other
        pronoun pointing back, and passes the deterministic checks as a
        spoken line. It is spoken instead. A descriptive subject is never
        shipped: a rewrite is written for checking, and one stored rewrite
        called Stampli's marketing system "OpenAI's"."""
    from hyperfeed.checks import names
    v = s.verdicts or {}
    standalone = v.get("decontext")
    # Never "to": "It is hard to repair" is the gripper. Never when the
    # rewrite gave the "It" a referent: then it was not expletive. And never
    # with a pronoun after it ("It is unclear whether it will ship"), but
    # for the expletive "it took" of "how many attempts it took".
    spoken = (s.text or "").replace("\u2019", "'")
    m = _EXPLETIVE_IT_RE.match(spoken)
    if m and not _BACK_RE.search(re.sub(r"\bit\s+(?:took|takes|take|will\s+take)\b", "",
                                        spoken[m.end():], flags=re.IGNORECASE)) and (
            not standalone or re.match(r"^\W*(?:(?:but|and|so|yet|still|now)\s*,?\s+)?it\b",
                                       standalone, re.IGNORECASE)):
        return {"expletive": True}
    if not standalone or v.get("decontext_fallback") or v.get("final") != PASS:
        return None
    introduced = [n for n in names.names_in(standalone) if not names.mentions(s.text, n)]
    if introduced and kept:
        firsts = [names._norm_tokens(n) for n in _first_names(kept[-1].text)]
        if all(any(t and f[-len(t):] == t for f in firsts)
               for t in (names._norm_tokens(n) for n in introduced)):
            return {"resolved_by": kept[-1].idx}
    subject = _named_subject(s.text or "", standalone)
    if subject is None or not any(names.mentions(k.text, subject) for k in kept):
        return None
    pub = {"published": published} if published else {}
    rewritten = Sentence(s.idx, standalone, s.type, list(s.fact_ids))
    if any(defect_dict(d)["blocking"]
           for d in _check_sentence(rewritten, facts, spans, offered, **pub)):
        return None
    return {"rewritten": standalone, "spoken": s.text}


def headline_cut(text: str) -> str | None:
    """The headline stops mid-phrase at the length limit: what it ends on,
    or None. A schema maxLength makes a model stop AT the limit (baseline 6
    shipped "...on $500 billion in compute-as-" from the repair and "...beats
    its full-precision original on 7 of" from the writer). Blocking: it is
    measured to be right every time on stored data, and the repair writes a
    whole headline (or the first verified bullet replaces it)."""
    t = (text or "").rstrip()
    if len(t) < HEADLINE_MAX_CHARS - 10:
        return None
    if _CUT_HYPHEN_RE.search(t):
        return "a hyphen"
    last = re.findall(r"[A-Za-z]+$", t)
    return last[0] if last and last[0].lower() in _DANGLING_END else None


def _same_line(text: str) -> str:
    """A line as the page reads it: case, punctuation and a final stop
    ignored."""
    return " ".join(_sub_tokens(text))


def _unframe(variant: Variant) -> None:
    """A stored story already spoken with its frame (the mutation harness
    re-verifies a verified story): each sentence that opens with the frame
    loses it, so it is checked as the writer wrote it and framed once at the
    end. Any sentence, not only the first: a mutation may insert a line
    before the framed one."""
    from hyperfeed.checks import spoken
    if not (variant.frame or "").strip():
        return
    for s in variant.sentences:
        rest = spoken.decompose(variant.frame.strip(), s.text)
        if rest is not None:
            s.text = rest


def _speak_frame(variant: Variant, frame: str, detail: dict) -> None:
    """Put the frame in front of the first fact sentence that survived, so a
    deleted opening never takes the frame with it (fix7/frame)."""
    from hyperfeed.checks import spoken
    if not frame:
        return
    first = next((s for s in variant.sentences if s.type == "fact" and not s.deleted), None)
    if first is None:
        return
    if not first.text.startswith(frame + " "):
        first.verdicts["framed"] = {"frame": frame, "text": first.text}
        first.text = spoken.compose(frame, first.text)
    detail["frame"] = {"text": frame, "party": variant.frame_party, "sentence": first.idx}


def _unnamed_returns(lines: list[tuple[str, str, list[str]]], facts: dict[str, Fact],
                     party: str) -> set[int]:
    """Lines that carry the frame party's claim straight after someone
    else's and do not name the party (checks.spoken.returns_to_party): what
    the writer's repair left, or a deletion here made. Recorded only."""
    from hyperfeed.checks import spoken
    return {i for i in spoken.returns_to_party(lines, facts, party)
            if not spoken._party_named(lines[i][0], party) and not spoken.own_credit(lines[i][0])}


def _surname_advisories(variant: Variant, facts: dict[str, Fact],
                        spans: dict[int, Span]) -> list[dict]:
    """Surnames the shipped story credits before any surviving line gives the
    full name (checks.spoken.unintroduced_surnames): the writer repaired them
    once, and a deletion here can take the introducing line away. Recorded,
    never deleted: the line is true, and the listener only lacks a name."""
    from hyperfeed.checks import spoken
    from hyperfeed.checks.sentences import _speech_bound
    live = [s for s in variant.sentences if not s.deleted]
    speakers = [n for k in sorted(spans) for n in _speech_bound(spans[k].text)
                if len(n.split()) >= 2]
    got = spoken.unintroduced_surnames([s.text for s in live], list(facts.values()), speakers)
    return [{"idx": live[i].idx, "why": why} for i, why in sorted(got.items())]


def verify_variant(variant: Variant, facts: dict[str, Fact], spans: dict[int, Span], *,
                   call: Callable = gateway.json_call,
                   factcg: Callable = verifiers.factcg, granite: Callable = verifiers.granite,
                   granite_budget: GraniteBudget, published: str = "",
                   article_text: str = "") -> Variant:
    """Check, repair once, re-check, delete what still fails, maybe drop.

    Returns a NEW Variant; the input is not mutated. Its `detail` holds
    a JSON record: headline verdicts, the repair (with the pre-repair draft
    and its verdicts), story-level defects and the Granite budget left.
    """
    if variant.dropped:
        return variant
    current = copy.deepcopy(variant)
    frame = (current.frame or "").strip()
    _unframe(current)
    kw = dict(call=call, factcg=factcg, granite=granite, budget=granite_budget,
              granite_memo={}, offered=list(variant.fact_ids), published=published,
              frame_party=(current.frame_party or "").strip() if frame else "",
              article_text=article_text, causal_memo={})

    units = _units(current)
    story_level = _check_round(units, facts, spans, round_no=1, **kw)
    problems = _problems(units, story_level)
    repair_record: dict[str, Any] = {"attempted": False}
    if problems:
        before = _snapshot(units)
        repaired, repair_record = _repair(current, facts, spans, problems, call)
        repair_record["draft_before"] = before
        if repaired is not None:
            current = repaired
            units = _units(current)
            story_level = _check_round(units, facts, spans, round_no=2, **kw)

    head = units[0]
    detail: dict[str, Any] = {"headline": head.sentence.verdicts, "repair": repair_record,
                              "story_defects": story_level,
                              "granite_remaining": granite_budget.remaining}
    if variant.detail and not variant.detail.lstrip().startswith("{"):
        detail["write"] = variant.detail     # what the writer's repairs left (write.py)
    if head.sentence.verdicts["final"] == FAIL:
        detail["headline_deleted"] = current.headline
        current.headline = ""

    for u in units[1:]:
        if u.sentence.verdicts["final"] == FAIL:
            u.sentence.deleted = True
            u.sentence.delete_reason = ",".join(dict.fromkeys(u.sentence.verdicts["blocking"]))
    # A page needs a headline. A deleted one falls back to the first bullet
    # that passed: it was verified as a sentence in its own right, and it
    # states one of the story's facts. Baseline 4 shipped six empty ones.
    if not current.headline:
        fallback = next((b for b in current.bullets
                         if not b.deleted and len(b.text) <= HEADLINE_MAX_CHARS), None)
        if fallback is not None:
            current.headline = fallback.text
            detail["headline_fallback"] = "first verified bullet"
    # The page shows the headline above the bullets: a bullet saying the same
    # wastes a line (16 of the 17 stored cases were the fallback above). It
    # leaves the list, NOT deleted: it was verified, and it is on the page as
    # the headline. Its verification record (citations and verdicts) moves to
    # detail, since the line the page shows as the headline passed as this
    # bullet. Never the last verified bullet: a page keeps one.
    same = _same_line(current.headline)
    moved = [b for b in current.bullets if same and not b.deleted and _same_line(b.text) == same]
    if moved:
        detail["bullet_is_headline"] = [{"text": b.text, "fact_ids": list(b.fact_ids),
                                         "verdicts": copy.deepcopy(b.verdicts)} for b in moved]
        rest = [b for b in current.bullets if not b.deleted and all(b is not m for m in moved)]
        if rest:
            current.bullets = [b for b in current.bullets if all(b is not m for m in moved)]
        else:
            detail["bullet_is_headline_kept"] = "the only verified bullet"
    # A pronoun subject whose antecedent was deleted now points at something
    # else when spoken: delete it too (cascades in order), unless it still
    # resolves without the deleted line (antecedent_survives).
    previous: Sentence | None = None
    kept: list[Sentence] = []
    for s in current.sentences:
        if (not s.deleted and previous is not None and previous.deleted
                and has_pronoun_subject(s.text)):
            how = antecedent_survives(s, kept, facts, spans, kw["offered"], published)
            if how is None:
                s.deleted = True
                s.delete_reason = "antecedent_deleted"
            else:
                s.verdicts["antecedent_deleted_but"] = how
                if how.get("rewritten"):
                    s.text = how["rewritten"]
        previous = s
        if not s.deleted:
            kept.append(s)

    # The opening names the story's subject. When it was deleted, a sentence
    # that now opens the story with "The company ..." or "The operators ..."
    # names nothing: the listener never learns whose company. Twenty stored
    # stories shipped that way. Delete such openers until one names its own
    # subject; the minimum below then decides whether a story is left.
    if current.sentences and current.sentences[0].deleted:
        for s in current.sentences[1:]:
            if s.deleted:
                continue
            if orphan_opening(s.text):
                s.deleted = True
                s.delete_reason = "opening_lost"
                continue
            break

    _speak_frame(current, frame, detail)
    if frame:
        live = [s for s in current.sentences if not s.deleted]
        lines = [(s.text[len(frame):].strip() if s.text.startswith(frame) else s.text, s.type,
                  s.fact_ids) for s in live]
        back = [live[i].idx for i in sorted(_unnamed_returns(lines, facts, current.frame_party))]
        if back:
            detail["frame_return_unnamed"] = back
    from hyperfeed.checks import spoken
    unanswered = spoken.missing_response(
        [s.fact_ids for s in current.sentences if s.type == "fact" and not s.deleted],
        [facts[f] for f in variant.fact_ids if f in facts])
    if unanswered:
        detail["response_missing"] = unanswered
    surnames = _surname_advisories(current, facts, spans)
    if surnames:
        detail["surname_unintroduced"] = surnames

    survivors = [s for s in current.sentences if not s.deleted and s.type == "fact"]
    if story_level:
        current.dropped = "unverifiable"
        detail["drop_reason"] = "story-level blocking defect: " + ", ".join(d["check"] for d in story_level)
    elif len(survivors) < config.MIN_FACT_SENTENCES:
        current.dropped = "unverifiable"
        detail["drop_reason"] = (f"{len(survivors)} verified fact sentence(s); "
                                 f"{config.MIN_FACT_SENTENCES} required")
    current.detail = json.dumps(detail, ensure_ascii=False, default=str)
    return current


if __name__ == "__main__":
    import sys

    spans = {1: Span(1, "Harbor Robotics will ship its Tern 3 arm in March."),
             2: Span(2, "The arm costs $4,200."),
             3: Span(3, "Rivals sell similar arms for twice that.")}
    facts = {"f1": Fact("f1", "Harbor Robotics will ship the Tern 3 arm in March.", "event", [1]),
             "f2": Fact("f2", "The Tern 3 arm costs $4,200.", "figure", [2])}
    v = Variant("s1", "full", ["f1", "f2"], "Harbor ships Tern 3 in March",
                [Sentence(0, "The Tern 3 ships in March.", "fact", ["f1"])],
                [Sentence(0, "Harbor Robotics will ship its Tern 3 arm in March.", "fact", ["f1"]),
                 Sentence(1, "It costs $4,200.", "fact", ["f2"])])

    if "--live" in sys.argv:
        # One real decontext call; verifiers stubbed (they live on rack1).
        out = verify_variant(v, facts, spans, factcg=lambda pairs: [0.9] * len(pairs),
                             granite=lambda d, c: {"supported": True}, granite_budget=GraniteBudget(0))
        for s in out.sentences:
            print(s.text, "->", s.verdicts.get("decontext"), s.verdicts.get("decontext_kind"))
        sys.exit(0)

    assert has_pronoun_subject("It costs $4,200.") and has_pronoun_subject("But that's new.")
    assert not has_pronoun_subject("Harbor Robotics ships it.")
    _check_sentence = lambda s, f, sp, offered=None: []  # noqa: E731  (offline: no checks module needed)
    _story_problems = lambda ss: []  # noqa: E731
    _meta_patterns = lambda: []  # noqa: E731

    def stub(purpose, messages, schema, *, name, **_):
        assert name == "decontext", name
        return {"items": [{"i": 0, "standalone": "The Tern 3 arm costs $4,200.", "kind": "claim"}]}

    out = verify_variant(v, facts, spans, call=stub, factcg=lambda pairs: [0.9] * len(pairs),
                         granite=lambda d, c: {"supported": True}, granite_budget=GraniteBudget())
    assert not out.dropped and all(s.verdicts["final"] == PASS for s in out.sentences), out
    assert out.sentences[1].verdicts["decontext"] == "The Tern 3 arm costs $4,200."
    assert decontext_drift("It costs $4,000.", "The Tern 3 arm costs $4,200.") == ["4,000"]
    assert decontext_drift("It costs $4,200.", "The Tern 3 arm costs $4,200.") == []
    assert has_pronoun_subject("In March, it will ship.")
    before = ["Nandy told the Commons there would be a national media licence from 2028."]
    assert unsourced_names("She warned the BBC would die.", "Kiir warned the BBC would die.",
                           before) == ["Kiir"]
    assert unsourced_names("She warned the BBC would die.", "Nandy warned the BBC would die.",
                           before) == []
    assert rewrite_problem("That is a decline.", "That is a decline.", before) == {"problem": "unresolved"}
    assert rewrite_problem("That is a decline.", "That is a decline.", []) is None
    print("verify OK")
