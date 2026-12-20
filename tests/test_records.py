

def test_check_spans_add_a_byline_naming_the_publisher():
    from hyperfeed.records import BYLINE_SPAN_ID, Source, Span, check_spans
    src = Source("https://openai.com/x", "T", "OpenAI", "", "We banned it.", [Span(1, "We banned it.")])
    spans = check_spans(src)
    assert sorted(spans) == [BYLINE_SPAN_ID, 1] and "OpenAI" in spans[BYLINE_SPAN_ID].text
    assert sorted(check_spans(Source("u", "T", "", "", "x", [Span(1, "x")]))) == [1]
