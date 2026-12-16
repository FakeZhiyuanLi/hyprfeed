"""Does this script sound like a person wrote it?

This replaces the rhythm gates, which were statistics standing in for a
judgment. A sentence-length stdev threshold does not measure whether a script
reads well — it measures a correlate — and the writer satisfied it by adding
"The public set only." to a script that did not need it. The gate commissioned
the bad sentence it existed to prevent. Every threshold in that family needed
retuning against the next counterexample, because that is what proxies do.

So: read it aloud and say what sounds wrong. That is the actual question, and
it is asked of a model from a DIFFERENT FAMILY than the writer — the same
reason `check` does not share priors with `draft`. A writer is the worst judge
of whether its own padding reads as padding.

FAIL-OPEN, AND THIS IS DELIBERATE. Style judgment is subjective and
non-deterministic: the same script can be flagged on one call and pass on the
next, so a hard gate here could loop where a threshold would merely be wrong.
Style gets ONE retry. A second failure records a warning in script.json and
THE RUN PROCEEDS.

That is the opposite of the policy for claims, and the asymmetry is the point:

    a factually wrong script must never ship
    a slightly clunky script that ships beats a clean one that does not exist

Do not "fix" this by making style blocking. A correctness check earns its veto
by being right every time; a taste check does not have that standing.
"""

import logging

from providers import llm

log = logging.getLogger(__name__)

_SCHEMA = {
    "type": "object",
    "properties": {
        "passed": {"type": "boolean"},
        "ends_on_a_landing": {"type": "boolean"},
        "problems": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "span": {"type": "string",
                             "description": "the exact text, quoted from the script"},
                    "issue": {"type": "string",
                              "description": "what is wrong with it, at most 15 words"},
                },
                "required": ["span", "issue"],
            },
        },
    },
    "required": ["passed", "ends_on_a_landing", "problems"],
}

_PROMPT = """\
Read this script as if you were hearing it read aloud, and judge how it
SOUNDS. You are not checking whether it is true — that is already verified.

Flag any sentence that reads as machine-generated:
  - padded to length, or restating something already said
  - contorted into the passive voice to avoid naming who did something
  - a fragment that exists to vary the rhythm rather than to say something.
    "The public set only." is the example: it carries no fact the previous
    sentence lacked, and it is there to break up the pacing.
  - a phrase no person would say out loud

Also judge the ENDING. Does the last line land, or does the script stop
mid-thought?

Quote the exact span you object to, copied from the script. DO NOT rewrite it
and do not suggest a replacement — naming the problem is the whole job.

A script with nothing wrong is the normal case: return passed=true and an
empty list. Do not manufacture a complaint to look thorough. Flag a span only
if you would notice it as a listener.

SCRIPT
{script}
"""


def review(script_text: str, run, *, label: str | None = None) -> dict:
    """One "check" call. Returns {passed, ends_on_a_landing, problems}.

    Never raises: a style opinion is not worth failing a run over, and a
    transport error here must not lose a script that already passed every
    correctness check.
    """
    if not script_text.strip():
        return {"passed": True, "ends_on_a_landing": True, "problems": []}
    try:
        result = llm.json_call("check", _PROMPT.format(script=script_text),
                               _SCHEMA, run=run, temperature=0.0,
                               label=label or "style")
    except (TypeError, AttributeError, KeyError, NameError):
        # Fail open on TRANSPORT, not on bugs. These four mean the call was
        # built wrong — and swallowing them cost real debugging time: passing
        # run=None raised AttributeError inside the transcript writer, the
        # handler reported "passed", and three tests asserted against a
        # verdict no model ever produced.
        raise
    except Exception as e:  # noqa: BLE001 — see the fail-open note above
        log.warning("style review failed (%s); treating as passed", e)
        return {"passed": True, "ends_on_a_landing": True, "problems": [],
                "error": str(e)}

    problems = [p for p in result.get("problems") or []
                if p.get("span") and p.get("issue")]
    if not result.get("ends_on_a_landing", True):
        problems = problems + [{"span": _last_sentence(script_text),
                                "issue": "the script stops mid-thought "
                                         "rather than landing"}]
    # THE QUOTED SPANS ARE THE VERDICT, not the model's own `passed` field.
    # A verdict of passed=false with nothing quoted is not actionable — the
    # redraft would get no constraint — so it is treated as a pass; and
    # passed=true alongside quoted problems cannot be honoured either, since
    # the problems are what the retry is given. The flag was read and then
    # ANDed away: `(model_said or not problems) and not problems` is just
    # `not problems`, which is what this now says outright.
    return {"passed": not problems,
            "ends_on_a_landing": bool(result.get("ends_on_a_landing", True)),
            "problems": problems}


def _last_sentence(script_text: str) -> str:
    from checks import sentences
    parts = sentences.split(script_text)
    return parts[-1] if parts else script_text


def as_constraints(problems: list[dict]) -> list[str]:
    """The quoted spans, phrased for the redraft prompt. Same shape as the
    forbidden-claims list, so both feed one retry loop."""
    return [f'"{p["span"]}" — {p["issue"]}' for p in problems]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    # No model call: the pure parts only.
    assert review("", None) == {"passed": True, "ends_on_a_landing": True,
                                "problems": []}
    print("empty script passes without a call")

    problems = [{"span": "The public set only.", "issue": "fragment, adds no fact"}]
    assert as_constraints(problems) == \
        ['"The public set only." — fragment, adds no fact']
    print("constraints render for the redraft prompt")
    print("checks.style OK (judgment needs a model)")
