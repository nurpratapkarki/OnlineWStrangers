import json
import stat
import sqlite3
from datetime import datetime, timezone

import pytest

from app.moderation import ModerationStore
from app.moderation.evidence import (
    EvidenceKeyError,
    decrypt_reported_ip,
    export_preserved_report,
    validate_evidence_key,
)


def _record_threat_report(store):
    return store.record_report(
        "evidence-conversation",
        "threats",
        "192.0.2.1",
        "evidence-reporter-device-0001",
        "198.51.100.15",
        "evidence-reported-device-0001",
        [
            {"sender": "reporter", "text": "Please stop."},
            {"sender": "reported", "text": "I will find you."},
        ],
        reported_raw_ip="198.51.100.15",
    )


def test_urgent_report_encrypts_raw_ip_and_retention_expires_snapshot_then_evidence(
    tmp_path,
):
    now = [1_800_000_000.0]
    store = ModerationStore(tmp_path / "moderation.sqlite3", clock=lambda: now[0])
    report_id = _record_threat_report(store)

    with sqlite3.connect(store.path) as db:
        snapshot, ciphertext = db.execute(
            """SELECT snapshot_json, evidence_ciphertext
            FROM moderation_reports WHERE report_id = ?""",
            (report_id,),
        ).fetchone()
    assert "198.51.100.15" not in ciphertext
    assert json.loads(snapshot)[1]["text"] == "I will find you."
    assert decrypt_reported_ip(ciphertext) == {
        "reported_ip": "198.51.100.15",
        "captured_at": datetime.fromtimestamp(now[0], timezone.utc)
        .isoformat()
        .replace("+00:00", "Z"),
    }

    now[0] += 15 * 24 * 60 * 60
    removed = store.cleanup_expired_data()
    assert removed["report_snapshots"] == 1
    assert removed["report_evidence"] == 0
    with sqlite3.connect(store.path) as db:
        assert db.execute(
            """SELECT snapshot_json, evidence_ciphertext
            FROM moderation_reports WHERE report_id = ?""",
            (report_id,),
        ).fetchone() == ("null", ciphertext)

    now[0] += 46 * 24 * 60 * 60
    removed = store.cleanup_expired_data()
    assert removed["report_evidence"] == 1
    with sqlite3.connect(store.path) as db:
        assert db.execute(
            "SELECT evidence_ciphertext FROM moderation_reports WHERE report_id = ?",
            (report_id,),
        ).fetchone() == (None,)


def test_preserved_report_can_be_exported_with_decrypted_ip_and_utc_times(tmp_path):
    now = [1_800_000_000.0]
    database = tmp_path / "moderation.sqlite3"
    store = ModerationStore(database, clock=lambda: now[0])
    report_id = _record_threat_report(store)
    output = tmp_path / "evidence.txt"
    with pytest.raises(ValueError, match="preserved"):
        export_preserved_report(database, report_id, output)

    with sqlite3.connect(database) as db:
        db.execute(
            "UPDATE moderation_reports SET preserved_at = ? WHERE report_id = ?",
            (now[0], report_id),
        )

    report_time = datetime.fromtimestamp(now[0], timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )
    now[0] += 61 * 24 * 60 * 60
    store.cleanup_expired_data()
    with sqlite3.connect(database) as db:
        snapshot, ciphertext = db.execute(
            """SELECT snapshot_json, evidence_ciphertext
            FROM moderation_reports WHERE report_id = ?""",
            (report_id,),
        ).fetchone()
    assert snapshot != "null"
    assert ciphertext is not None

    export_preserved_report(database, report_id, output)
    exported = output.read_text(encoding="utf-8")
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert f"Report ID: {report_id}" in exported
    assert "Category: threats" in exported
    assert f"Reported at (UTC): {report_time}" in exported
    assert "Reporter: Please stop." in exported
    assert "Reported: I will find you." in exported
    assert "Reported user's IP: 198.51.100.15" in exported
    assert f"IP captured at (UTC): {report_time}" in exported


def test_evidence_key_is_required_and_validated(monkeypatch):
    monkeypatch.delenv("EVIDENCE_KEY")
    with pytest.raises(EvidenceKeyError, match="EVIDENCE_KEY"):
        validate_evidence_key()


def test_non_urgent_report_does_not_store_raw_ip_evidence(tmp_path):
    store = ModerationStore(tmp_path / "moderation.sqlite3")
    report_id = store.record_report(
        "normal-conversation",
        "spam",
        "192.0.2.1",
        "normal-reporter-device-0001",
        "198.51.100.15",
        "normal-reported-device-0001",
        [],
        reported_raw_ip="198.51.100.15",
    )

    with sqlite3.connect(store.path) as db:
        assert db.execute(
            "SELECT evidence_ciphertext FROM moderation_reports WHERE report_id = ?",
            (report_id,),
        ).fetchone() == (None,)
