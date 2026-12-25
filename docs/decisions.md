# Why it works the way it does

Decided and measured in December 2026, on 55 real articles and the first real
nights. The tools that measured it, their results and the full log were removed
on 2026-12-25, when HyperFeed became a project for one person. They are in git
under the tag `before-pruning-20261225` (`docs/eval.md`, `hyperfeed/eval/`).
Without them, the test of a change is to read a night's stories against their
articles.

## One model, on ms1

Qwen4 35B does every step. Two smaller judges that saw only the cited sentences
deleted mostly true lines (43 of 57 in the last run with them), because a short
name had nothing to refer to. The judge now reads the whole article for each
line. The price is independence: a mistake the model makes twice has only the
fixed checks behind it.

Reasoning is on for choosing, writing and judging, and off for extraction. With
it off, the writer made four times the serious errors.

## The writer

A short brief and the whole article. The writer before it saw a list of facts
and some sixty rules, one for each defect ever found, and blind editors ranked
its stories last. It may still state only what a checked fact carries. Before
adding a rule, look for the check that already catches the defect.

## Alarms, not vetoes

Fixed checks on names, figures and speakers were wrong nearly every time they
fired on a real draft, and the judge caught those errors by itself. They ask the
judge to look, and it decides. A few keep their veto, because the judge lets the
error through: a dropped hedge or "allegedly", "announced" told as "launched", a
changed quotation, a narrator who says "I".

## Credit and hedges

- A claim is credited to whoever the article credits: a company's post on
  another site to the company, a column to its author.
- A hedge in the source is part of the claim: "could" told as "will" is an error.
- A company's own account is named as such once, after the first line.
- A story with an accusation also tells the answer, when the article has one.
- Dates, never "tomorrow": a story is read on another day than its article.

## The night

- 39 feeds picked by hand, and no search engine. The model reads the headlines;
  there are no keywords.
- A story told before comes back only when the model finds a development in it,
  not only another report.
- An outage is not a quiet day: the night fails, and starts again at 04:00 and
  05:30 where it stopped.

## The public site

- A story goes out by itself. It needs an interest marked public, and comes down
  with any line of it marked wrong.
- Each day keeps the topics it was made with, in the words of that day.
- Pictures are the articles' own, credited, for 30 days. Charts made from the
  figures were tried and refused.
- `noindex` stays until the stories have been read against their articles for a
  while and hold up: in the last large test about 1 line in 20 had an error.
