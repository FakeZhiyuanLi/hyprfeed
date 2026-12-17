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
# capital letter: a quoted fragment followed by a new sentence
# ('"HAWK is dead" The cost was...'). Except a NICKNAME (_is_nickname).
_QUOTE_BOUNDARY_RE = re.compile(r'(?<=[^\s.!?])["”](?=\s+[A-Z])')
# A capitalised word directly before an opening quote: Sam “Kold” Kolder.
_NAME_BEFORE_RE = re.compile(r"(?:^|\s)[A-Z][\w'’.-]*\s+$")
NICKNAME_MAX_WORDS = 3


def _is_nickname(text: str, close: int) -> bool:
    """Is the quote closing at `close` a nickname inside a name, not the end of
    a sentence? Sam “Kold” Kolder split there put the surname in the next
    span, where no check could find the whole name. A nickname follows a
    capitalised word and is short; "Cook replied “Shipped” The M5..." follows
    a verb and still splits. Linear: one rfind, no regex over the quote."""
    opening = max(text.rfind("“", 0, close), text.rfind('"', 0, close))
    if opening < 0:
        return False
    inner = text[opening + 1:close]
    if not inner.strip() or len(inner.split()) > NICKNAME_MAX_WORDS or any(q in inner for q in '"“”'):
        return False
    return bool(_NAME_BEFORE_RE.search(text[max(0, opening - 60):opening]))


def split(text: str) -> list[str]:
    """Sentences of one paragraph."""
    ends = sorted({m.end() for m in _BOUNDARY_RE.finditer(text)}
                  | {m.end() for m in _QUOTE_BOUNDARY_RE.finditer(text)
                     if not _is_nickname(text, m.start())})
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
        ("Creators Matti Haapoja and Sam “Kold” Kolder posted videos.",
         ["Creators Matti Haapoja and Sam “Kold” Kolder posted videos."]),
        ("It starred Mikyle “N3on” Rafiq and Matt Kiatipis.",
         ["It starred Mikyle “N3on” Rafiq and Matt Kiatipis."]),
        ("He said “not this time” Then he left.", ["He said “not this time”", "Then he left."]),
        ("He called it “fast” and Sam “Kold” Kolder agreed.",
         ["He called it “fast” and Sam “Kold” Kolder agreed."]),
        ("Asked about it, Cook replied “Shipped” The M5 will arrive in 2027.",
         ["Asked about it, Cook replied “Shipped”", "The M5 will arrive in 2027."]),
        ('Nadella said “Copilot is now available” Analysts said “it will slip” Shares fell.',
         ['Nadella said “Copilot is now available”', "Analysts said “it will slip”", "Shares fell."]),
        ("It costs $5.25 per token. npm install works now.", ["It costs $5.25 per token.", "npm install works now."]),
    ]
    for text, expected in cases:
        got = split(text)
        assert got == expected, (text, got)
    got = spans("Science\n\nAI\n\nPolicy\n\nThe chip shipped. It costs $500.\n\nRelated: more")
    assert [s.text for s in got] == ["The chip shipped.", "It costs $500."], got
    assert [s.id for s in got] == [1, 2]
    print("spans OK")
