from auto_research.stages.spec_writer import _slugify


def test_slugify_preserves_complete_topic_under_limit() -> None:
    assert (
        _slugify("Do LLMs exhibit systematic political bias?")
        == "do-llms-exhibit-systematic-political-bias"
    )


def test_slugify_cuts_long_slugs_at_word_boundary() -> None:
    raw = (
        "Research question about institutional trust and model evaluation in public "
        "administration accountability transparency and governance"
    )
    slug = _slugify(raw)
    assert len(slug) <= 80
    assert not slug.endswith("-")
    assert slug == "research-question-about-institutional-trust-and-model-evaluation-in-public"


def test_slugify_strips_edges_and_collapses_punctuation() -> None:
    assert _slugify(" -- What!!!  counts as   evidence??? -- ") == "what-counts-as-evidence"


def test_slugify_falls_back_to_hard_cut_when_no_boundary() -> None:
    slug = _slugify("x" * 100)
    assert slug == "x" * 80
