import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.events import DEFAULT_EVENTS, EventSchedule


def test_event_schedule_marks_live_and_midnight_crossing_events():
    npt = ZoneInfo("Asia/Kathmandu")

    # Saturday 20:00 NPT -> cricket-night (19:30-22:30) and coding-tech-hour (20:00-22:00) are live.
    sat_evening = datetime(2026, 12, 26, 20, 0, tzinfo=npt).astimezone(UTC)
    schedule = EventSchedule(
        DEFAULT_EVENTS,
        timezone_name="Asia/Kathmandu",
        now_fn=lambda: sat_evening,
    )
    data = schedule.list_events(
        counts={
            "cricket-night": {"waiting": 2, "chatting": 4, "active": 6},
            "coding-tech-hour": {"waiting": 1, "chatting": 2, "active": 3},
        }
    )

    live_ids = [item["id"] for item in data["live"]]
    assert live_ids == ["cricket-night", "coding-tech-hour"]
    assert data["live"][0]["waiting"] == 2
    assert data["live"][0]["chatting"] == 4
    assert data["live"][0]["active"] == 6
    assert data["live"][0]["remaining_seconds"] == 150 * 60

    # Sunday 00:30 NPT -> daily late-night-vent (started Sat 22:00 for 180m -> Sun 01:00) is live!
    after_midnight = datetime(2026, 12, 27, 0, 30, tzinfo=npt).astimezone(UTC)
    late_schedule = EventSchedule(
        DEFAULT_EVENTS,
        timezone_name="Asia/Kathmandu",
        now_fn=lambda: after_midnight,
    )
    late_data = late_schedule.list_events()
    assert [item["id"] for item in late_data["live"]] == ["late-night-vent"]
    assert late_data["live"][0]["remaining_seconds"] == 30 * 60


def test_event_schedule_upcoming_sorted_chronologically():
    npt = ZoneInfo("Asia/Kathmandu")
    # Monday 12:00 NPT -> no events live; late-night-vent at 22:00 is first upcoming.
    monday_noon = datetime(2026, 12, 28, 12, 0, tzinfo=npt).astimezone(UTC)
    schedule = EventSchedule(
        DEFAULT_EVENTS,
        timezone_name="Asia/Kathmandu",
        now_fn=lambda: monday_noon,
    )
    data = schedule.list_events()

    assert data["live"] == []
    assert len(data["upcoming"]) == len(DEFAULT_EVENTS)
    assert data["upcoming"][0]["id"] == "late-night-vent"
    assert data["upcoming"][0]["starts_in_seconds"] == 10 * 3600
    starts = [item["starts_in_seconds"] for item in data["upcoming"]]
    assert starts == sorted(starts)


def test_event_schedule_loads_custom_json_file_and_falls_back_on_error(tmp_path):
    custom_file = tmp_path / "events.json"
    custom_file.write_text(
        json.dumps(
            {
                "timezone": "UTC",
                "events": [
                    {
                        "id": "exam-prep",
                        "title": "Exam Prep Sprint",
                        "description": "Pomodoro and study chat.",
                        "days": ["mon", "wed"],
                        "start_time": "18:00",
                        "duration_minutes": 90,
                        "preset": {
                            "interests": ["study", "invalid-interest"],
                            "mood": "study_buddy",
                            "language": "english",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    now = datetime(2026, 12, 28, 18, 30, tzinfo=UTC)  # Monday
    schedule = EventSchedule.from_environment(
        {"ONLINEWSTRANGERS_EVENTS_FILE": str(custom_file)},
        now_fn=lambda: now,
    )
    assert schedule.event_ids() == frozenset({"exam-prep"})
    data = schedule.list_events()
    assert len(data["live"]) == 1
    assert data["live"][0]["preset"] == {
        "interests": ["study"],
        "mood": "study_buddy",
        "language": "english",
    }

    # Missing file falls back safely to defaults.
    fallback = EventSchedule.from_environment(
        {"ONLINEWSTRANGERS_EVENTS_FILE": str(tmp_path / "missing.json")}
    )
    assert "cricket-night" in fallback.event_ids()
