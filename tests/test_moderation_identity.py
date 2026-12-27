import sqlite3
import uuid

from app.moderation import ModerationStore
from app.moderation.ip import device_key, ip_key


def test_schema_v3_adds_identity_columns_without_losing_existing_rows(tmp_path):
    database = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(database) as db:
        db.executescript(
            """
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at REAL NOT NULL);
            INSERT INTO schema_migrations VALUES (1, 1.0), (2, 2.0);
            CREATE TABLE moderation_bans (
                id INTEGER PRIMARY KEY, ip TEXT NOT NULL, starts_at REAL NOT NULL,
                ends_at REAL, reason TEXT NOT NULL, source TEXT NOT NULL,
                created_at REAL NOT NULL, revoked_at REAL, expired_logged_at REAL
            );
            INSERT INTO moderation_bans
                (id, ip, starts_at, ends_at, reason, source, created_at)
                VALUES (1, 'a' || printf('%063d', 0), 1.0, NULL, 'legacy', 'manual', 1.0);
            CREATE TABLE moderation_violations (
                id INTEGER PRIMARY KEY, ip TEXT NOT NULL, event_type TEXT NOT NULL,
                reason TEXT NOT NULL, occurred_at REAL NOT NULL
            );
            INSERT INTO moderation_violations VALUES (1, 'b', 'legacy', 'legacy', 1.0);
            CREATE TABLE moderation_audit_events (
                event_id TEXT PRIMARY KEY, ip TEXT NOT NULL, event_type TEXT NOT NULL,
                reason TEXT NOT NULL, occurred_at REAL NOT NULL, duration REAL,
                source TEXT NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}'
            );
            INSERT INTO moderation_audit_events
                (event_id, ip, event_type, reason, occurred_at, source)
                VALUES ('legacy-event', 'c', 'legacy', 'legacy', 1.0, 'manual');
            """
        )

    ModerationStore(database)

    with sqlite3.connect(database) as db:
        assert db.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall() == [
            (1,),
            (2,),
            (3,),
            (4,),
            (5,),
            (6,),
            (7,),
        ]
        assert db.execute(
            "SELECT id, reason, identity_kind, incident_id FROM moderation_bans"
        ).fetchall() == [(1, "legacy", "network", None)]
        assert db.execute(
            "SELECT id, reason, identity_kind, incident_id FROM moderation_violations"
        ).fetchall() == [(1, "legacy", "network", None)]
        assert db.execute(
            "SELECT event_id, reason, identity_kind, incident_id FROM moderation_audit_events"
        ).fetchall() == [("legacy-event", "legacy", "network", None)]


def test_violation_identity_rows_share_incident_id_and_preserve_hash_passthrough(tmp_path):
    store = ModerationStore(tmp_path / "moderation.sqlite3")
    network_hash = ip_key("192.0.2.10")
    device_hash = device_key("device-identifier-123")

    store.record_violation_detail("192.0.2.10", device_id="device-identifier-123")
    store.record_violation_detail("192.0.2.10", device_id="device-identifier-123")

    with sqlite3.connect(store.path) as db:
        db.row_factory = sqlite3.Row
        violations = db.execute(
            """SELECT ip, identity_kind, incident_id FROM moderation_violations
            ORDER BY id"""
        ).fetchall()
        bans = db.execute(
            """SELECT ip, identity_kind, incident_id FROM moderation_bans
            ORDER BY id"""
        ).fetchall()
        audits = db.execute(
            """SELECT ip, identity_kind, incident_id FROM moderation_audit_events
            WHERE incident_id IS NOT NULL"""
        ).fetchall()

    assert [(row["ip"], row["identity_kind"]) for row in violations] == [
        (network_hash, "network"),
        (device_hash, "device"),
        (network_hash, "network"),
        (device_hash, "device"),
    ]
    for pair in (violations[:2], violations[2:]):
        assert pair[0]["incident_id"] == pair[1]["incident_id"]
        assert len(pair[0]["incident_id"]) == 32
        assert uuid.UUID(hex=pair[0]["incident_id"]).hex == pair[0]["incident_id"]

    assert [(row["ip"], row["identity_kind"]) for row in bans] == [
        (network_hash, "network"),
        (device_hash, "device"),
    ]
    assert bans[0]["incident_id"] == bans[1]["incident_id"] == violations[2]["incident_id"]
    assert {row["identity_kind"] for row in audits} == {"network", "device"}
    assert {row["incident_id"] for row in audits} == {
        violations[0]["incident_id"],
        violations[2]["incident_id"],
    }

    passthrough = "a" * 64
    store.manual_ban(passthrough, "hash passthrough")
    with sqlite3.connect(store.path) as db:
        assert db.execute(
            "SELECT ip, identity_kind FROM moderation_bans WHERE reason = 'hash passthrough'"
        ).fetchone() == (passthrough, "network")
