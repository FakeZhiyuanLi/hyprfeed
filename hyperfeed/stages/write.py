"""The writer: checked facts in, one story variant out.

A variant is a headline, up to three bullets and the spoken sentences. Every
fact sentence cites the fact ids it rests on, through an enum of the ids
actually offered, so a citation cannot name a fact that does not exist.

What the prompt deliberately does NOT contain, each a v1 failure:
- a length or duration target. Word count as a target made the model pad and
  then invent ("without extra fees"). The only bound is the schema ceiling
  min(2 + 2 x facts, config.MAX_STORY_SENTENCES), and there is no minimum.
- worked example sentences. One example closer came back reworded in 24 of
  24 drafts, and a transition example was spoken verbatim naming a company
  absent from the story. Rules only.
- the spoken text as ONE string. Free models capped a one-string span at 256
  characters and closed the JSON cleanly; an ARRAY of sentences is the shape.

- a sentence naming what only an UNCITED fact names. Baseline 3 lost most
  of its true sentences to the name checks that way ("Harvey notes that..."
  citing a fact that never says Harvey): the checks read the cited fact's
  source sentences, so a borrowed name is a name from elsewhere. The rule is
  to cite the fact that gives the name, not to drop the name.

- an attribution the facts do not give. The fact tag reads "credited to X",
  not "says X": a "says" tag came back as "X says" for what the article had
  X believe or hope, and writers added "according to reports" and "Google
  notes" where the article spoke in its own voice.

Bad output (schema violation, invalid JSON, truncation) earns ONE redraft that
names the fault; then the variant is dropped as "undraftable". Transport
faults are not bad writing and propagate to the caller unchanged.
"""

from __future__ import annotations

from typing import Callable, Iterable

from hyperfeed import config
from hyperfeed.providers import gateway
from hyperfeed.records import SENTENCE_TYPES, VARIANT_KINDS, Fact, Sentence, Variant

PURPOSE = "write"
WRITE_ATTEMPTS = 2
HEADLINE_MAX_CHARS = 120
MAX_BULLETS = 3
MAX_RECAP_FACTS = 1

BAD_OUTPUT = (gateway.SchemaViolation, gateway.BadJSON, gateway.Truncated,
              gateway.SchemaNotEnforced)

RULES = """\
Rules for the spoken sentences:
- Plain spoken English for a listener who cannot see the page. One idea per
  sentence.
- Every sentence of type fact cites, in fact_ids, every fact it rests on, and
  says nothing those facts do not say. Take every name and figure from the
  facts exactly as written there: never spell out an acronym, add or change
  a title, or add a place the fact does not give.
- Every name in a fact sentence or bullet appears in a fact it cites. When
  the sentence needs a name that only another fact gives, cite that fact as
  well. When no fact gives it, leave the name out.
- Keep each fact's status: never say something shipped, is out or is
  available when its fact says it was only announced, proposed, reported or
  rumored.
- Sentences of type context or transition carry no figures and no names, and
  assert nothing about what happened. A sentence that says what happened or
  what something is, the opening sentence included, is a fact sentence and
  cites the facts it rests on.
- The opening sentence names its subject, and cites a fact that names it.
- No first person plural. Do not address the listener about the show, and do
  not sign off, thank, or tease what comes next.
- Do not repeat a sentence, and do not open two sentences the same way.

Rules for the telling:
- The facts are listed in order of importance, each with its role. Open
  with what happened and who did it or who it happened to: the event. Never
  open with a date, a definition, a credential, a product description, a
  method, or how to get something.
- When a fact has the role point, say it within the first three sentences.
- Keep the sentences about one thread together, and do not return to a
  thread once you have left it.
- Put a cause, consequence or caveat in the same sentence as the fact it
  explains, or in the next one.
- End on a consequence, a reaction, what happens next, or the point. Never
  end on background or on how to get a product.
- Link two facts with because, so, which means, after, despite or as a
  result only when a fact you cite states that link.
- When a fact is credited to someone, the sentence credits it to them,
  named as the fact names them and with the verb the fact uses. Keep every
  hedge and limit the fact has.
- A fact credited to no one is stated plainly, crediting no one. Never add a
  speaker, a source, a report, a statement or a channel the cited facts do
  not give, and never move a claim from the one it is credited to onto a
  company or person the fact only mentions.
- At first mention give a person's full name and the role the facts give,
  and an organisation's full name; after that a short name is enough.
- For the ear: each sentence short enough to say in one breath, so a fact
  that carries several figures or clauses becomes two sentences citing it;
  no parentheses, slashes or strings that cannot be read aloud; keep both
  numbers of a comparison in one sentence.
- Say each fact and each figure once. Do not restate in a later sentence
  what an earlier one said, however phrased, and do not repeat a long title or
  name in full once it has been given.
- Leave out background and any fact you cannot connect to the event or the
  point. Leaving facts out is always allowed, and there is no required
  number of sentences.

Rules for the page:
- headline: one line, at most 120 characters, stating the main fact with
  the same status as that fact.
- bullets: at most three, each a single checkable statement citing its facts.
"""

UPDATE_RULES = """\
This is an UPDATE: the listener already heard this story in an earlier
edition. Say what is new since then. Facts marked recap are from the earlier
edition; cite at most one of them, only to remind the listener what came
before.
"""

SYSTEM_PROMPT = ("You write one story of a spoken news briefing from a list of "
                 "facts that have been checked against the source article.\n\n" + RULES)


def max_sentences(n_facts: int) -> int:
    return min(2 + 2 * n_facts, config.MAX_STORY_SENTENCES)


def variant_schema(fact_ids: list[str]) -> dict:
    """The reply shape for a writer offered `fact_ids` (enum of real ids)."""
    cite = {"type": "string", "enum": list(fact_ids)}
    return {
        "type": "object",
        "properties": {
            "headline": {"type": "string", "minLength": 1,
                         "maxLength": HEADLINE_MAX_CHARS},
            "bullets": {
                "type": "array", "maxItems": MAX_BULLETS,
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "minLength": 1},
                        "fact_ids": {"type": "array", "minItems": 1, "items": cite},
                    },
                    "required": ["text", "fact_ids"],
                    "additionalProperties": False,
                },
            },
            "sentences": {
                "type": "array", "minItems": 1,
                "maxItems": max_sentences(len(fact_ids)),
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "minLength": 1},
                        "type": {"type": "string", "enum": list(SENTENCE_TYPES)},
                        "fact_ids": {"type": "array", "items": cite},
                    },
                    "required": ["text", "type", "fact_ids"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["headline", "bullets", "sentences"],
        "additionalProperties": False,
    }


def fact_lines(facts: list[Fact], recap: set[str]) -> str:
    lines = []
    for f in facts:
        tags = [f"role {f.role}", f.kind, f"status {f.status}"]
        if f.attribution:
            tags.append(f"credited to {f.attribution}")
        if f.id in recap:
            tags.append("recap")
        if f.quote:
            tags.append(f"speaker {f.speaker or 'unknown'}")
        lines.append(f"{f.id} ({'; '.join(tags)}): {f.text}")
    return "\n".join(lines)


def user_prompt(title: str, kind: str, facts: list[Fact], recap: set[str]) -> str:
    parts = [f"Story: {title}", "", "Facts:", fact_lines(facts, recap)]
    if kind == "update":
        parts += ["", UPDATE_RULES]
    return "\n".join(parts)


def _recap_problem(reply: dict, recap: set[str]) -> str | None:
    cited = {fid for item in reply["sentences"] + reply["bullets"] for fid in item["fact_ids"]}
    used = sorted(cited & recap)
    if len(used) > MAX_RECAP_FACTS:
        return f"cites {len(used)} recap facts ({', '.join(used)}); at most {MAX_RECAP_FACTS} is allowed"
    return None


def to_variant(story_id: str, kind: str, offered: list[str], reply: dict) -> Variant:
    bullets = [Sentence(i, b["text"].strip(), "fact", list(dict.fromkeys(b["fact_ids"])))
               for i, b in enumerate(reply["bullets"])]
    sentences = [Sentence(i, s["text"].strip(), s["type"], list(dict.fromkeys(s["fact_ids"])))
                 for i, s in enumerate(reply["sentences"])]
    return Variant(story_id, kind, list(offered), headline=reply["headline"].strip(),
                   bullets=bullets, sentences=sentences)


def write_variant(story_id: str, kind: str, facts: list[Fact], *, title: str,
                  recap_fact_ids: Iterable[str] = (),
                  call: Callable = gateway.json_call) -> Variant:
    """Draft one variant from the ok facts. Never verified here: see verify.py."""
    if kind not in VARIANT_KINDS:  # a caller bug, not a drop
        raise ValueError(f"unknown variant kind {kind!r}; expected one of {VARIANT_KINDS}")
    offered = [f for f in facts if f.ok]
    ids = [f.id for f in offered]
    if not offered:
        return Variant(story_id, kind, [], dropped="thin", detail="no checked facts to offer")
    recap = set(recap_fact_ids) & set(ids) if kind == "update" else set()
    schema = variant_schema(ids)
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt(title, kind, offered, recap)}]
    faults: list[str] = []
    for attempt in range(1, WRITE_ATTEMPTS + 1):
        try:
            reply = call(PURPOSE, messages, schema, name=f"write_{kind}")
            problem = _recap_problem(reply, recap)
            if problem is None:
                return to_variant(story_id, kind, ids, reply)
            fault = f"recap: {problem}"
        except BAD_OUTPUT as exc:
            fault = f"{exc.kind}: {str(exc)[:300]}"
        faults.append(fault)
        messages = messages + [{"role": "user", "content": (
            "Your previous reply was rejected for this reason, given as data: "
            f"[{fault}]. Reply again with JSON that matches the schema and the rules.")}]
    return Variant(story_id, kind, ids, dropped="undraftable",
                   detail=f"{WRITE_ATTEMPTS} attempts failed: " + " | ".join(faults))


if __name__ == "__main__":
    import sys

    facts = [Fact("f1", "Harbor Robotics will ship the Tern 3 arm in March.", "event", [1],
                  status="announced", names=["Harbor Robotics", "Tern 3"]),
             Fact("f2", "The Tern 3 arm costs $4,200.", "figure", [2], status="n/a"),
             Fact("f3", "bad", "claim", [3], ok=False)]
    if "--live" in sys.argv:
        v = write_variant("s1", "full", facts, title="Harbor ships Tern 3")
        print(v.dropped, v.detail)
        print("H:", v.headline)
        for b in v.bullets:
            print("B:", b.fact_ids, b.text)
        for s in v.sentences:
            print("S:", s.type, s.fact_ids, s.text)
        sys.exit(0)

    seen = []

    def stub(purpose, messages, schema, *, name, **_):
        seen.append(schema)
        if len(seen) == 1:
            raise gateway.Truncated("cut off")
        return {"headline": "Harbor ships Tern 3 in March",
                "bullets": [{"text": "The Tern 3 ships in March.", "fact_ids": ["f1"]}],
                "sentences": [{"text": "Harbor Robotics will ship the Tern 3 arm in March.",
                               "type": "fact", "fact_ids": ["f1"]}]}

    v = write_variant("s1", "full", facts, title="Harbor ships Tern 3", call=stub)
    assert not v.dropped and v.fact_ids == ["f1", "f2"], v
    assert seen[0]["properties"]["sentences"]["maxItems"] == 6
    print("write OK")
