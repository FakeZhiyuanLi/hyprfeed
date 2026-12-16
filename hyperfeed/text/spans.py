"""Split article text into numbered sentence spans. Pure.

WHITESPACE, NEVER CAPITALISATION (v1 pitfall): a period followed by whitespace
is a boundary; a period with none after it is inside an identifier or number,
so "B200. torch.compile lifts speed" is two sentences. A short list of genuine
abbreviations is the only exception. "No." is an abbreviation only before a
digit ("No. 5"), because v1 merged "the answer is no. Then..." into one.

Site chrome (navigation labels like "Science", "AI", "Policy" on their own
lines) is dropped: a line of fewer than CHROME_MAX_WORDS words with no
terminal punctuation is not a sentence of the article.
"""

from __future__ import annotations

import re

from hyperfeed.records import Span

ABBREVIATIONS = ("u.s.", "u.k.", "e.g.", "i.e.", "inc.", "ltd.", "corp.", "co.",
                 "vs.", "dr.", "mr.", "mrs.", "ms.", "prof.", "st.", "jr.", "sr.",
                 "etc.", "fig.", "approx.", "est.", "jan.", "feb.", "aug.", "sept.",
                 "oct.", "nov.", "dec.", "gov.", "sen.", "rep.", "gen.")
DIGIT_ABBREVIATIONS = ("no.", "nos.", "vol.", "p.", "pp.")
CHROME_MAX_WORDS = 5

# A terminator, any closing quote/bracket after it, then whitespace.
_BOUNDARY_RE = re.compile(r'[.!?]["\'”’)\]]*(?=\s)')
# A closing quotation mark with no terminator inside it, then whitespace and a
# capital letter: a quoted fragment followed by a new sentence.
_QUOTE_BOUNDARY_RE = re.compile(r'(?<=[^\s.!?])["”](?=\s+[A-Z])')


def split(text: str) -> list[str]:
    """Sentences of one paragraph."""
    ends = sorted({m.end() for m in _BOUNDARY_RE.finditer(text)}
                  | {m.end() for m in _QUOTE_BOUNDARY_RE.finditer(text)})
    out: list[str] = []
    start = 0
    for end in ends:
        candidate = text[start:end]
        words = candidate.split()
        last = words[-1].lower() if words else ""
        if last in ABBREVIATIONS:
            continue
        if last in DIGIT_ABBREVIATIONS:
            rest = text[end:].lstrip()
            if rest[:1].isdigit():
                continue
        out.append(candidate)
        start = end
    if text[start:].strip():
        out.append(text[start:])
    return [" ".join(s.split()) for s in out if s.strip()]


def _is_chrome(line: str) -> bool:
    words = line.split()
    return len(words) < CHROME_MAX_WORDS and not re.search(r'[.!?]["\'”’)\]]*$', line.strip())


def spans(text: str) -> list[Span]:
    """Numbered sentence spans for a whole article, 1-based."""
    text = text.replace("﻿", "")
    result: list[Span] = []
    for para in re.split(r"\n\s*\n|\n", text):
        para = para.strip()
        if not para or _is_chrome(para):
            continue
        for sentence in split(para):
            result.append(Span(len(result) + 1, sentence))
    return result


if __name__ == "__main__":
    cases = [
        ("B200. torch.compile lifts speed by 30%.", ["B200.", "torch.compile lifts speed by 30%."]),
        ("It ran in 1.68 seconds. Then it crashed.", ["It ran in 1.68 seconds.", "Then it crashed."]),
        ("Only logged-in U.S. residents qualify.", ["Only logged-in U.S. residents qualify."]),
        ("Acme Inc. announced a merger.", ["Acme Inc. announced a merger."]),
        ('She said "no." Then she left.', ['She said "no."', "Then she left."]),
        ("The answer is no. Then they left.", ["The answer is no.", "Then they left."]),
        ("He wore No. 5 for years.", ["He wore No. 5 for years."]),
        ('Sophie Schmieg: "HAWK is dead" The cost was $100,000.', ['Sophie Schmieg: "HAWK is dead"', "The cost was $100,000."]),
        ('She called it "dead" and moved on.', ['She called it "dead" and moved on.']),
        ("It costs $5.25 per token. npm install works now.", ["It costs $5.25 per token.", "npm install works now."]),
    ]
    for text, expected in cases:
        got = split(text)
        assert got == expected, (text, got)
    got = spans("Science\n\nAI\n\nPolicy\n\nThe chip shipped. It costs $500.\n\nRelated: more")
    assert [s.text for s in got] == ["The chip shipped.", "It costs $500."], got
    assert [s.id for s in got] == [1, 2]
    print("spans OK")
