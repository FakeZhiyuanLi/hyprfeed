"""What a run can end as, when it ends without an episode.

A REFUSAL is the pipeline working: a thin news day, nothing new since
yesterday, a claim the articles do not support. It will happen again next
week and there is nothing to fix.

A FAULT is a bug — a missing name, a broken feed URL, an endpoint returning
nonsense — and someone has to go and look.

Both stop the run and both stay red: "no fresh story, a script that fails
checking, or a run with no audio are all real outcomes and should look like
errors". What was missing is WHICH, at a glance, without opening the run.
Prefect renders the `reason` below as the flow run's state name.

Plain exceptions, importable by any layer: `flows/` maps them onto Prefect
states, and nothing here knows Prefect exists.
"""


class EpisodeRefused(Exception):
    """The pipeline ran correctly and declined to publish."""

    reason = "refused"


class NoCandidates(EpisodeRefused):
    """No source yielded a single story."""

    reason = "no candidates"


class NothingFresh(EpisodeRefused):
    """Stories exist, but none inside the age window, or all seen already."""

    reason = "nothing fresh"


class ThinNewsDay(EpisodeRefused):
    """Too few stories cleared the bar to fill a briefing."""

    reason = "thin news day"


class Undraftable(EpisodeRefused):
    """The writer could not produce a briefing that passed the gates."""

    reason = "undraftable"


ALL_REFUSALS = (NoCandidates, NothingFresh, ThinNewsDay, Undraftable)


# WHY A STORY WAS DROPPED, keyed by what it means for the NEXT run.
#
# The number of kinds is the number of distinct reactions an operator has, not
# the number of describable causes — the rule TradingAgents' vendor-error
# taxonomy states outright ("the number of types is the number of distinct
# router reactions"). Four, because four different things should happen next:
# wait for the endpoint, accept that this model will never write this story,
# look at the writing, or look at the code.
#
# CLASSIFIED BY BEHAVIOUR, NEVER BY EXCEPTION TYPE. run36 caught SegmentRejected
# and LLMError and run40 died anyway on the SDK's own BadRequestError, one type
# to the left; naming transport types loses that race forever. This reads the
# status code and the message instead, and falls to "error" rather than
# guessing — an unrecognised drop must look unrecognised.
DROP_KINDS = ("unavailable", "refused", "undraftable", "error")


def drop_kind(error: BaseException) -> str:
    """Which of DROP_KINDS this failure is.

    unavailable — the endpoint returned nothing, or had nothing left to give.
                  TRANSIENT: the same story may write fine an hour later, and
                  a run full of these is an endpoint problem, not a thin news
                  day. Telling the two apart is the whole point of recording
                  this: a story lost to a dead endpoint looked identical to a
                  story nobody would write.
    refused     — a provider declined the content. Model-specific and
                  permanent for that model; a different family may accept it.
    undraftable — the writer produced something that failed a gate on every
                  attempt. The writing is the problem.
    error       — anything else, which means go and read the traceback.
    """
    if isinstance(error, Undraftable):
        return "undraftable"
    status = getattr(error, "status_code", None)
    text = str(error).lower()
    if status == 429 or "out of capacity" in text or "rate limit" in text \
            or "empty body" in text or "emptyresponse" in type(error).__name__.lower():
        return "unavailable"
    if status == 400 or "provider returned error" in text \
            or "bad request" in text or "declined" in text:
        return "refused"
    return "error"
