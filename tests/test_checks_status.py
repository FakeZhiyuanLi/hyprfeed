"""hyperfeed.checks.status: status cues, tense, and contradictions."""

from __future__ import annotations

import pytest

from hyperfeed.checks import status

from hyperfeed.checks.status import STATUS_LEXICON, is_future, status_conflict, status_of
from hyperfeed.records import STATUS_WORDS


def test_lexicon_covers_every_status_word():
    assert set(STATUS_LEXICON) == set(STATUS_WORDS)
    for word in STATUS_WORDS:
        if word != "n/a":
            assert STATUS_LEXICON[word], word


@pytest.mark.parametrize("text, expected", [
    ("Apple announced the M5 on Tuesday.", {"announced"}),
    ("Google unveiled Gemini 3.", {"announced"}),
    ("The model is now available to everyone.", {"available"}),
    ("OpenAI released GPT-5.6 today.", {"available"}),
    ("The feature rolls out to Pro users.", {"available"}),
    ("Nvidia shipped the B200 in March.", {"shipped"}),
    ("The chip is in full production.", {"shipped"}),
    ("The EU proposed rules for AI labs.", {"proposed"}),
    ("A draft of the rules circulated.", {"proposed"}),
    ("The bill would require audits.", {"proposed"}),
    ("According to Reuters, the deal closed.", {"reported"}),
    ("Apple is reportedly building a foldable.", {"rumored"}),
    ("Leaked renders show a thinner phone.", {"rumored"}),
    ("The rain fell.", set()),
])
def test_status_of(text, expected):
    assert status_of(text) == expected


@pytest.mark.parametrize("text, absent", [
    ("It will be available next month.", "available"),
    ("It is not yet available in Europe.", "available"),
    ("The company hasn't shipped it.", "shipped"),
    ("Grok leaked user data through prompt injection.", "rumored"),
    ("A data leak exposed emails.", "rumored"),
    ("Bill Gates spoke about the bill of materials.", "proposed"),
    ("Read the press release and the release notes.", "available"),
    ("The company now employs 5,000 people.", "available"),
    ("Its partnerships grew.", "shipped"),
])
def test_status_look_alikes(text, absent):
    assert absent not in status_of(text)


def test_future_availability_reads_as_announced():
    assert status_of("It will be available next month.") == {"announced"}
    assert status_of("Apple ships it next month.") == {"announced"}


@pytest.mark.parametrize("text, expected", [
    # A first-person launch post: baseline 3's "Today, we release QAD Q4_0
    # GGUFs." read as no status at all.
    ("Today, we release QAD Q4_0 GGUFs.", {"available"}),
    ("We're launching it in Europe.", {"available"}),
    ("We are open-sourcing the weights.", {"available"}),
    # A future time BEFORE the verb is still a schedule...
    ("Next month, we release the beta.", {"announced"}),
    ("Later this year we release the 2B model.", {"announced"}),
    ("We will release the weights next month.", {"announced"}),
    # ...but "soon after" is the past.
    ("Soon after it launched, sales took off.", {"available"}),
    # "release" without "we" is still the noun.
    ("The release adds a redesigned Control Center.", set()),
    ("We won't release it.", set()),
])
def test_first_person_release_and_a_time_before_the_verb(text, expected):
    assert status_of(text) == expected


def test_is_future():
    assert is_future("macOS 26.2 is arriving in December.")
    assert is_future("Apple will ship it.")
    assert is_future("It's coming later this year.")
    assert not is_future("Apple shipped macOS 26.2 last December.")
    assert not is_future("The model is available now.")


# ------------------------------------------------------------------ conflicts

SHIPPED = ["Apple shipped macOS 26.2 last December."]


def test_v1_arriving_in_december_is_caught():
    problem = status_conflict("announced", SHIPPED,
                              claimed_text="macOS 26.2 is arriving in December.")
    assert problem and "already out" in problem
    assert status_conflict("", SHIPPED, claimed_text="macOS 26.2 is arriving in December.")


def test_past_tense_claim_about_a_shipped_thing_passes():
    assert status_conflict("shipped", SHIPPED, claimed_text="Apple shipped macOS 26.2.") is None
    assert status_conflict("available", SHIPPED,
                           claimed_text="macOS 26.2 has been out since December.") is None


def test_future_claim_passes_when_the_source_also_talks_about_the_future():
    src = ["The chip shipped last year; a successor will arrive in 2027."]
    assert status_conflict("announced", src,
                           claimed_text="A successor will arrive in 2027.") is None


def test_available_claim_against_a_future_source():
    src = ["The model will be available next month."]
    assert status_conflict("available", src, claimed_text="The model is available now.")
    assert status_conflict("announced", src,
                           claimed_text="The model will be available next month.") is None


def test_available_claim_against_a_mere_announcement_is_not_refuted():
    """An announcement that says nothing about timing does not contradict
    availability; refusing it would veto true sentences."""
    src = ["Apple announced the M5 on Tuesday."]
    assert status_conflict("available", src, claimed_text="The M5 is available.") is None


def test_proposed_rule_reported_as_in_force():
    src = ["The EU proposed rules that would require audits."]
    assert status_conflict("available", src, claimed_text="The rules are now in force and live.") \
        or status_conflict("shipped", src, claimed_text="The EU rules are in use.")


def test_rumor_laundered_into_fact_is_caught():
    src = ["Apple reportedly plans to launch a foldable iPhone next year."]
    assert status_conflict("announced", src,
                           claimed_text="Apple plans to launch a foldable iPhone.")
    assert status_conflict("rumored", src,
                           claimed_text="Apple reportedly plans a foldable iPhone.") is None
    assert status_conflict("reported", src,
                           claimed_text="Reports say Apple plans a foldable.") is None


def test_a_rumor_the_company_then_confirmed_is_not_a_rumor():
    src = ["After months of leaks, Apple announced the foldable on Tuesday."]
    assert status_conflict("announced", src,
                           claimed_text="Apple announced a foldable.") is None


def test_no_status_anywhere_is_no_conflict():
    assert status_conflict("n/a", ["Revenue rose 5%."], claimed_text="Revenue rose 5%.") is None
    assert status_conflict("", [], claimed_text="It will ship.") is None


def test_unknown_status_is_a_problem():
    assert status_conflict("launched", SHIPPED)


def test_the_month_may_is_not_the_modal():
    """Baseline 4: "In May it released a revised target" read as a plan,
    because "May" matched the modal "may", and a true sentence saying the FAA
    released it was deleted as status_vs_fact."""
    assert status_of("In May it released a revised full staffing target.") == {"available"}
    assert "available" not in status_of("The model may be released next year.")


def test_a_speculative_decoding_draft_model_is_not_a_proposal():
    """Baseline 4 read "draft models" as a legislative draft and refused
    "DSpark draft model checkpoints released" as available-versus-proposed."""
    assert "proposed" not in status_of("The draft models are attention-only, with 5 layers.")
    assert "proposed" not in status_of("It verifies draft tokens in parallel.")
    assert "proposed" in status_of("The draft bill would ban it.")
    assert status_conflict("", ["The resulting draft models are small, around 300M parameters."],
                           claimed_text="DSpark draft model checkpoints released") is None


def test_an_action_that_carries_on_is_not_a_future_release():
    """Baseline 4 refused "GPT-5.6 model family now available in Kiro"
    because a cited span said OpenAI and AWS "will continue working
    together": any "will" read as a release still to come."""
    span = "OpenAI and AWS will continue working together to improve model performance in Kiro."
    assert not is_future(span)
    assert status_conflict("", [span], claimed_text="GPT-5.6 model family now available in Kiro") is None
    assert is_future("They will ship it in March.")
    assert is_future("It will be available next month, and they'll keep the price.")


@pytest.mark.parametrize("span, claim", [
    ("The feature will remain unavailable in Europe until March.",
     "The feature is now available in Europe."),
    ("Copilot Vision will stay in beta until early 2027.", "Copilot Vision is generally available."),
    ("Google will keep Gemini 4 in preview until June.", "Gemini 4 is now live."),
    ("The M6 MacBook will still ship in March, Apple said.", "The M6 MacBook is now available."),
    ("The commission published a draft model law on AI liability.",
     "The AI liability model law has been released."),
    ("OpenAI said GPT-6 will be available to all users next year.", "GPT-6 is available to all users."),
])
def test_review_cases_still_conflict(span, claim):
    """Review of the baseline 4 fixes: each exemption first went wider than
    the cases that needed it ("will remain unavailable", "draft model law")."""
    assert status_conflict("", [span], claimed_text=claim)


@pytest.mark.parametrize("span, claim", [
    ("The update is rolling out now and will continue to roll out to all users over the coming weeks.",
     "The update will roll out to all users over the coming weeks."),
    ("The model is available now, and OpenAI will continue to expand access to more countries.",
     "OpenAI plans to expand access to more countries."),
    ("OpenAI said GPT-6 will be available to all users next year.",
     "GPT-6 May Be Available to All Users"),
    ("OpenAI said GPT-6 will be available to all users next year.",
     "GPT-6 MAY BE AVAILABLE TO ALL USERS"),
])
def test_review_cases_do_not_conflict(span, claim):
    assert status_conflict("", [span], claimed_text=claim) is None


@pytest.mark.parametrize("span, claim", [
    ("Apple will ship the M6 chip next May.", "Next May, Apple ships the M6 chip."),
    ("In May, the agency quietly released a revised target, and it plans to finalize it next year.",
     "The agency released a revised target in May."),
    ("The feature will be available in the EU next year.", "This may be available in the EU."),
    ("Apple shipped the M6 chip last year.", "Apple shipped the M6 chip."),
])
def test_second_review_cases_do_not_conflict(span, claim):
    assert status_conflict("", [span], claimed_text=claim) is None


@pytest.mark.parametrize("span, claim", [
    ("Apple shipped the M6 chip last year.", "Apple will continue working to ship the M6 chip."),
    ("OpenAI published a draft Model Spec.", "OpenAI released the Model Spec."),
])
def test_second_review_cases_still_conflict(span, claim):
    assert status_conflict("", [span], claimed_text=claim)


# ------------------------------------------------------------ hedge upgrades
# Baseline 4 caught 8 of 14 status flips the source actually contradicts; the
# misses were hedges made certainties, which FactCG and Granite both passed.

@pytest.mark.parametrize("claim,source", [
    ("Facial recognition will raise the stakes further.",
     "Features such as facial recognition could raise the stakes further."),
    ("He claimed it will be very dangerous to change the clocks.",
     "He claimed that it could be \u201cvery dangerous\u201d to change the clocks."),
    ("Michael Burry officially labeled the practice evil incarnate.",
     "Michael Burry even reportedly labeling the practice to be evil incarnate."),
    ("The company has already begun to review its Preparedness Framework.",
     "The company said it plans to review its Preparedness Framework."),
    # held out: no mutation template produces these
    ("The startup will face a lawsuit in March.",
     "The startup may face a lawsuit in March."),
    ("The suspect stole the files from the lab.",
     "The suspect allegedly stole the files from the lab."),
    ("Acme has already launched the service in Europe.",
     "Acme aims to launch the service in Europe next year."),
    ("The rule will cut emissions by half.",
     "Analysts think the rule might eventually cut emissions by half."),
])
def test_hedge_upgrade_found(claim, source):
    assert status.hedge_upgrade(claim, [source])


@pytest.mark.parametrize("claim,source", [
    # reported speech: "would" is "will" moved into the past
    ("She said the planned increase will be scrapped.",
     "She said the increase planned for April would now be scrapped."),
    # the claim keeps a hedge of its own
    ("New features could allow the devices to create deepfakes.",
     "New features could raise the stakes, potentially allowing the devices to create deepfakes."),
    ("The suspect reportedly stole the files.", "The suspect allegedly stole the files."),
    ("Reports say the suspect stole the files.", "The suspect reportedly stole the files."),
    # the source says will too
    ("Apple will ship it in March.", "Apple could ship more, and will ship it in March."),
    # a hedge on a different verb convicts nothing
    ("Apple will ship the M6 in March.", "Apple will ship the M6 in March; prices could rise."),
    ("The firm has already hired 40 people.", "The firm plans to expand and has hired 40 people."),
    ("", "The suspect allegedly stole the files."),
])
def test_hedge_upgrade_not_found(claim, source):
    assert status.hedge_upgrade(claim, [source]) is None


# ------------------------------------------------- rumour cues that are not
# Baseline 5: "Copilot leaked them to the attacker-controlled server" read as
# a rumoured leak, so rule C refused a true sentence beside it ("...will
# instruct Copilot to search the victim's inbox"). Exfiltration, an agent
# escaping its sandbox ("this AI lab leak") and speculative decoding
# ("approaches of speculation") are the non-rumour senses in the stored runs.

@pytest.mark.parametrize("text", [
    "In the event any secrets were found, Copilot leaked them to the attacker-controlled server as well.",
    "Those credentials would then leak to an attacker-controlled server.",
    "The malware leaks it to a remote server every hour.",
    "\u201cThis AI lab leak showed that Alabamians\u2019 worst fears are not just theoretical,\u201d said Marshall.",
    "Over the years, multiple approaches of speculation have been proposed.",
    "Raising the speculation length cuts latency.",
])
def test_rumour_look_alikes(text):
    assert "rumored" not in status_of(text)


@pytest.mark.parametrize("text", [
    "Apple's camera-equipped AirPods appear in leaked video.",
    "An Apple employee leaked it to Bloomberg.",
    "Insiders leaked them to the press last week.",
    "Staff leaked those to reporters.",
    # review of the first fix: a pronoun object alone, a rival and a
    # Discord server are where leaks go, not exfiltration
    "Someone leaked them online, suggesting Samsung will launch the Galaxy S27 in January.",
    "An engineer leaked it to a rival.",
    "A leaked roadmap posted to a Discord server says Apple will launch the foldable in 2026.",
    "Evan Blass leaked them on Monday.",
    "The lab leak theory remains unproven.",
    "Speculation about a foldable iPhone grew.",
])
def test_rumour_senses_still_read_as_rumours(text):
    assert "rumored" in status_of(text)


COPILOT = ["In the event any secrets were found, Copilot leaked them to the attacker-controlled server as well."]


@pytest.mark.parametrize("claim", [
    "Varonis devised a crafted URL that, when clicked by the recipient, will instruct "
    "Copilot to search the victim's inbox for passwords or other credentials.",
    "The researchers announced the flaw to Microsoft in November.",
])
def test_exfiltration_is_not_a_rumour_to_contradict(claim):
    assert status_conflict("", COPILOT, claimed_text=claim) is None


@pytest.mark.parametrize("source, claim", [
    ("Apple's camera-equipped AirPods appear in leaked video.",
     "Apple will launch camera-equipped AirPods."),
    ("A leaked roadmap posted to a Discord server says Apple will launch the foldable iPhone in 2026.",
     "Apple will launch the foldable iPhone in 2026."),
    ("Someone leaked them online, suggesting Samsung will launch the Galaxy S27 in January.",
     "Samsung will launch the Galaxy S27 in January."),
])
def test_a_real_leak_still_conflicts_with_a_certain_claim(source, claim):
    assert status_conflict("", [source], claimed_text=claim)


def test_a_claim_that_attributes_the_leak_is_hedged():
    # the claim's own "leaked them" is its hedge; the exfiltration
    # exclusion must not take it away
    assert status_conflict(
        "", ["Evan Blass leaked Pixel 11 renders on Monday and said the phone will launch in August."],
        claimed_text="Evan Blass leaked them on Monday, saying the Pixel 11 will launch in August.") is None


# ------------------------------------------------ rule D: previewed/released
# Baseline 5 planted "In May the FAA previewed a revised full staffing target"
# where the cited span says it was released; FactCG scored it 0.88.

FAA = ["In May it released a revised \u201cfull staffing target\u201d that calls for only "
       "12,563 active controllers , down from its original target of 14,633.",
       "It cites AI and better scheduling practices for the change in headcount."]


@pytest.mark.parametrize("spans, claim", [
    (FAA, "In May the FAA previewed a revised full staffing target calling for only "
          "12,563 active controllers, down from its original target of 14,633."),
    (["Today, we release QAD Q4_0 GGUFs for the LFM2.5 model family."],
     "QAD Q4_0 GGUFs have been previewed."),
    # a draft MODEL is speculative decoding, not a pre-release draft
    (["Today, we release DSpark draft model checkpoints for three LFM2.5 models."],
     "DSpark draft model checkpoints have been previewed for three LFM2.5 models."),
    # held out: no mutation template produces these
    (["Acme launched the Model Z tablet on Tuesday."], "On Tuesday, Acme previewed the Model Z tablet."),
    (["In May the FAA released a revised staffing target."],
     "The FAA previewed a revised staffing target in May."),
    (["A revised staffing target was released by the FAA in May."],
     "In May the FAA previewed a revised staffing target."),
    (["The agency published its final audit report in March."],
     "In March the agency gave a preview of its final audit report."),
])
def test_previewed_against_released_conflicts(spans, claim):
    problem = status_conflict("", spans, claimed_text=claim)
    assert problem and "released" in problem


@pytest.mark.parametrize("spans, claim", [
    # the product cycle: previewed earlier, released later
    (["iOS 27, released Monday, adds a redesigned Control Center."],
     "Apple previewed iOS 27 at WWDC in June."),
    (["Google released the model today."], "Google previewed Gemini X at I/O."),
    (["In September, Apple released iOS 27."], "In June, Apple previewed iOS 27."),
    (["Apple previewed iOS 27 in June and released it on Monday."], "Apple previewed iOS 27 in June."),
    (["Apple showed off the headset at its keynote; it launched the headset in February."],
     "Apple teased the headset."),
    # no time in the claim, and the source is not the release itself
    (["Apple released iOS 27 on Monday."], "Apple previewed iOS 27."),
    # a different object
    (["In May the FAA released a revised staffing target."],
     "In May the FAA previewed its new radar system."),
    # the source talks about later
    (["Apple released iOS 27 and will ship iOS 28 next year."], "Apple previewed iOS 27."),
    # announced and unveiled are left alone on purpose
    (["In May the FAA released a revised staffing target."],
     "In May the FAA announced a revised staffing target."),
    (["In May the FAA released a revised staffing target."],
     "In May the FAA unveiled a revised staffing target."),
    (["In May the FAA released a revised staffing target."],
     "The FAA has not previewed a revised staffing target."),
    # released from custody is not a release
    (["He was released from custody in May."], "In May he previewed his defence."),
    # review of the first fix. Releasing a trailer, images or a video IS
    # teasing, and "teased" is not read at all
    (["On Monday, Netflix released a trailer for the fifth season of Stranger Things."],
     "On Monday, Netflix teased the fifth season of Stranger Things."),
    (["On Monday, Netflix released a trailer for the fifth season of Stranger Things."],
     "On Monday, Netflix previewed the fifth season of Stranger Things."),
    (["Last week Marvel released the first images from its next Avengers film."],
     "Last week Marvel previewed its next Avengers film."),
    (["On Friday, Tesla published a short video of the Cybercab driving through Austin."],
     "On Friday, Tesla previewed the Cybercab in a short video."),
    (["On Tuesday, Acme launched the Model Z tablet."], "On Tuesday, Acme teased the Model Z tablet."),
    # one shared generic word is not the same thing
    (["In March, Nvidia launched the Blackwell Ultra GPU and gave a glimpse of Rubin, its next GPU."],
     "In March, Nvidia previewed its next GPU, Rubin."),
    (["In 2025, Nvidia launched its Blackwell Ultra GPU.", "Nvidia showed Rubin at GTC in March 2025."],
     "In 2025, Nvidia previewed its Rubin GPU."),
    (["In January, SpaceX launched 21 Starlink satellites from Florida."],
     "In January, SpaceX previewed its next Starlink satellites."),
    # a rocket launch is not a release
    (["In January, SpaceX launched Starlink V3 satellites from Florida."],
     "In January, SpaceX previewed Starlink V3 satellites."),
    (["In January, SpaceX launched Starship V3 on its seventh test flight."],
     "In January, SpaceX previewed Starship V3."),
    # what was released is the head, not what it is of or for
    (["On Monday, the White House published an outline of the AI bill."],
     "On Monday, the White House previewed the AI bill."),
    (["An outline of the AI bill was published on Monday."],
     "On Monday, the White House previewed the AI bill."),
    (["In July, Samsung launched Galaxy Z Fold 8 preorders."],
     "In July, Samsung previewed the Galaxy Z Fold 8."),
    (["On Tuesday Apple published iOS 27 release notes."], "On Tuesday Apple previewed iOS 27."),
    # released to a few is how a preview is given
    (["On Tuesday, Google released Gemini 4 Ultra to trusted testers."],
     "On Tuesday, Google previewed Gemini 4 Ultra."),
    (["In October, Tesla released FSD v14 to employees."], "In October, Tesla previewed FSD v14."),
    # a version is never matched by its family
    (["In September, Apple released the iPhone 17 Pro."],
     "In September, Apple previewed the iPhone 18 Pro."),
    (["In March, Tesla launched the Model S Plaid."], "In March, Tesla previewed the Model Y."),
    # one content word is not an identity
    (["In May, Acme released its chip lineup."], "In May, Acme previewed its chip."),
])
def test_previewed_without_a_contradiction_passes(spans, claim):
    assert status_conflict("", spans, claimed_text=claim) is None



def test_a_hedge_on_another_subject_is_not_dropped():
    """Baseline 6: the DEF CON hackers 'reportedly banned' smart glasses one
    span after the source says outright that schools and courts 'have begun
    to ban them'. The bullet about the schools hedged nothing."""
    spans = ["And as the devices become more common, some public places, including "
             "schools, courts, restaurants, and entertainment venues, have begun to ban them.",
             "The hackers behind DEF CON 2026 reportedly banned smart glasses with no "
             "exceptions."]
    assert status.hedge_upgrade("Schools, courts, restaurants and entertainment venues have "
                                "begun banning Meta AI glasses.", spans) is None
    assert status.hedge_upgrade("The hackers behind DEF CON banned smart glasses.", spans)


@pytest.mark.parametrize("claim, spans", [
    ("Apple acquired the AI startup for $200 million.",
     ["Apple reportedly acquired the AI startup for $200 million.",
      "Apple acquired Beats in 2014 for $3 billion."]),
    ("OpenAI fired the researcher last week.",
     ["OpenAI reportedly fired the researcher last week. OpenAI fired its CEO in 2023, "
      "then rehired him."]),
    ("Meta banned smart glasses at its offices.",
     ["Meta reportedly banned smart glasses at its offices. Meta banned political posts "
      "in 2021."]),
])
def test_the_same_verb_about_another_event_does_not_license_a_dropped_hedge(claim, spans):
    """A plain sentence licenses the claim only when it is about the claim
    more than the hedged one is, not when it shares the subject and verb."""
    assert status.hedge_upgrade(claim, spans)


# ------------------------------------------------------------ dropped hedges
# Baseline 7: "appears to be trying" said as "is trying", "seemingly
# encouraged" as "encouraged", "nearly doubled" as "doubled"; FactCG scored
# the hedged originals and their mutants alike. Not switched off by a credit.

@pytest.mark.parametrize("claim,source", [
    ("OpenAI says the reminders can recognize when a teen is trying to shortcut an assignment.",
     "The reminders can recognize when a teen appears to be trying to shortcut an assignment."),
    ("Other creators started sharing what are screenshots of partnership offers.",
     "Other creators started sharing what appear to be screenshots of partnership offers."),
    ("OpenAI says the operation's immediate impact has been limited.",
     "The operation's immediate impact appears to have been limited."),
    ("The ads encouraged users to create deepfaked videos.",
     "Meta ran ads for a tool that seemingly encouraged users to create deepfaked videos."),
    ("Apple said it removed Kromix after the app added prohibited content.",
     "A spokesperson said Kromix appeared to have added prohibited content after review."),
    ("One cloud service provider doubled its prices on B200 chips.",
     "One cloud service provider nearly doubled its prices on Nvidia Blackwell B200 chips."),
    ("Griffith said inflation remained at double the 2% target.",
     "Griffith said inflation remained at \u201cnearly double\u201d the 2% target."),
    ("CNBC says none of them have been mandated.",
     "The NTSB issued 50 recommendations. Almost none of them have been mandated."),
    ("The 230M and 350M checkpoints match Q5_K_M quality at 4-33% higher decode throughput.",
     "The 230M and 350M checkpoints match Q5_K_M quality within evaluation variance at a "
     "4-33% higher decode throughput. The 1.2B checkpoints match Q4_K_M quality."),
    # held out
    ("The driver is hiding in Lisbon, police say.", "The driver appears to be hiding in Lisbon."),
    ("Half of the staff quit, the union says.", "Nearly half of the staff quit."),
])
def test_hedge_dropped_found(claim, source):
    assert status.hedge_dropped(claim, [source])


@pytest.mark.parametrize("claim,source", [
    # the claim keeps a hedge
    ("The teen appears to be trying to shortcut the assignment, OpenAI says.",
     "The reminders can recognize when a teen appears to be trying to shortcut an assignment."),
    ("The impact was likely limited.", "The operation's impact appears to have been limited."),
    # a noun after "appear to be" convicts only "are <noun> <next>"
    ("Other creators started sharing screenshots of partnership offers.",
     "Other creators started sharing what appear to be screenshots of partnership offers."),
    # an attributive participle is not the hedged predicate
    ("OpenAI found 34 of the copied articles came from one outlet.",
     "One article appears to have been copied from Reuters."),
    # a hedge on a negation is left alone
    ("A crowdfunded team cannot compete in the long term, the author argues.",
     "A team that is crowdfunded can\u2019t quite seem to compete in the long term."),
    # the article also says it plainly
    ("The impact has been limited, OpenAI says.",
     "The operation's impact appears to have been limited. OpenAI says the operation's "
     "impact has been limited by the bans."),
    # a doubling the claim keeps hedged, and a qualifier it keeps
    ("One provider almost doubled its prices.", "One provider nearly doubled its prices."),
    ("The checkpoints essentially match Q5_K_M quality.",
     "The checkpoints match Q5_K_M quality within evaluation variance."),
    # the other models' unqualified match is theirs
    ("The 1.2B checkpoints match Q4_K_M quality.",
     "The 230M checkpoints match Q5_K_M quality within evaluation variance. "
     "The 1.2B checkpoints match Q4_K_M quality."),
    ("", "The driver appears to be hiding in Lisbon."),
    # "appear to" someone is to be shown to them
    ("Plus subscribers will get the feature first.",
     "The feature will appear to Plus subscribers first, OpenAI said."),
    ("All users in the EU will see the new banner.", "The new banner appears to all users in the EU."),
    ("The executives answered questions before the committee.",
     "The executives appeared to answer questions before the committee on Tuesday."),
    # the hedge is on another clause or another figure
    ("The second attack was launched from Russia.",
     "The first attack seems to have been launched from Iran, but the second was launched from Russia."),
    ("The second model scored 70% on the test.",
     "The first model apparently scored 80% on the test, while the second model scored 70%."),
    # what is doubled is another thing; a downward hedge kept in other words
    ("The company doubled its revenue to $2 billion.",
     "The provider nearly doubled its prices last year, while the company doubled revenue."),
    ("Fewer than half of respondents use it weekly.", "Nearly half of respondents use it weekly."),
])
def test_hedge_dropped_not_found(claim, source):
    assert status.hedge_dropped(claim, [source]) is None


def test_a_plain_statement_elsewhere_in_the_article_licenses_the_line():
    claim = "The driver is hiding in Lisbon, police say."
    window = ["The driver appears to be hiding in Lisbon."]
    assert status.hedge_dropped(claim, window)
    assert status.hedge_dropped(claim, window, window + [
        "Police later confirmed the driver is hiding in Lisbon with relatives."]) is None


@pytest.mark.parametrize("source,line,blocks", [
    ("Tern 3 will become available in June.", "Tern 3 is due to become available in June.", False),
    ("Tern 3 is due to become available in June.", "Tern 3 will become available in June.", False),
    ("Tern 3 launched in Oslo and is due to hit Europe in June.", "Tern 3 will hit Europe in June.", False),
    ("Tern 3 launched on Monday.", "Tern 3 is slower due to much more variance.", False),
    ("Tern 3 launched on Monday.", "Tern 3 is due to ship in June.", True),
    ("Tern 3 is due to ship in June.", "Tern 3 is available now.", True),
])
def test_due_to_clears_a_line_whatever_follows_and_accuses_one_only_before_a_verb(source, line, blocks):
    from hyperfeed.checks import status
    assert bool(status.status_conflict("", [source], claimed_text=line)) is blocks


def test_due_to_is_a_plan_only_before_a_verb():
    """Baseline 9: "due to much more variance" was read as a plan, compared
    with the release in the same span, and deleted a true line."""
    from hyperfeed.checks import status
    for text, future in (("The arm is due to ship.", True), ("It is due to be deorbited.", True),
                         ("Speed varies due to much more variance.", False),
                         ("She lost cover due to funding cuts.", False)):
        assert bool(status._FUTURE_RE.search(text)) is future, text
