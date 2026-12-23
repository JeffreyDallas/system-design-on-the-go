from podcast_pipeline.performance import (
    PERFORMANCE_FORMAT,
    build_performance_plan,
    performance_hash,
    validate_performance,
)


def test_performance_plan_is_separate_from_transcript_text():
    episode = {"turns": [
        {"speaker": "A", "text": "I think the cache is workable."},
        {"speaker": "B", "text": "Could we test the failure path first?"},
    ]}

    plan = build_performance_plan(episode)

    assert plan["format"] == PERFORMANCE_FORMAT
    assert plan["turns"][0]["delivery"] == "reflective"
    assert plan["turns"][1]["pause_before_ms"] > plan["turns"][0]["pause_before_ms"]
    assert validate_performance(plan, episode) == plan
    assert performance_hash(plan)


def test_performance_plan_rejects_misaligned_cues():
    episode = {"turns": [{"speaker": "A", "text": "A clear engineering point."}]}
    plan = {"format": PERFORMANCE_FORMAT, "turns": [{
        "speaker": "B", "pause_before_ms": 100, "pause_after_ms": 100,
        "delivery": "conversational",
    }]}

    try:
        validate_performance(plan, episode)
    except ValueError as exc:
        assert "speaker" in str(exc)
    else:
        raise AssertionError("misaligned performance cue was accepted")
