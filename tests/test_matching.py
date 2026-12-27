import pytest

from app.matching import (
    DEFAULT_PREFERENCES,
    MatchingConfig,
    MatchingEngine,
    MatchingPreferences,
    preferences_from_frame,
    resolve_active_event,
    resolve_active_mode,
    score_preferences,
)


def test_score_adds_interest_mood_and_language_points():
    preferences_a = MatchingPreferences(
        interests=("cricket", "music"), mood="casual", language="english"
    )
    preferences_b = MatchingPreferences(
        interests=("music", "cricket"), mood="casual", language="english"
    )

    assert score_preferences(preferences_a, preferences_b) == 55


def test_preferences_frame_filters_unknown_tags_deduplicates_and_limits():
    preferences = preferences_from_frame(
        {
            "type": "prefs",
            "interests": [
                "cricket",
                "cricket",
                "bogus",
                "football",
                "anime",
                "music",
                "movies",
                "gaming",
            ],
            "mood": "study_buddy",
            "language": "nepali",
        }
    )

    assert preferences == MatchingPreferences(
        interests=("cricket", "football", "anime", "music", "movies"),
        mood="study_buddy",
        language="nepali",
    )


def test_invalid_preferences_frame_uses_neutral_defaults():
    assert preferences_from_frame(None) == DEFAULT_PREFERENCES
    assert (
        preferences_from_frame({"type": "prefs", "interests": ["music", 7]}) == DEFAULT_PREFERENCES
    )
    assert (
        preferences_from_frame({"type": "prefs", "interests": [], "mood": "flirting"})
        == DEFAULT_PREFERENCES
    )


def test_matching_relaxes_by_the_longer_wait_and_allows_language_conflicts_last():
    now = [3.99]
    engine = MatchingEngine(clock=lambda: now[0])
    language_conflict = MatchingPreferences(language="nepali")
    english_user = MatchingPreferences(language="english")

    assert engine.evaluate(language_conflict, english_user, 0, 3.99) is None

    now[0] = 4
    assert (
        engine.evaluate(
            MatchingPreferences(interests=("music",)),
            MatchingPreferences(interests=("music",)),
            0,
            4,
        ).relaxation_stage
        == "relaxed"
    )

    now[0] = 10
    decision = engine.evaluate(language_conflict, english_user, 0, 9.99)
    assert decision is not None
    assert decision.relaxation_stage == "fallback"
    assert decision.language_conflict is True
    assert decision.quality == "random"


def test_strict_window_requires_twenty_points_then_accepts_any_positive_score():
    now = [3.99]
    engine = MatchingEngine(clock=lambda: now[0])
    mood_match = MatchingPreferences(mood="casual")
    language_match = MatchingPreferences(language="english")

    assert engine.evaluate(mood_match, mood_match, 0, 0) is None
    decision = engine.evaluate(language_match, language_match, 0, 0)
    assert decision is not None
    assert decision.score == 20

    now[0] = 4
    decision = engine.evaluate(mood_match, mood_match, 0, 0)
    assert decision is not None
    assert decision.score == 15
    assert decision.relaxation_stage == "relaxed"


def test_resolve_active_mode_requires_matching_specific_mood():
    play = MatchingPreferences(mood="play_a_game")
    study = MatchingPreferences(mood="study_buddy")
    any_mood = MatchingPreferences(mood="any")

    assert resolve_active_mode(play, play) == "play_a_game"
    assert resolve_active_mode(play, study) == "any"
    assert resolve_active_mode(play, any_mood) == "any"
    assert resolve_active_mode(any_mood, any_mood) == "any"


def test_matching_config_from_environment_and_validation():
    assert MatchingConfig.from_environment({}).allow_best_match_scan is True
    assert (
        MatchingConfig.from_environment({"ONLINEWSTRANGERS_BEST_MATCH_SCAN": "0"})
        .allow_best_match_scan
        is False
    )
    assert (
        MatchingConfig.from_environment({"ONLINEWSTRANGERS_BEST_MATCH_SCAN": "false"})
        .allow_best_match_scan
        is False
    )
    assert (
        MatchingConfig.from_environment({"ONLINEWSTRANGERS_BEST_MATCH_SCAN": "true"})
        .allow_best_match_scan
        is True
    )
    with pytest.raises(ValueError):
        MatchingConfig(reported_pair_ttl_seconds=-1)
    with pytest.raises(ValueError):
        MatchingConfig(reported_network_pair_ttl_seconds=-1)


def test_event_id_validation_scoring_and_resolution():
    valid = preferences_from_frame(
        {"type": "prefs", "interests": ["cricket"], "event_id": "cricket-night"},
        valid_event_ids={"cricket-night"},
    )
    assert valid.event_id == "cricket-night"

    unknown = preferences_from_frame(
        {"type": "prefs", "interests": ["cricket"], "event_id": "made-up"},
        valid_event_ids={"cricket-night"},
    )
    assert unknown.event_id is None
    assert unknown.interests == ("cricket",)

    a = MatchingPreferences(event_id="cricket-night")
    b = MatchingPreferences(event_id="cricket-night")
    c = MatchingPreferences(event_id="game-night")
    assert score_preferences(a, b) == 25
    assert score_preferences(a, c) == 0
    assert resolve_active_event(a, b) == "cricket-night"
    assert resolve_active_event(a, c) is None
