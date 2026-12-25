"""Two small articles and a model that answers about them, for the night's tests."""

from __future__ import annotations

import copy
import json
import re

from hyperfeed import config
from hyperfeed.providers import gateway

SPANS_A = [
    "Harbor Robotics said on Monday it will ship its Tern 3 arm in March.",
    "The arm costs $4,200, the company said.",
    "Rivals sell similar arms for about twice that price.",
    "Chief executive Ada Moss said small workshops had asked for a cheaper arm.",
    "Harbor Robotics employs 140 people in Leeds.",
]
SPANS_B = SPANS_A + ["Harbor Robotics also opened a second factory in Bradford."]

FACTS = {
    "f_ship": {"text": "Harbor Robotics will ship the Tern 3 arm in March.", "kind": "event",
               "span_id": 1, "status": "announced", "names": ["Harbor Robotics"],
               "figures": [], "quote": None, "speaker": None},
    "f_price": {"text": "The Tern 3 arm costs $4,200.", "kind": "figure", "span_id": 2,
                "status": "n/a", "names": [],
                "figures": [{"value": "$4,200", "unit": "USD", "name": "Tern 3"}],
                "quote": None, "speaker": None},
    "f_staff": {"text": "Harbor Robotics employs 140 people in Leeds.", "kind": "figure",
                "span_id": 5, "status": "n/a", "names": ["Harbor Robotics"],
                "figures": [{"value": "140", "unit": "people", "name": "Harbor Robotics"}],
                "quote": None, "speaker": None},
    # Invented figure: fails checks.facts' figure check and is never offered.
    "f_bad": {"text": "The Tern 3 arm costs $9,999.", "kind": "figure", "span_id": 2,
              "status": "n/a", "names": [],
              "figures": [{"value": "$9,999", "unit": "USD", "name": "Tern 3"}],
              "quote": None, "speaker": None},
    "f_factory": {"text": "Harbor Robotics opened a second factory in Bradford.", "kind": "event",
                  "span_id": 6, "status": "n/a", "names": ["Harbor Robotics"],
                  "figures": [], "quote": None, "speaker": None},
}

_WORD = re.compile(r"[a-z0-9$][a-z0-9$,.]*[a-z0-9]|[a-z0-9]")
_SOFT = frozenset("the a an its it is was that this of in on for to and said".split())


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _SOFT}


def supported(premise: str, claim: str) -> bool:
    return _words(claim) <= _words(premise)


class Stubs:
    """The model, the reader included. Every call is recorded through the
    night's recorder, the way the real gateway does. `unreadable`: lines the
    reader's reply is cut off for."""

    def __init__(self, fail_write: Exception | None = None, unreadable=lambda line: False):
        self.unreadable = unreadable
        self.names: list[str] = []
        self.fail_write = fail_write

    def _record(self, recorder, purpose, name, **extra):
        if recorder is not None:
            recorder({"purpose": purpose, "name": name, "status": "ok", "latency_s": 0.01,
                      "prompt_tokens": 100, "completion_tokens": 20, **extra})

    def call(self, purpose, messages, schema, *, name, recorder=None, **_):
        self.names.append(name)
        self._record(recorder, purpose, name)
        user = messages[1]["content"]
        if name == "extract_facts":
            keys = ["f_ship", "f_price", "f_staff", "f_bad"]
            if "Bradford" in user:
                keys.append("f_factory")
            return {"facts": [FACTS[k] for k in keys]}
        if name.startswith("write_"):
            if self.fail_write is not None:
                raise self.fail_write
            enum = schema["properties"]["sentences"]["items"]["properties"]["fact_ids"]["items"]["enum"]
            text = {m.group(1): m.group(2)
                    for m in re.finditer(r"^(f\d+) \(.*?\): (.*)$", user, re.M)}
            ids = [i for i in enum if i in text]
            return {"headline": text[ids[0]].rstrip(".")[:120],
                    "bullets": [{"text": text[ids[0]], "fact_ids": [ids[0]]}],
                    "sentences": [{"text": text[i], "type": "fact", "fact_ids": [i]} for i in ids]}
        if name == "listen":
            return {"references": []}
        if name in ("repair", "extract_redraft"):
            raise gateway.BadJSON("stub repair declines", "")
        if name == "read":
            article, line = user.rsplit("\nLine to check: ", 1)
            line = line.split("\n")[0]
            if self.unreadable(line):
                raise gateway.Truncated("finish_reason length")
            ok = supported(article.split("\n\nLine spoken before: ")[0], line)
            return {"assertions": [{"assertion": line, "evidence": [1] if ok else [],
                                    "verdict": "stated" if ok else "not_stated"}]}
        raise AssertionError(f"unexpected call {name}")
