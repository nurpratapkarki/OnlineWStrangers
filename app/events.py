"""Config-driven scheduled topic event nights."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.matching import INTERESTS, LANGUAGES, MOODS

logger = logging.getLogger(__name__)

_DAY_TO_INDEX = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}
_INTEREST_SET = frozenset(INTERESTS)
_MOOD_SET = frozenset(MOODS)
_LANGUAGE_SET = frozenset(LANGUAGES)


@dataclass(frozen=True, slots=True)
class EventPreset:
    interests: tuple[str, ...] = ()
    mood: str = "any"
    language: str = "any"

    def to_dict(self) -> dict[str, Any]:
        return {
            "interests": list(self.interests),
            "mood": self.mood,
            "language": self.language,
        }


@dataclass(frozen=True, slots=True)
class EventDefinition:
    event_id: str
    title: str
    description: str
    days: tuple[int, ...]
    start_hour: int
    start_minute: int
    duration_minutes: int
    preset: EventPreset


DEFAULT_EVENTS: tuple[EventDefinition, ...] = (
    EventDefinition(
        event_id="cricket-night",
        title="Cricket Match Night",
        description="Live match reactions, hot takes, and cricket banter.",
        days=(4, 5, 6),  # Fri, Sat, Sun
        start_hour=19,
        start_minute=30,
        duration_minutes=180,
        preset=EventPreset(interests=("cricket",), mood="casual", language="any"),
    ),
    EventDefinition(
        event_id="coding-tech-hour",
        title="Coding & Tech Hour",
        description="Side projects, debugging rants, AI, and tech talk.",
        days=(1, 3, 5),  # Tue, Thu, Sat
        start_hour=20,
        start_minute=0,
        duration_minutes=120,
        preset=EventPreset(interests=("coding", "tech"), mood="casual", language="english"),
    ),
    EventDefinition(
        event_id="speed-chat-rush",
        title="Speed Chat Rush",
        description="Rapid 3-minute rounds — tap Keep chatting only if you click.",
        days=(2, 4, 6),  # Wed, Fri, Sun
        start_hour=20,
        start_minute=30,
        duration_minutes=90,
        preset=EventPreset(interests=(), mood="speed_chat", language="any"),
    ),
    EventDefinition(
        event_id="game-night",
        title="Trivia & Game Night",
        description="Would You Rather and 5-round Quick Trivia with strangers.",
        days=(4, 5),  # Fri, Sat
        start_hour=21,
        start_minute=0,
        duration_minutes=150,
        preset=EventPreset(interests=("gaming", "memes"), mood="play_a_game", language="any"),
    ),
    EventDefinition(
        event_id="late-night-vent",
        title="Late-Night Vent",
        description="Unwind after a long day, share what is on your mind, or listen.",
        days=(0, 1, 2, 3, 4, 5, 6),  # Daily
        start_hour=22,
        start_minute=0,
        duration_minutes=180,
        preset=EventPreset(interests=("music",), mood="vent", language="any"),
    ),
)


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_event(item: Mapping[str, Any]) -> EventDefinition:
    event_id = str(item["id"]).strip()
    title = str(item["title"]).strip()
    description = str(item.get("description", "")).strip()
    if not event_id or not title:
        raise ValueError("event id and title are required")

    raw_days = item.get("days", ())
    days: list[int] = []
    for day in raw_days:
        if isinstance(day, str) and day.strip().lower()[:3] in _DAY_TO_INDEX:
            idx = _DAY_TO_INDEX[day.strip().lower()[:3]]
        elif isinstance(day, int) and not isinstance(day, bool) and 0 <= day <= 6:
            idx = day
        else:
            raise ValueError(f"invalid weekday: {day!r}")
        if idx not in days:
            days.append(idx)
    if not days:
        raise ValueError(f"event {event_id!r} must include at least one weekday")

    start_raw = str(item["start_time"]).strip()
    hour_str, minute_str = start_raw.split(":", 1)
    start_hour = int(hour_str)
    start_minute = int(minute_str)
    if not (0 <= start_hour <= 23 and 0 <= start_minute <= 59):
        raise ValueError(f"invalid start_time: {start_raw!r}")

    duration_minutes = int(item["duration_minutes"])
    if duration_minutes <= 0 or duration_minutes > 24 * 60:
        raise ValueError(f"invalid duration_minutes: {duration_minutes!r}")

    preset_raw = item.get("preset", {})
    if not isinstance(preset_raw, Mapping):
        preset_raw = {}
    interests = tuple(
        i
        for i in preset_raw.get("interests", ())
        if isinstance(i, str) and i in _INTEREST_SET
    )[:5]
    mood = preset_raw.get("mood", "any")
    if not isinstance(mood, str) or mood not in _MOOD_SET:
        mood = "any"
    language = preset_raw.get("language", "any")
    if not isinstance(language, str) or language not in _LANGUAGE_SET:
        language = "any"

    return EventDefinition(
        event_id=event_id,
        title=title,
        description=description,
        days=tuple(sorted(days)),
        start_hour=start_hour,
        start_minute=start_minute,
        duration_minutes=duration_minutes,
        preset=EventPreset(interests=interests, mood=mood, language=language),
    )


class EventSchedule:
    """Computes live and upcoming scheduled topic event windows."""

    def __init__(
        self,
        events: tuple[EventDefinition, ...] = DEFAULT_EVENTS,
        *,
        timezone_name: str = "Asia/Kathmandu",
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.events = events
        self.timezone_name = timezone_name
        self._tz = ZoneInfo(timezone_name)
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._by_id = {event.event_id: event for event in events}

    @classmethod
    def from_environment(
        cls,
        env: Mapping[str, str],
        *,
        now_fn: Callable[[], datetime] | None = None,
    ) -> EventSchedule:
        path_raw = env.get("ONLINEWSTRANGERS_EVENTS_FILE", "").strip()
        if not path_raw:
            return cls(now_fn=now_fn)
        try:
            payload = json.loads(Path(path_raw).read_text(encoding="utf-8"))
            timezone_name = str(payload.get("timezone", "Asia/Kathmandu"))
            parsed = tuple(_parse_event(item) for item in payload.get("events", ()))
            return cls(parsed or DEFAULT_EVENTS, timezone_name=timezone_name, now_fn=now_fn)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to load ONLINEWSTRANGERS_EVENTS_FILE; using defaults")
            return cls(now_fn=now_fn)

    def event_ids(self) -> frozenset[str]:
        return frozenset(self._by_id)

    def get_event(self, event_id: str) -> EventDefinition | None:
        return self._by_id.get(event_id)

    def _next_window(
        self,
        event: EventDefinition,
        now_local: datetime,
        horizon: timedelta,
    ) -> tuple[str, datetime, datetime] | None:
        today = now_local.date()
        duration = timedelta(minutes=event.duration_minutes)

        # Check yesterday through +7 days to cover midnight-crossing live events.
        earliest_upcoming: tuple[datetime, datetime] | None = None
        for offset in range(-1, 8):
            day = today + timedelta(days=offset)
            if day.weekday() not in event.days:
                continue
            start_local = datetime(
                day.year,
                day.month,
                day.day,
                event.start_hour,
                event.start_minute,
                tzinfo=self._tz,
            )
            end_local = start_local + duration
            if start_local <= now_local < end_local:
                return ("live", start_local, end_local)
            if now_local < start_local <= now_local + horizon:
                if earliest_upcoming is None or start_local < earliest_upcoming[0]:
                    earliest_upcoming = (start_local, end_local)

        if earliest_upcoming is not None:
            return ("upcoming", earliest_upcoming[0], earliest_upcoming[1])
        return None

    def list_events(
        self,
        counts: Mapping[str, Mapping[str, int]] | None = None,
        *,
        horizon_hours: int = 168,
    ) -> dict[str, Any]:
        now_utc = self._now_fn().astimezone(UTC)
        now_local = now_utc.astimezone(self._tz)
        horizon = timedelta(hours=max(1, horizon_hours))
        counts_map = counts or {}

        live: list[dict[str, Any]] = []
        upcoming: list[dict[str, Any]] = []

        for event in self.events:
            window = self._next_window(event, now_local, horizon)
            if window is None:
                continue
            status, start_local, end_local = window
            event_count = counts_map.get(event.event_id, {})
            waiting = int(event_count.get("waiting", 0))
            chatting = int(event_count.get("chatting", 0))
            active = int(event_count.get("active", waiting + chatting))

            entry: dict[str, Any] = {
                "id": event.event_id,
                "title": event.title,
                "description": event.description,
                "status": status,
                "starts_at": _utc_iso(start_local),
                "ends_at": _utc_iso(end_local),
                "duration_minutes": event.duration_minutes,
                "preset": event.preset.to_dict(),
                "waiting": waiting,
                "chatting": chatting,
                "active": active,
            }
            if status == "live":
                entry["remaining_seconds"] = max(1, int((end_local - now_local).total_seconds()))
                live.append(entry)
            else:
                entry["starts_in_seconds"] = max(1, int((start_local - now_local).total_seconds()))
                upcoming.append(entry)

        live.sort(key=lambda item: (-item["active"], item["title"]))
        upcoming.sort(key=lambda item: (item["starts_in_seconds"], item["title"]))

        return {
            "server_time": _utc_iso(now_utc),
            "timezone": self.timezone_name,
            "live": live,
            "upcoming": upcoming,
        }
