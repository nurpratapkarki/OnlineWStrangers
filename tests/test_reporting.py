import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import main
from app.matchmaker import Matchmaker
from app.moderation import ModerationConfig, ModerationStore
from app.moderation.ip import device_key, ip_key


@pytest.fixture
def report_client(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "matchmaker", Matchmaker())
    monkeypatch.setattr(
        main,
        "moderation_store",
        ModerationStore(
            tmp_path / "moderation.sqlite3",
            config=ModerationConfig(message_burst_limit=100, messages_per_minute=100),
        ),
    )
    monkeypatch.setattr(main, "connections_by_ip", {})
    monkeypatch.setattr(main, "identities_by_ws", {})
    network_counter = iter(range(1, 1000))
    monkeypatch.setattr(
        main, "ip_key", lambda _ip: f"{next(network_counter):064x}"
    )
    with TestClient(main.app, client=("127.0.0.1", 50000)) as test_client:
        yield test_client


@pytest.fixture
def ws_stack():
    import contextlib

    with contextlib.ExitStack() as stack:
        yield stack


def _report(
    store,
    reporter_device,
    reported_device="target-device-identifier-0001",
    conversation_id="conversation-1",
    category="spam",
):
    return store.record_report(
        conversation_id,
        category,
        "192.0.2.1",
        reporter_device,
        "192.0.2.2",
        reported_device,
        [],
        reported_raw_ip="192.0.2.2",
    )


def test_reports_dedupe_per_device_pair_and_escalate_distinct_trusted_reporters(tmp_path):
    store = ModerationStore(tmp_path / "moderation.sqlite3")

    first = _report(store, "reporter-device-identifier-0001")
    assert first is not None
    assert _report(store, "reporter-device-identifier-0001") is None

    _report(store, "reporter-device-identifier-0002", conversation_id="conversation-2")
    _report(store, "reporter-device-identifier-0003", conversation_id="conversation-3")

    with sqlite3.connect(store.path) as db:
        rows = db.execute(
            """SELECT status, priority, low_trust FROM moderation_reports
            ORDER BY created_at"""
        ).fetchall()
    assert rows == [
        ("needs_review", "high", 0),
        ("needs_review", "high", 0),
        ("needs_review", "high", 0),
    ]


def test_urgent_reports_are_reviewed_and_banned_or_high_volume_reporters_are_low_trust(tmp_path):
    store = ModerationStore(tmp_path / "moderation.sqlite3")

    urgent_id = _report(
        store,
        "urgent-reporter-device-0001",
        reported_device="urgent-target-device-0001",
        category="minor_safety",
    )
    store.manual_ban("192.0.2.3", "test ban")
    banned_id = store.record_report(
        "banned-conversation",
        "other",
        "192.0.2.3",
        "banned-reporter-device-0001",
        "192.0.2.2",
        "banned-target-device-0001",
        [],
    )

    for index in range(5):
        _report(
            store,
            "high-volume-reporter-device-0001",
            reported_device=f"high-volume-target-device-{index:04d}",
            conversation_id=f"high-volume-conversation-{index}",
        )
    sixth_id = _report(
        store,
        "high-volume-reporter-device-0001",
        reported_device="high-volume-target-device-0005",
        conversation_id="high-volume-conversation-5",
    )

    with sqlite3.connect(store.path) as db:
        rows = db.execute(
            """SELECT report_id, category, low_trust, status, priority
            FROM moderation_reports WHERE report_id IN (?, ?, ?)""",
            (urgent_id, banned_id, sixth_id),
        ).fetchall()

    assert (urgent_id, "minor_safety", 0, "needs_review", "high") in rows
    assert (banned_id, "other", 1, "open", "normal") in rows
    assert (sixth_id, "spam", 1, "open", "normal") in rows


def test_websocket_report_uses_matchmaker_partner_identity_and_recent_transcript(
    report_client, ws_stack
):
    reporter_device = "reporter-device-identifier-0001"
    reported_device = "reported-device-identifier-0001"
    reporter = ws_stack.enter_context(
        report_client.websocket_connect(f"/ws?device={reporter_device}")
    )
    reporter.send_json(
        {
            "type": "prefs",
            "interests": ["cricket"],
            "mood": "casual",
            "language": "english",
        }
    )
    assert reporter.receive_json()["event"] == "waiting"
    reported = ws_stack.enter_context(
        report_client.websocket_connect(f"/ws?device={reported_device}")
    )
    reported.send_json(
        {
            "type": "prefs",
            "interests": ["cricket"],
            "mood": "casual",
            "language": "english",
        }
    )
    assert reported.receive_json()["event"] == "connected"
    assert reporter.receive_json()["event"] == "connected"

    for index in range(11):
        reporter.send_json({"type": "msg", "text": f"reporter-{index}"})
        assert reported.receive_json()["text"] == f"reporter-{index}"
        reported.send_json({"type": "msg", "text": f"reported-{index}"})
        assert reporter.receive_json()["text"] == f"reported-{index}"

    reporter.send_json(
        {
            "type": "report",
            "category": "harassment",
            "reported_device_id": "forged-device-id-0000000000",
        }
    )
    confirmation = reporter.receive_json()
    assert confirmation["event"] == "report_received"
    assert "reporter" not in confirmation["text"].lower()
    reported.send_json({"type": "msg", "text": "still private"})
    assert reporter.receive_json()["text"] == "still private"

    with sqlite3.connect(main.moderation_store.path) as db:
        report_id, category, snapshot_json = db.execute(
            "SELECT report_id, category, snapshot_json FROM moderation_reports"
        ).fetchone()
        identities = db.execute(
            """SELECT role, identity_kind, ip FROM moderation_report_identities
            WHERE report_id = ? ORDER BY role, identity_kind""",
            (report_id,),
        ).fetchall()

    assert category == "harassment"
    snapshot = json.loads(snapshot_json)
    assert len(snapshot) == 20
    assert snapshot[0] == {"sender": "reporter", "text": "reporter-1"}
    assert snapshot[-1] == {"sender": "reported", "text": "reported-10"}
    assert identities == [
        ("reported", "device", device_key(reported_device)),
        ("reported", "network", ip_key("127.0.0.1")),
        ("reporter", "device", device_key(reporter_device)),
        ("reporter", "network", ip_key("127.0.0.1")),
    ]


def test_banned_reporter_can_still_submit_report_as_low_trust(report_client, ws_stack):
    reporter, _ = pair_with_device_ids(report_client, ws_stack)
    main.moderation_store.manual_ban("127.0.0.1", "test ban")

    reporter.send_json({"type": "report", "category": "other"})
    assert reporter.receive_json()["event"] == "report_received"

    with sqlite3.connect(main.moderation_store.path) as db:
        assert db.execute("SELECT low_trust FROM moderation_reports").fetchone() == (1,)


def pair_with_device_ids(client, stack):
    reporter = stack.enter_context(
        client.websocket_connect("/ws?device=reporter-device-identifier-1234")
    )
    reporter.send_json(
        {
            "type": "prefs",
            "interests": ["cricket"],
            "mood": "casual",
            "language": "english",
        }
    )
    assert reporter.receive_json()["event"] == "waiting"
    reported = stack.enter_context(
        client.websocket_connect("/ws?device=reported-device-identifier-1234")
    )
    reported.send_json(
        {
            "type": "prefs",
            "interests": ["cricket"],
            "mood": "casual",
            "language": "english",
        }
    )
    assert reported.receive_json()["event"] == "connected"
    assert reporter.receive_json()["event"] == "connected"
    return reporter, reported
