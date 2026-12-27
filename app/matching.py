"""In-memory preference validation and match scoring, independent of WebSockets."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Literal

INTERESTS = (
    "cricket",
    "football",
    "anime",
    "music",
    "movies",
    "gaming",
    "coding",
    "tech",
    "study",
    "travel",
    "books",
    "fitness",
    "food",
    "art",
    "memes",
)
MOODS = (
    "any",
    "casual",
    "vent",
    "speed_chat",
    "language_practice",
    "study_buddy",
    "play_a_game",
)
LANGUAGES = ("any", "nepali", "english")
_INTEREST_SET = frozenset(INTERESTS)
_MOOD_SET = frozenset(MOODS)
_LANGUAGE_SET = frozenset(LANGUAGES)
_EVENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

MatchQuality = Literal["great", "good", "random"]
RelaxationStage = Literal["strict", "relaxed", "fallback"]


@dataclass(frozen=True, slots=True)
class MatchingPreferences:
    interests: tuple[str, ...] = ()
    mood: str = "any"
    language: str = "any"
    event_id: str | None = None


DEFAULT_PREFERENCES = MatchingPreferences()


@dataclass(frozen=True, slots=True)
class MatchingConfig:
    strict_window_seconds: float = 4.0
    relaxed_window_seconds: float = 10.0
    recent_partner_seconds: float = 5 * 60
    reported_pair_ttl_seconds: float = 24 * 60 * 60
    reported_network_pair_ttl_seconds: float = 2 * 60 * 60
    next_window_seconds: float = 30.0
    next_cooldown_seconds: float = 10.0
    strict_minimum_score: int = 20
    relaxed_minimum_score: int = 1
    allow_best_match_scan: bool = False

    def __post_init__(self) -> None:
        if self.strict_window_seconds < 0:
            raise ValueError("strict_window_seconds cannot be negative")
        if self.relaxed_window_seconds <= self.strict_window_seconds:
            raise ValueError("relaxed_window_seconds must exceed strict_window_seconds")
        if (
            self.recent_partner_seconds < 0
            or self.reported_pair_ttl_seconds < 0
            or self.reported_network_pair_ttl_seconds < 0
            or self.next_window_seconds <= 0
            or self.next_cooldown_seconds < 0
        ):
            raise ValueError("matching and queue timing settings must be valid")
        if self.strict_minimum_score < 0 or self.relaxed_minimum_score < 0:
            raise ValueError("match score thresholds cannot be negative")

    @classmethod
    def from_environment(cls, env: Mapping[str, str]) -> MatchingConfig:
        raw_scan = env.get("ONLINEWSTRANGERS_BEST_MATCH_SCAN", "").strip().lower()
        if not raw_scan:
            return cls(allow_best_match_scan=True)
        return cls(allow_best_match_scan=raw_scan not in {"0", "false", "no", "off"})


DEFAULT_MATCHING_CONFIG = MatchingConfig()


@dataclass(frozen=True, slots=True)
class MatchDecision:
    score: int
    shared_interests: tuple[str, ...]
    quality: MatchQuality
    relaxation_stage: RelaxationStage
    language_conflict: bool


def preferences_from_frame(
    frame: object,
    *,
    valid_event_ids: Collection[str] | None = None,
) -> MatchingPreferences:
    """Validate a prefs frame; malformed frames use neutral defaults."""

    if not isinstance(frame, Mapping) or frame.get("type") != "prefs":
        return DEFAULT_PREFERENCES

    interests = frame.get("interests", [])
    mood = frame.get("mood", "any")
    language = frame.get("language", "any")
    if (
        not isinstance(interests, list)
        or any(not isinstance(interest, str) for interest in interests)
        or not isinstance(mood, str)
        or mood not in _MOOD_SET
        or not isinstance(language, str)
        or language not in _LANGUAGE_SET
    ):
        return DEFAULT_PREFERENCES

    accepted: list[str] = []
    seen: set[str] = set()
    for interest in interests:
        if interest in _INTEREST_SET and interest not in seen:
            accepted.append(interest)
            seen.add(interest)
            if len(accepted) == 5:
                break

    raw_event = frame.get("event_id")
    event_id: str | None = None
    if isinstance(raw_event, str):
        candidate = raw_event.strip().lower()
        if _EVENT_ID_RE.fullmatch(candidate) and (
            valid_event_ids is None or candidate in valid_event_ids
        ):
            event_id = candidate

    return MatchingPreferences(tuple(accepted), mood, language, event_id=event_id)


def shared_interests(
    preferences_a: MatchingPreferences,
    preferences_b: MatchingPreferences,
) -> tuple[str, ...]:
    interests_b = set(preferences_b.interests)
    return tuple(
        interest
        for interest in INTERESTS
        if interest in preferences_a.interests and interest in interests_b
    )


def score_preferences(
    preferences_a: MatchingPreferences,
    preferences_b: MatchingPreferences,
) -> int:
    score = 10 * len(shared_interests(preferences_a, preferences_b))
    if preferences_a.mood != "any" and preferences_a.mood == preferences_b.mood:
        score += 15
    if preferences_a.language != "any" and preferences_a.language == preferences_b.language:
        score += 20
    if preferences_a.event_id is not None and preferences_a.event_id == preferences_b.event_id:
        score += 25
    return score


def has_language_conflict(
    preferences_a: MatchingPreferences,
    preferences_b: MatchingPreferences,
) -> bool:
    return (
        preferences_a.language in {"nepali", "english"}
        and preferences_b.language in {"nepali", "english"}
        and preferences_a.language != preferences_b.language
    )


def match_quality(score: int) -> MatchQuality:
    if score >= 20:
        return "great"
    if score > 0:
        return "good"
    return "random"


def resolve_active_mode(
    preferences_a: MatchingPreferences,
    preferences_b: MatchingPreferences,
) -> str:
    """Return a shared specific mood when both participants chose it."""
    if preferences_a.mood != "any" and preferences_a.mood == preferences_b.mood:
        return preferences_a.mood
    return "any"


def resolve_active_event(
    preferences_a: MatchingPreferences,
    preferences_b: MatchingPreferences,
) -> str | None:
    """Return the shared event_id when both participants joined the same event."""
    if preferences_a.event_id is not None and preferences_a.event_id == preferences_b.event_id:
        return preferences_a.event_id
    return None


class MatchingEngine:
    """Evaluates preference compatibility against an injectable monotonic clock."""

    def __init__(
        self,
        config: MatchingConfig = DEFAULT_MATCHING_CONFIG,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._clock = clock

    def evaluate(
        self,
        preferences_a: MatchingPreferences,
        preferences_b: MatchingPreferences,
        queued_at_a: float,
        queued_at_b: float,
    ) -> MatchDecision | None:
        now = self._clock()
        longest_wait = max(
            0.0,
            now - queued_at_a,
            now - queued_at_b,
        )
        score = score_preferences(preferences_a, preferences_b)
        conflict = has_language_conflict(preferences_a, preferences_b)

        if longest_wait < self.config.strict_window_seconds:
            stage: RelaxationStage = "strict"
            eligible = not conflict and score >= self.config.strict_minimum_score
        elif longest_wait < self.config.relaxed_window_seconds:
            stage = "relaxed"
            eligible = not conflict and score >= self.config.relaxed_minimum_score
        else:
            stage = "fallback"
            eligible = True

        if not eligible:
            return None

        return MatchDecision(
            score=score,
            shared_interests=shared_interests(preferences_a, preferences_b),
            quality=match_quality(score),
            relaxation_stage=stage,
            language_conflict=conflict,
        )
