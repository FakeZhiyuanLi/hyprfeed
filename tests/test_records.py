

def test_check_spans_add_a_byline_naming_the_publisher():
    from hyperfeed.records import BYLINE_SPAN_ID, Source, Span, check_spans
    src = Source("https://openai.com/x", "T", "OpenAI", "", "We banned it.", [Span(1, "We banned it.")])
    spans = check_spans(src)
    assert sorted(spans) == [BYLINE_SPAN_ID, 1] and "OpenAI" in spans[BYLINE_SPAN_ID].text
    assert sorted(check_spans(Source("u", "T", "", "", "x", [Span(1, "x")]))) == [1]


def test_fact_voice_is_inferred_for_facts_stored_before_voice_existed():
    from hyperfeed.records import Fact, fact_from, fact_voice, to_dict
    assert fact_voice(Fact("f1", "x", "event", [1])) == "none"
    assert fact_voice(Fact("f1", "x", "claim", [1], attribution="Apple")) == "speech"
    assert fact_voice(Fact("f1", "x", "quote", [1], quote="x", speaker="A B")) == "quoted"
    assert fact_voice(Fact("f1", "x", "claim", [1], attribution="OpenAI", voice="publisher")) \
        == "publisher"
    old = to_dict(Fact("f1", "x", "event", [1]))
    del old["voice"]
    assert fact_from(old).voice == ""
