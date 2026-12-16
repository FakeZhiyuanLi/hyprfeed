"""One deterministic prose check: is this copy, or is it the notes read aloud?

This file used to also hold rhythm gates — a sentence-length ceiling, a
minimum stdev, a minimum range. They are gone, and the reason is worth
keeping, because they will look like an obvious addition again.

RHYTHM WAS A PROXY FOR READING WELL, AND PROXIES GET GAMED. In run1 the writer
produced "But the full ARC-AGI-3 benchmark was not the one being tested. The
public set only." — a passive contortion plus a four-word fragment. The
fragment moved sentence-length stdev from 2.33 to 2.69, across a 2.5
threshold. The gate did not catch a bad sentence; it commissioned one. The
tuning history said the same thing more quietly: the mean-based rule rejected
[6, 13, 4, 10], which reads fine, and every threshold here needed retuning
against the next counterexample. A statistic cannot approximate taste.

What replaces them is checks/style.py — one call, to a model from a different
family than the writer, asked to read the script aloud and quote what sounds
machine-made. It fails open by design; see that module.

WHAT STAYS IS MECHANICAL. find_passthrough is not a taste judgment: it is a
regression test for draft.py concatenating report slots verbatim, which
shipped once. A substring comparison cannot be argued out of a verdict, and
no model beats it at its own job.
"""

import re

# Reject at this many consecutive words shared with the notes. Deliberately
# generous: a script legitimately reuses a technical phrase, and this should
# catch passthrough, not paraphrase.
MAX_VERBATIM_RUN = 8

# A run must ALSO carry this many words the writer could have chosen
# differently — not stopwords, not figures, not names. Measured against the
# real failure: "38.3% on the ARC-AGI-3 public set" is 8 tokens with 2
# authorial words and no paraphrase, while genuine passthrough runs 8+ words
# of ordinary prose. 5 rejects the notes read aloud and passes an unavoidable
# identifier.
MIN_CONTENT_RUN = 5


_SMART_PUNCTUATION = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"',
                                    "–": "-", "—": "-", " ": " "})


def unify_punctuation(text: str) -> str:
    """Curly quotes to straight. Publishers type ’ and writers type ' — a
    verbatim comparison that does not account for it demands text no writer
    would produce."""
    return text.translate(_SMART_PUNCTUATION)


def quote_matches(quote: str, script: str) -> bool:
    """Is the quote reproduced in the script, allowing only for typography
    and trailing punctuation? This is the same check checks/quotes.py will
    apply, so drafting must not pass anything it would fail."""
    needle = " ".join(normalise(quote))
    hay = " ".join(normalise(script))
    return bool(needle) and needle in hay


def normalise(text: str) -> list[str]:
    """Words for comparison. Interior periods survive ("3.5", "torch.compile")
    but a trailing one does not, so "package" and "package." are one word."""
    words = re.sub(r"[^a-z0-9%$. ]", " ", unify_punctuation(text).lower()).split()
    return [w.strip(".") or w for w in words]


def _is_inert(words: list[str]) -> bool:
    """A run made only of names, numbers and units is not passthrough — there
    is no other way to say "$5 billion" or "Claes de Vreese"."""
    return all(re.fullmatch(r"[\d.,%$]+|[a-z]{1,3}", w) or w in _NAMEY
               for w in words)


_NAMEY: set[str] = set()

# Function words only. These carry no authorial choice, so a run made of
# figures, names and these is unavoidable rather than copied. Deliberately
# short: adding content words ("scored", "reduced", "tripled") would start
# excusing real passthrough, which is the whole thing this gate catches.
_STOPWORDS = frozenset("""
a an the of on in at to for from with by and or but its it is was were be been
that this these those as into over under after before than then so
""".split())


def longest_shared_run(sentence: str, notes: str, *,
                       proper_nouns: set[str] | None = None,
                       min_content: int = 0) -> tuple[int, str]:
    """Longest run of consecutive words shared between a sentence and the
    notes. Returns (length, the shared text).

    min_content skips runs carrying fewer than that many AUTHORIAL words —
    words that are not stopwords, figures or names. Only the passthrough gate
    wants this: it asks "did the writer copy the notes", and a benchmark's
    name and score have no paraphrase. The caption check asks the opposite
    question — "is this the same text twice" — where a repeated run of names
    and figures is exactly the duplication it must catch, so it leaves this
    at 0.
    """
    a, b = normalise(sentence), normalise(notes)
    if not a or not b:
        return 0, ""
    names = {n.lower() for n in (proper_nouns or set())}
    best, best_text = 0, ""
    # positions in b for each word, so we only extend from real matches
    index: dict[str, list[int]] = {}
    for j, word in enumerate(b):
        index.setdefault(word, []).append(j)
    for i in range(len(a)):
        for j in index.get(a[i], ()):
            k = 0
            while i + k < len(a) and j + k < len(b) and a[i + k] == b[j + k]:
                k += 1
            if k > best:
                run = a[i:i + k]
                # A run of only numbers, units and proper nouns is unavoidable.
                #
                # Stopwords do not count toward "avoidable" either. "38.3% on
                # the ARC-AGI-3 public set" is 8 words and has no paraphrase —
                # every content word is a figure or a product name, and the
                # only other words are `on`, `the`, `public`, `set`. Requiring
                # the run to be ENTIRELY names failed it and made the story
                # undraftable. Judge on the words the writer could have chosen
                # differently.
                content = [w for w in run if w not in _STOPWORDS
                           and not re.fullmatch(r"[\d.,%$]+", w)
                           and w not in names]
                # Score the run by the words the writer COULD have chosen
                # differently. "38.3% on the ARC-AGI-3 public set" is 8 tokens
                # but only `public` and `set` are authorial — there is no
                # paraphrase of a benchmark's name and score, and counting raw
                # tokens made that story undraftable across three redrafts.
                # An 8-word run of ordinary prose still has 8 content words.
                if len(content) < min_content:
                    continue
                best, best_text = k, " ".join(run)
    return best, best_text


def proper_nouns_in(*texts: str) -> set[str]:
    """Name tokens from `texts`: unavoidable in any retelling, so a run made
    only of these (plus figures and stopwords) is not passthrough.

    Hyphenated and alphanumeric identifiers matter as much as capitalised
    words. `ARC-AGI-3` normalises to three tokens — `arc`, `agi`, `3` — and a
    pattern of `[A-Z][a-zA-Z]+` misses the digit, so "38.3% on the ARC-AGI-3
    public set" was flagged as 8 words of passthrough when it has no
    paraphrase at all, making that story undraftable across three redrafts.

    Lives here rather than in a stage because both the per-story writer and
    the segment writer need exactly this set, and a second copy would drift.
    """
    names: set[str] = set()
    for text in texts:
        text = text or ""
        names.update(re.findall(r"\b[A-Z][a-zA-Z]+\b", text))
        # Product and benchmark names: ARC-AGI-3, GPT-5.6, K2.6, Llama-3.
        for token in re.findall(r"\b[A-Za-z]+(?:[-.][A-Za-z0-9]+)+\b", text):
            names.update(re.findall(r"[a-z0-9]+", token.lower()))
    return names


def find_passthrough(sentences: list[str], notes: str, *,
                     exempt: list[str] | None = None,
                     proper_nouns: set[str] | None = None,
                     limit: int = MAX_VERBATIM_RUN) -> list[dict]:
    """Sentences that reuse `limit`+ consecutive words from the notes.

    exempt holds text that MUST be verbatim — the quote slot. A sentence
    carrying an exempt span has that span removed before comparison, so a
    correctly quoted sentence is judged on its own words only.
    """
    findings = []
    for sentence in sentences:
        stripped = sentence
        for span in (exempt or []):
            if span:
                stripped = _remove_span(stripped, span)
        run, text = longest_shared_run(stripped, notes, proper_nouns=proper_nouns,
                                       min_content=MIN_CONTENT_RUN)
        if run >= limit:
            findings.append({"sentence": sentence, "run_words": run, "shared": text})
    return findings


def _remove_span(sentence: str, span: str) -> str:
    """Remove an exempt span (a verbatim quote) from a sentence, tolerating
    the requoting and punctuation the writer may add around it."""
    needle = normalise(span)
    hay = normalise(sentence)
    if not needle:
        return sentence
    for i in range(len(hay) - len(needle) + 1):
        if hay[i:i + len(needle)] == needle:
            return " ".join(hay[:i] + hay[i + len(needle):])
    # Not found whole: fall back to dropping the words it contains.
    return " ".join(w for w in hay if w not in set(needle))


if __name__ == "__main__":
    notes = ("The Trump administration allocated $5 billion to AI-focused research "
             "grants while proposing a policy plan that shifts federal science "
             "funding away from universities toward individual researchers and "
             "private companies.")

    passthrough = ("The Trump administration allocated $5 billion to AI-focused "
                   "research grants while proposing a policy plan that shifts "
                   "federal science funding away from universities.")
    run, shared = longest_shared_run(passthrough, notes)
    print(f"passthrough sentence: {run}-word shared run")
    assert run >= MAX_VERBATIM_RUN

    written = "Washington just put $5 billion into AI research."
    run, shared = longest_shared_run(written, notes)
    print(f"written sentence:     {run}-word shared run ({shared!r})")
    assert run < MAX_VERBATIM_RUN, shared

    # A verbatim quote must not count as passthrough.
    quote = "You cannot use venture capital to force breakthroughs while selling the patent"
    quoted_notes = notes + " " + quote
    sentence = f'AI professor Claes de Vreese: "{quote}."'
    assert find_passthrough([sentence], quoted_notes, exempt=[quote]) == []
    assert find_passthrough([sentence], quoted_notes) != []
    print("verbatim quote exempted correctly")

    # The unavoidable-identifier case: 8 tokens, 2 of them authorial.
    bench_notes = ("Aurora Sol scored 38.3% on the ARC-AGI-3 public set with "
                   "retained reasoning and compaction.")
    names = {"aurora", "sol", "arc", "agi", "3"}
    assert find_passthrough(["It hit 38.3% on the ARC-AGI-3 public set."],
                            bench_notes, proper_nouns=names) == []
    assert find_passthrough([bench_notes], bench_notes, proper_nouns=names) != []
    print("unavoidable identifier passes, notes read aloud still rejected")

    # Rhythm is NOT checked here any more. [6, 13, 4, 10] reads fine and the
    # old mean-based rule rejected it; judging that is checks/style.py's job.
    print("checks.prose OK")
