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
the author.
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


# Third-person speech. "called" and "told" also name a work ("a podcast called
# The Ward", "told the story of ..."): neither is speech there. "argues" is
# left out: it is how a standfirst credits the writer.
_SAID = (r"(?:said|says|added|adds|warned|warns|noted|notes|explained|explains"
         r"|told(?!\s+(?:the|a|her|his)\s+(?:story|tale)\b)|tells(?!\s+(?:the|a|her|his)\s+(?:story|tale)\b)"
         r"|called(?!\s+(?:[A-Z\"\u201c\u2018']|for\b)))")
_ADVERB = r"(?:(?:also|later|then|previously|once|recently)\s+)?"
_ENDS_RE = re.compile(r"[.!?][\"\u201d\u2019)]*$")
# A bio's own business, where "she argued" is about a book and not a quotation.
_WORK_RE = re.compile(r"\b(?:books?|novels?|memoir|author|podcast|newsletter|columns?|columnist"
                      r"|essays?|film|documentary)\b", re.I)


def _quoted_expert(name: str, bio: Span, spans: list[Span]) -> bool:
    """Is the person in this closing line one the article QUOTES, not its
    author ("Jane Doe is a professor of law at UCLA who has followed the
    case." then "She called the ruling unusual")? Only on clear proof: in a
    whole sentence of the body, a third-person speech verb next to its
    subject, which is the full name, the surname, or, in the sentence right
    after the bio, he or she. Taking an author away puts a column's argument
    out as news reporting, so everything else leaves the bio as it reads:
    a "podcast called ..." in it, a related headline after it ("Mayor says
    ..."), someone else speaking, and a standfirst that credits the writer
    ("..., argues Jane Smith")."""
    first, surname = name.split()[0], name.split()[-1]
    who = rf"(?:{re.escape(name)}|{re.escape(surname)})"
    subject = re.compile(rf"(?P<lead>[\w.'\u2019-]+\s+)?(?<![\w-]){who}\s+{_ADVERB}{_SAID}\b")
    after_quote = re.compile(rf"[,.?!][\"\u201d\u2019]\s+(?:said|says|added|adds|warned)"
                             rf"\s+{who}\b")
    pronoun = re.compile(rf"(?:^|[\"\u201d]\s+|,\s+)(?:He|She|he|she)\s+{_ADVERB}{_SAID}\b")
    body = _body(spans)
    for i, s in enumerate(body):
        t = s.text.strip()
        if s.id == bio.id or not _ENDS_RE.search(t):
            continue        # the bio, or a headline: a link to another story
        # The first lines may be a standfirst, which names the writer.
        if i == 0 or (i == 1 and not re.search(r"[\"\u201c\u201d]", t)):
            continue
        for m in subject.finditer(t):
            lead = (m.group("lead") or "").strip()
            if name in m.group(0) or not lead[:1].isupper() or lead == first or lead.rstrip(".") in _TITLES \
                    or lead.lower() in ("but", "and", "as", "on", "in", "yet", "still"):
                return True         # not "Bob Smith said", another Smith
        if after_quote.search(t):
            return True
        if i and body[i - 1].id == bio.id and pronoun.search(t) and not _WORK_RE.search(t):
            return True
    return False


_TITLES = frozenset({"Mr", "Mrs", "Ms", "Dr", "Prof", "Professor", "Sir", "Dame", "Judge", "Justice"})


def describe(source: Source, *, news_outlet: bool = True) -> SourceMeta:
    """The source's genre and author. `news_outlet`: the publisher is a news
    organisation (else an organisation writing about itself)."""
    spans = list(source.spans)
    segs = _segments(source.url)
    meta = SourceMeta("news" if news_outlet else "vendor_post")

    for s in reversed(spans):
        m = _BIO_RE.match(s.text.strip()) if s.id > len(spans) - 6 else None
        if m and not _quoted_expert(m.group("name"), s, spans):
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
    assert (m.genre, m.author) == ("opinion", "Leander Schaerlaeckens"), m
    m = describe(src("https://www.sciencedaily.com/releases/2026/12/x.htm", "T",
                     ["Scientists found old tools in a cave.", "Materials provided by Field Museum."]))
    assert (m.genre, m.origin) == ("press_release", "Field Museum"), m
    column = ["The county should not sell the hospital.", "It would leave 40,000 people without care.",
              "Jane Smith is a writer and the host of a podcast called The Ward.",
              "Mayor says the sale will go ahead"]
    assert describe(src("https://x.org/a/b", "T", column)).author == "Jane Smith"
    column[2:] = ["Jane Smith is a professor of law who has followed the case.",
                  "She called the ruling unusual."]
    assert describe(src("https://x.org/a/b", "T", column)).author == ""
    assert describe(src("https://www.theverge.com/podcast/1/x", "T", ["Hi."])).genre == "interview"
    assert describe(src("https://openai.com/index/asana", "Asana cleared 5 years of work with Codex",
                        ["Asana used Codex.", "Asana saved time.", "Asana is happy."]),
                    news_outlet=False).genre == "customer_story"
    assert describe(src("https://openai.com/index/teens", "Introducing ChatGPT for Teens",
                        ["We are introducing it."]), news_outlet=False).genre == "vendor_post"
    print("genre OK")
