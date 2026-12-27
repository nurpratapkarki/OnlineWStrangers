"""Focused tests for the production moderation policy and SQLite repository."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.moderation import (
    MessageFilter,
    ModerationConfig,
    ModerationEngine,
    ModerationStorageError,
    ModerationStore,
    canonicalize_ip,
    resolve_client_ip,
)
from app.moderation.ip import ip_key


class FakeClock:
    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_filter_handles_evasion_without_matching_normal_words():
    message_filter = MessageFilter(("fuck",), ("asshole", "go die", "fuck"))

    assert not message_filter.evaluate("Hello, how are you?").blocked
    assert message_filter.evaluate("A.S.S.H.O.L.E!").blocked
    assert message_filter.evaluate("g o -- d.i.e").blocked
    assert message_filter.evaluate("ａｓｓｈｏｌｅ").blocked  # NFKC
    homograph = message_filter.evaluate("аsshole")  # Cyrillic a
    assert homograph.blocked and homograph.obfuscated and homograph.mixed_script
    assert message_filter.evaluate("fuuuuuck").blocked
    assert not message_filter.evaluate("The class is full of shiitake.").blocked


def test_blocked_terms_take_precedence_and_nepali_boundaries_are_preserved():
    message_filter = MessageFilter(("rude",), ("rude", "नमस्ते"))
    assert message_filter.evaluate("rude").blocked
    assert message_filter.evaluate("नमस्ते!").blocked
    assert not MessageFilter((), ("क",)).evaluate("क्").blocked


def test_ip_canonicalization_and_forwarded_header_trust_boundaries():
    assert canonicalize_ip("::ffff:192.0.2.4") == "192.0.2.4"
    assert canonicalize_ip("2001:0db8::1") == "2001:db8::1"
    assert resolve_client_ip("198.51.100.9", {"x-forwarded-for": "203.0.113.8"}) == "198.51.100.9"
    assert (
        resolve_client_ip(
            "10.0.0.4",
            {"X-Forwarded-For": "203.0.113.8, 10.0.0.5"},
            ("10.0.0.0/8",),
        )
        == "203.0.113.8"
    )
    with pytest.raises(ValueError):
        resolve_client_ip("10.0.0.4", {"x-forwarded-for": "not-an-ip"}, ("10.0.0.0/8",))


def test_duplicate_rate_limit_and_cooldown_do_not_extend_when_hammered(tmp_path):
    clock = FakeClock()
    config = ModerationConfig(
        message_burst_limit=10,
        messages_per_minute=100,
        duplicate_limit=2,
        duplicate_window=20,
        cooldown_after_rejections=2,
        cooldown_duration=30,
    )
    store = ModerationStore(tmp_path / "moderation.sqlite3", clock=clock, config=config)

    assert store.check_message("192.0.2.1", "repeat").allowed
    assert store.check_message("192.0.2.1", "repeat").allowed
    duplicate = store.check_message("192.0.2.1", "repeat")
    assert not duplicate.allowed and duplicate.reason == "duplicate" and duplicate.retry_after == 20

    clock.now = 1_001
    cooldown = store.check_message("192.0.2.1", "repeat")
    assert not cooldown.allowed and cooldown.cooldown and cooldown.retry_after == 30
    clock.now = 1_002
    still_cooling_down = store.check_message("192.0.2.1", "different")
    assert not still_cooling_down.allowed and still_cooling_down.retry_after == 29


def test_bans_are_rolling_manual_and_never_shortened(tmp_path):
    clock = FakeClock()
    config = ModerationConfig(
        violation_window=10,
        ban_escalation=((2, 10), (3, 20)),
        extended_ban_duration=40,
    )
    store = ModerationStore(tmp_path / "moderation.sqlite3", clock=clock, config=config)
    ip = "2001:db8::8"

    assert store.record_violation(ip) == (1, None)
    assert store.record_violation(ip) == (2, 1_010)
    clock.now = 1_011
    # Events outside the rolling window decay rather than becoming lifetime debt.
    assert store.record_violation(ip) == (1, None)

    long_ban = store.manual_ban(ip, "operator action", duration=100)
    assert long_ban == 1_111
    # A new automatic violation cannot overwrite a longer active manual ban.
    assert store.record_violation(ip)[1] == 1_111
    assert store.active_ban_until(ip) == 1_111
    store.manual_unban(ip, "appeal accepted")
    assert store.active_ban_until(ip) is None
    assert store.manual_ban(ip, "permanent operator action") == float("inf")
    store.manual_unban(ip)
    assert store.active_ban_until(ip) is None


def test_expired_ban_and_audit_log_are_persisted_without_message_text(tmp_path):
    clock = FakeClock()
    path = tmp_path / "moderation.sqlite3"
    store = ModerationStore(path, clock=clock)
    engine = ModerationEngine(store)
    ip = "192.0.2.10"

    decision = engine.evaluate_message(ip, "private text before asshole")
    assert decision.blocked and not decision.allowed
    store.manual_ban(ip, "short operator hold", duration=5)
    clock.now += 6
    assert store.active_ban_until(ip) is None

    with sqlite3.connect(path) as db:
        audit = db.execute(
            "SELECT event_type, reason, metadata_json FROM moderation_audit_events"
        ).fetchall()
        serialized = " ".join(" ".join(str(value) for value in row) for row in audit)
        assert "private text" not in serialized
        assert "ban_expired" in serialized
        event_type, fingerprint = db.execute(
            "SELECT event_type, fingerprint FROM message_events"
        ).fetchone()
        assert event_type == "content_rejected" and len(fingerprint) == 64


def test_schema_upgrade_preserves_legacy_tables_and_bans(tmp_path):
    path = tmp_path / "existing.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE message_events (ip TEXT NOT NULL, occurred_at REAL NOT NULL);
            CREATE TABLE ip_moderation (ip TEXT PRIMARY KEY, violations INTEGER NOT NULL, banned_until REAL NOT NULL);
            INSERT INTO ip_moderation VALUES ('192.0.2.66', 4, 2000);
            INSERT INTO ip_moderation VALUES ('2001:db8::1', 2, 1500);
            INSERT INTO ip_moderation VALUES ('2001:db8::2', 4, 3000);
            INSERT INTO message_events VALUES ('192.0.2.66', 1000);
        """)
    clock = FakeClock()
    store = ModerationStore(path, clock=clock)
    assert store.active_ban_until("192.0.2.66") == 2_000
    assert store.active_ban_until("2001:db8::3") == 3_000
    with sqlite3.connect(path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(message_events)")}
        assert {"ip", "occurred_at", "event_type", "fingerprint"} <= columns
        assert (
            db.execute(
                "SELECT violations FROM ip_moderation WHERE ip = ?",
                (ip_key("192.0.2.66"),),
            ).fetchone()[0]
            == 4
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM ip_moderation WHERE ip = ?",
                (ip_key("2001:db8::4"),),
            ).fetchone()[0]
            == 1
        )
        assert db.execute("SELECT ip FROM message_events").fetchone()[0] == ip_key("192.0.2.66")


def test_concurrent_connection_checks_are_transactional(tmp_path):
    config = ModerationConfig(connection_limit=50, busy_timeout_ms=5_000)
    store = ModerationStore(tmp_path / "concurrent.sqlite3", config=config)

    def check(_: int) -> bool:
        return store.check_connection("2001:db8::99").allowed

    with ThreadPoolExecutor(max_workers=8) as workers:
        outcomes = list(workers.map(check, range(16)))
    assert all(outcomes)
    with sqlite3.connect(store.path) as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM connection_events WHERE event_type = 'accepted'"
            ).fetchone()[0]
            == 16
        )


def test_rollback_and_retention_do_not_remove_an_active_ban(tmp_path, monkeypatch):
    clock = FakeClock()
    config = ModerationConfig(retention_seconds=10, cleanup_interval=10_000)
    store = ModerationStore(tmp_path / "rollback.sqlite3", clock=clock, config=config)

    def fail_audit(*_args, **_kwargs):
        raise sqlite3.OperationalError("injected failure")

    monkeypatch.setattr(store, "_audit", fail_audit)
    with pytest.raises(ModerationStorageError):
        store.record_violation("192.0.2.80")
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT COUNT(*) FROM moderation_violations").fetchone()[0] == 0

    monkeypatch.undo()
    store.manual_ban("192.0.2.80", "active", duration=100)
    assert store.check_message("192.0.2.80", "ordinary").allowed
    clock.now += 11
    deleted = store.cleanup_expired_data()
    assert deleted["message_events"] == 1
    assert store.active_ban_until("192.0.2.80") == 1_100


def test_concurrent_readonly_ban_checks_and_close(tmp_path):
    store = ModerationStore(tmp_path / "bans.sqlite3")
    store.manual_ban("192.0.2.42", "test", duration=600)

    def check(_: int) -> bool:
        return store.active_ban_until("192.0.2.42") is not None

    with ThreadPoolExecutor(max_workers=8) as workers:
        assert all(workers.map(check, range(24)))
    store.close()
