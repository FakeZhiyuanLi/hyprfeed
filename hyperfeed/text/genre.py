"""What kind of article a source is, and who wrote it, read from the source
itself. Pure and deterministic: no model is asked.

Baseline 7's attribution audit found 26 wrong credits in four opinion pieces
("The Guardian says" for a signed column's argument, "The Verge reports" for
a first-person analysis) because the packet carried no byline and no genre,
and the extractor guessed. The genre is evidence the article carries in its
URL, its closing lines and its narration, so it is read here, once, and handed
to the extractor and the checks as metadata.

GENRES:
  news            a news outlet reporting on others (the default for a news outlet)
  opinion         a column, commentary or first-person analysis: its argument is
                  its author's, never the outlet's reporting
  interview       a conversation (a podcast transcript, a Q&A): its claims are its
                  speakers'
  press_release   an organisation's release, republished ("Materials provided by")
  vendor_post     an organisation writing about its own products or research
  customer_story  an organisation writing about a customer's use of its product

Each rule is narrow and says which line of the article it read (evidence):
- press_release: a line "Materials provided by X" (X is the origin), or a
  URL path segment naming a press release section.
- interview: a URL path segment podcast/interview, or an opening line in
  which the narrator says who they are talking with.
- opinion: a URL path segment naming commentary, opinion or a column; a
  closing author bio ("X is the author of ...", "X is a columnist ...");
  or first-person singular narration, outside quotation marks, in the
  article's opening lines and again later.
- vendor_post / customer_story: only for a publisher that is not a news
  outlet (the caller says which). A customer story's title makes another
  organisation its subject and has it use something ("Asana cleared ...
  with Codex", "How NVIDIA scales expertise with ChatGPT Work"), and the
  article names that organisation repeatedly.

The author is taken only from a line that gives it: a closing bio, a "By X"
or "Written by X" line. "Additional reporting by X" names a contributor, not
the author. A bio can still be a quoted expert's, so `column` says apart what
may be ANNOUNCED about an opinion piece (_author_proven): "signed" when its
URL labels it opinion and the author is proven, "labelled" when only the URL
is sure, "" when the genre itself is inferred from a bio or from first-person
prose. Three reviews broke rules that read speech verbs to tell the two
apart; this asks for proof instead, and says less without it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from hyperfeed.records import Source, Span

OPINION_SEGMENTS = frozenset({"commentary", "opinion", "opinions", "column", "columns",
                              "columnists", "commentisfree", "op-ed", "oped", "op-eds",
                              "editorial", "editorials", "perspective", "perspectives",
                              "viewpoint", "viewpoints", "voices", "letters"})
INTERVIEW_SEGMENTS = frozenset({"podcast", "podcasts", "interview", "interviews"})
RELEASE_SEGMENTS = frozenset({"press-release", "press-releases", "pressroom",
                              "news-release", "news-releases", "press"})

_NAME = r"[A-Z][\w’'.-]+(?:\s+(?:[A-Z][\w’'.-]+|de|van|von|der|da|del|la|le)){1,3}"
_MATERIALS_RE = re.compile(r"\bMaterials\s+(?:provided|supplied)\s+by\s+(?:the\s+)?"
                           r"(?P<org>[^.]{2,80}?)\s*\.?\s*$", re.I)
# "Leander Schaerlaeckens is the author of ...", "Jane Doe is a columnist for ...".
_BIO_RE = re.compile(rf"^(?P<name>{_NAME})\s+(?:is|was)\s+(?:the|a|an)\s+(?:[\w’'-]+\s+){{0,4}}?"
                     r"(?:author|columnist|writer|contributor|contributing\s+writer"
                     r"|correspondent|critic|essayist|commentator|professor|lecturer"
                     r"|fellow|editor)\b")
# A line that is only a byline: "By Jane Doe", "Written by Jane Doe and John Roe".
_BYLINE_RE = re.compile(rf"^\W*(?:By|Written\s+by|Words\s+by|Posted\s+by)\s+(?P<name>{_NAME})"
                        r"(?:\s*(?:,|and|&)\s*[A-Z][^.]{0,60})?\.?\s*$")
# The narrator says who they are talking with: an interview.
_TALKING_RE = re.compile(r"\b(?:I['’]m|I\s+am|we['’]re|we\s+are)\s+(?:talking|speaking|chatting)"
                         r"\s+(?:with|to)\b|\bmy\s+guest\b|\bjoins\s+me\b|\bjoined\s+by\b"
                         r"(?=.*\bI\b)", re.I)
_FIRST_SINGULAR_RE = re.compile(r"(?<![\w’'-])(?:I|I['’]m|I['’]ve|I['’]d|I['’]ll|me|my|mine)"
                                r"(?![\w’'-])")
# A capitalised word directly before "I" makes it a numeral or an initial
# ("World War I", "Phase I"), not a narrator.
_NOT_PRONOUN_I_RE = re.compile(r"\b(?:War|Phase|Type|Class|Part|Chapter|Title|Article|Level"
                               r"|Stage|Tier|Section|Volume|Season|Series|Act|Book|Gen|Mark"
                               r"|Henry|George|Charles|Elizabeth|Edward|James|William|Louis)\s+$")
# How many opening lines may carry the narrator's first person, and how many
# first-person narration lines the whole article needs, for a column.
OPENING_LINES = 6
NARRATION_LINES = 3
# "Asana cleared ... with Codex", "How NVIDIA scales expertise with ChatGPT Work",
# "Stampli cuts launch hours by 68% using ChatGPT Work".
_CUSTOMER_TITLE_RE = re.compile(r"^(?:How\s+)?(?P<org>[A-Z][\w.&’'-]*(?:\s+[A-Z][\w.&’'-]*){0,2})"
                                r"\s+[a-z][\w’'-]*\b.*\b(?:with|using)\s+[A-Z]")
CUSTOMER_MIN_LINES = 3


@dataclass
class SourceMeta:
    genre: str
    author: str = ""
    origin: str = ""             # the issuing organisation of a republished release
    column: str = ""             # "signed" / "labelled": see Source.column
    evidence: list[str] = field(default_factory=list)


def _segments(url: str) -> list[str]:
    return [p.lower() for p in urlsplit(url or "").path.split("/") if p]


def _narration(spans: list[Span]) -> list[str]:
    """Each span's text with quoted words blanked, following quotations that
    open in one span and close in a later one."""
    out, inside = [], False
    for s in spans:
        buf, single = [], False
        text = s.text
        for k, ch in enumerate(text):
            nxt = text[k + 1:k + 2]
            if ch == "“" or (ch == '"' and not inside):
                inside = True
                buf.append(" ")
            elif ch == "”" or (ch == '"' and inside):
                inside = False
                buf.append(" ")
            elif ch == "‘" and not inside:
                # British style quotes in single marks ("‘I thought I was
                # going to die,’ said ..."); a closing ’ is one not followed by
                # a letter, which tells it from an apostrophe.
                single = True
                buf.append(" ")
            elif ch == "’" and single and not nxt.isalpha():
                single = False
                buf.append(" ")
            else:
                buf.append(" " if inside or single else ch)
        out.append("".join(buf))
        # A quotation left open at a span's end runs on only into a span
        # that does not open one of its own: reporters close it there.
        if inside and len(re.findall(r"[“\"]", s.text)) > 1:
            inside = False
    return out


# The reporter's own acts of reporting, in a news dispatch: "told me", "I
# asked the company", "I arrived at the factory gates". A column argues in
# the first person; a dispatch only reports in it.
_REPORTING_ACT_RE = re.compile(r"\b(?:told|tells|showed|shows|gave|give|sent|emailed|wrote\s+to)\s+me\b"
                               r"|\bI\s+(?:asked|spoke|interviewed|visited|arrived|reached|contacted"
                               r"|met|watched|saw|counted|called|emailed|reported|walked|drove"
                               r"|travelled|traveled)\b|\b(?:said|says)\s+to\s+me\b"
                               r"|\bwho\s+I\s+(?:spoke|talked)\b")


def _first_singular(text: str) -> bool:
    if _REPORTING_ACT_RE.search(text):
        return False
    for m in _FIRST_SINGULAR_RE.finditer(text):
        if m.group(0) == "I" and _NOT_PRONOUN_I_RE.search(text[:m.start()]):
            continue
        if m.group(0) == "I" and not re.match(r"\s+[a-z’']", text[m.end():]):
            continue
        return True
    return False


def _body(spans: list[Span]) -> list[Span]:
    """The article's own lines: no headline fragments repeated at the top."""
    return [s for s in spans if len(s.text.split()) >= 4]


# What may follow the author's own bio line: more of the bio.
_BIO_MORE_RE = re.compile(r"^(?:He|She|They)\s+(?:lives|teaches|works|writes)\s+(?:in|at|for|about)\b")


def _author_proven(name: str, spans: list[Span]) -> bool:
    """May a labelled column be announced as `name`'s? On a byline of theirs
    alone in the opening lines; or on their bio when it closes the article
    and nothing suggests a person the article quotes or is about: no other
    bio or byline, their surname nowhere else, no quotation right before it.
    In doubt no: the frame then names the outlet and no author."""
    if not name:
        return False
    bylines = [m for s in spans[:4] if (m := _BYLINE_RE.match(s.text.strip()))]
    if any(m.group("name") != name or not m.group(0).rstrip(" .").endswith(name) for m in bylines):
        return False
    bios = [k for k, s in enumerate(spans) if k >= len(spans) - 6 and _BIO_RE.match(s.text.strip())]
    if not bios:
        return bool(bylines)
    k = bios[-1]
    if len(bios) > 1 or _BIO_RE.match(spans[k].text.strip()).group("name") != name:
        return False
    if bylines:
        return True
    surname = re.compile(rf"(?<!\w){re.escape(name.split()[-1])}(?!\w)", re.I)
    return (re.match(r"\s+is\b", spans[k].text.strip()[len(name):]) is not None
            and all(_BIO_MORE_RE.match(s.text.strip()) for s in spans[k + 1:])
            and not any(surname.search(s.text) for i, s in enumerate(spans) if i != k)
            and not (k and re.search(r"[\"\u201c\u201d]", spans[k - 1].text)))


def describe(source: Source, *, news_outlet: bool = True) -> SourceMeta:
    """The source's genre and author. `news_outlet`: the publisher is a news
    organisation (else an organisation writing about itself)."""
    spans = list(source.spans)
    segs = _segments(source.url)
    meta = SourceMeta("news" if news_outlet else "vendor_post")

    for s in reversed(spans):
        m = _BIO_RE.match(s.text.strip()) if s.id > len(spans) - 6 else None
        if m:
            meta.author = m.group("name").strip()
            meta.evidence.append(f"author bio [{s.id}]")
            break
    if not meta.author:
        for s in spans[:4] + spans[-4:]:
            m = _BYLINE_RE.match(s.text.strip())
            if m:
                meta.author = m.group("name").strip()
                meta.evidence.append(f"byline [{s.id}]")
                break

    for s in spans:
        m = _MATERIALS_RE.search(s.text)
        if m:
            meta.genre, meta.origin = "press_release", m.group("org").strip()
            meta.evidence.append(f"materials provided by [{s.id}]")
            return meta
    if RELEASE_SEGMENTS & set(segs[:-1]):
        meta.genre = "press_release"
        # On an organisation's own site the release is its own. On a wire or
        # an aggregator the site is not the issuer, and nothing read here
        # says who is: the origin stays empty.
        if not news_outlet:
            meta.origin = (source.outlet or "").strip()
        meta.evidence.append("url section")
        return meta

    if not news_outlet:
        m = _CUSTOMER_TITLE_RE.match(source.title or "")
        org = m.group("org") if m else ""
        if org and org.lower() not in (source.outlet or "").lower() \
                and sum(1 for s in spans if re.search(rf"\b{re.escape(org)}\b", s.text)) \
                >= CUSTOMER_MIN_LINES:
            meta.genre = "customer_story"
            meta.evidence.append(f"title subject {org!r} uses the publisher's product")
        else:
            meta.evidence.append("publisher writes about itself")
        return meta

    if INTERVIEW_SEGMENTS & set(segs[:-1]):
        meta.genre = "interview"
        meta.evidence.append("url section")
        return meta
    body = _body(spans)
    if any(_TALKING_RE.search(s.text) for s in body[:3]):
        meta.genre = "interview"
        meta.evidence.append("narrator introduces a guest")
        return meta
    if OPINION_SEGMENTS & set(segs[:-1]):
        meta.genre = "opinion"
        if "letters" not in segs[:-1]:     # a reader's letter is no column
            meta.column = "signed" if _author_proven(meta.author, spans) else "labelled"
        meta.evidence.append("url section")
        return meta
    if meta.author and "author bio" in meta.evidence[0]:
        meta.genre = "opinion"
        meta.evidence.append("signed with an author bio")
        return meta
    narration = _narration(body)
    opening = [i for i, t in enumerate(narration[:OPENING_LINES]) if _first_singular(t)]
    total = sum(1 for t in narration if _first_singular(t))
    if opening and total >= NARRATION_LINES:
        meta.genre = "opinion"
        meta.evidence.append(f"first-person narration ({total} lines, from line "
                             f"[{body[opening[0]].id}])")
    return meta




if __name__ == "__main__":
    def src(url, title, lines):
        return Source(url, title, "X", "", " ".join(lines),
                      [Span(i, t) for i, t in enumerate(lines, 1)])
    assert describe(src("https://calmatters.org/commentary/2026/12/x/", "T",
                        ["Newsom suffered a setback this week."])).genre == "opinion"
    m = describe(src("https://www.theguardian.com/football/2026/dec/16/x", "T",
                     ["The club folded last week, and nobody noticed.", "It mattered.",
                      "Leander Schaerlaeckens is the author of The Long Game, out now.",
                      "He teaches at Marist University."]))
    assert (m.genre, m.author, m.column) == ("opinion", "Leander Schaerlaeckens", ""), m
    m = describe(src("https://www.sciencedaily.com/releases/2026/12/x.htm", "T",
                     ["Scientists found old tools in a cave.", "Materials provided by Field Museum."]))
    assert (m.genre, m.origin) == ("press_release", "Field Museum"), m
    column = ["The county should not sell the hospital.", "It would leave 40,000 people without care.",
              "Jane Smith is a professor of law who has followed the case."]
    for more, proof in (([], "signed"), (["She teaches at Yale."], "signed"),
                        (["She argues the sale will not last."], "labelled"),
                        (["Mayor says the sale will go ahead"], "labelled")):
        m = describe(src("https://x.org/opinion/b", "T", column + more))
        assert (m.genre, m.author, m.column) == ("opinion", "Jane Smith", proof), m
        assert describe(src("https://x.org/a/b", "T", column + more)).column == ""
    assert describe(src("https://www.theverge.com/podcast/1/x", "T", ["Hi."])).genre == "interview"
    assert describe(src("https://openai.com/index/asana", "Asana cleared 5 years of work with Codex",
                        ["Asana used Codex.", "Asana saved time.", "Asana is happy."]),
                    news_outlet=False).genre == "customer_story"
    assert describe(src("https://openai.com/index/teens", "Introducing ChatGPT for Teens",
                        ["We are introducing it."]), news_outlet=False).genre == "vendor_post"
    print("genre OK")
