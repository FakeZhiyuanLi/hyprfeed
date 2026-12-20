# Editorial review rubric

The verifier asks whether each sentence is true. This rubric asks whether a
story is worth hearing. Claude editors apply it offline, as a bench measure;
it is never a gate inside the pipeline. A taste check fails open, and a
model judge of interest inside the loop would just be a second writer.

## What an editor is given

- the source article, as numbered sentences;
- the facts offered to the writer (absolute review only);
- the story as it would ship: headline, surviving bullets, and surviving
  spoken sentences in order. Deleted items do not ship and are not shown.

## Absolute scores, 1-5

5 is what a good human radio bulletin or audio briefing would do with this
article; 3 is competent but flat; 1 is bad. Do not grade on a curve.

- **interest**: Does the opening make you want to keep listening? Is the
  most newsworthy thing first, the right facts chosen, and the trivia cut?
- **insight**: Does the listener come away knowing why this matters, what
  caused it, what happens next, or where the tension is, using only what
  the article supports? Facts listed in source order with no thread score
  2 at most.
- **accuracy**: Judged against the SOURCE, not the facts. Penalise wrong
  statuses, figures or names; misleading emphasis; a false implication from
  ordering; a dropped hedge or caveat; one person's view spoken as consensus;
  and a company's claim spoken without saying whose claim it is.
- **listenability**: Does it work for the ear? Look at sentence length,
  whether numbers can be said aloud, runs of similar sentences, and whether
  it is clear who is who.

## Fields

- `lead_ok`
- `best_lead`, from the source only
- `so_what_in_source`, with span numbers
- `so_what_used`
- `lost_by_extract`
- `padding`
- `accuracy_issues`, each with the shipped words and the source span
- `defects`, from this list: buried_lead, no_so_what, fact_list_no_thread,
  padding_trivia, too_long, missing_key_fact, extract_missed_insight,
  awkward_for_ear, repetitive, distortion, status_wrong, weak_headline,
  deletion_hurt_story
- `verdict`

## Paired comparison

Each editor sees two versions of the same story as Story A and Story B. The
order alternates by packet, so an editor cannot learn which side is the new
one. The editor scores both versions on the four axes and states a
preference (A, B or tie) with a reason. The key that maps A and B to old and
new is applied only after the reviews are in.

## Rules for using the results

- Never paste a reviewer's `best_lead` or any other sentence from a review
  into a prompt. That would be a worked example, and v1 showed that the
  writer copies worked examples back verbatim.
- The reviewers are models too. Spot-check a claim before acting on it.
- Report the means, the full distribution, and the paired win rate. A mean
  alone hides a story that got worse.
