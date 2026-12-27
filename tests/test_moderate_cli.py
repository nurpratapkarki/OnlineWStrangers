import sqlite3

import pytest

from app.admin import moderate
from app.moderation import ModerationStore


def _create_report(database, *, conversation="cli-conversation"):
    store = ModerationStore(database)
    return store.record_report(
        conversation,
        "spam",
        "192.0.2.10",
        f"reporter-device-{conversation}-0001",
        "198.51.100.20",
        f"reported-device-{conversation}-0001",
        [
            {"sender": "reporter", "text": "Please review this."},
            {"sender": "reported", "text": "A suspicious link."},
        ],
    )


def test_read_only_commands_require_confirmation_and_show_report_details(
    monkeypatch, tmp_path, capsys
):
    database = tmp_path / "moderation.sqlite3"
    monkeypatch.setenv("ONLINEWSTRANGERS_MODERATION_DB", str(database))
    report_id = _create_report(database)
    answers = iter(("yes", "yes"))
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert moderate.main(["list-reports"]) == 0
    assert report_id in capsys.readouterr().out
    assert moderate.main(["show-report", report_id]) == 0
    output = capsys.readouterr().out
    assert "NETWORK #" in output
    assert "DEVICE #" in output
    assert "Reporter: Please review this." in output
    assert "Reported: A suspicious link." in output


def test_report_actions_require_confirmation_and_audit_manual_changes(
    monkeypatch, tmp_path, capsys
):
    database = tmp_path / "moderation.sqlite3"
    monkeypatch.setenv("ONLINEWSTRANGERS_MODERATION_DB", str(database))
    report_id = _create_report(database)
    answers = iter(("yes", "yes", "yes", "yes", "yes", "yes"))
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert (
        moderate.main(
            [
                "ban",
                report_id,
                "--identity",
                "both",
                "--duration",
                "14d",
                "--reason",
                "operator review",
            ]
        )
        == 0
    )
    assert (
        moderate.main(
            [
                "ban",
                report_id,
                "--identity",
                "both",
                "--duration",
                "10m",
                "--reason",
                "repeat review",
            ]
        )
        == 0
    )
    assert moderate.main(["unban", report_id, "--identity", "both"]) == 0
    assert moderate.main(["preserve", report_id]) == 0
    evidence_file = tmp_path / "report-evidence.txt"
    assert moderate.main(["export-evidence", report_id, "--output", str(evidence_file)]) == 0
    assert "A suspicious link." in evidence_file.read_text(encoding="utf-8")
    assert moderate.main(["dismiss", report_id]) == 0
    capsys.readouterr()

    with sqlite3.connect(database) as db:
        db.row_factory = sqlite3.Row
        ban_rows = db.execute(
            """SELECT identity_kind, ends_at, revoked_at, incident_id
            FROM moderation_bans ORDER BY identity_kind"""
        ).fetchall()
        assert [row["identity_kind"] for row in ban_rows] == ["device", "network"]
        assert abs(ban_rows[0]["ends_at"] - ban_rows[1]["ends_at"]) < 1
        assert ban_rows[0]["revoked_at"] is not None
        assert {row["incident_id"] for row in ban_rows} == {ban_rows[0]["incident_id"]}
        report_status, preserved_at = db.execute(
            "SELECT status, preserved_at FROM moderation_reports WHERE report_id = ?",
            (report_id,),
        ).fetchone()
        assert report_status == "dismissed"
        assert preserved_at is not None
        audit_sources = db.execute(
            """SELECT event_type, source FROM moderation_audit_events
            WHERE source = 'manual'"""
        ).fetchall()
        assert {row[0] for row in audit_sources} >= {
            "manual_ban",
            "manual_ban_unchanged",
            "manual_unban",
            "report_preserved",
            "report_dismissed",
        }


def test_declined_ban_does_not_change_moderation_database(monkeypatch, tmp_path, capsys):
    database = tmp_path / "moderation.sqlite3"
    monkeypatch.setenv("ONLINEWSTRANGERS_MODERATION_DB", str(database))
    report_id = _create_report(database)
    monkeypatch.setattr("builtins.input", lambda _prompt: "no")

    assert (
        moderate.main(
            [
                "ban",
                report_id,
                "--identity",
                "network",
                "--duration",
                "3d",
                "--reason",
                "not approved",
            ]
        )
        == 0
    )
    assert "cancelled" in capsys.readouterr().out.lower()
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT COUNT(*) FROM moderation_bans").fetchone()[0] == 0


@pytest.mark.parametrize(
    ("duration", "expected_seconds"),
    (
        ("10m", 600),
        ("3d", 3 * 24 * 60 * 60),
        ("14d", 14 * 24 * 60 * 60),
        ("permanent", None),
    ),
)
def test_cli_ban_maps_each_duration(monkeypatch, tmp_path, capsys, duration, expected_seconds):
    database = tmp_path / f"{duration}.sqlite3"
    monkeypatch.setenv("ONLINEWSTRANGERS_MODERATION_DB", str(database))
    report_id = _create_report(database, conversation=f"duration-{duration}")
    monkeypatch.setattr("builtins.input", lambda _prompt: "yes")

    assert (
        moderate.main(
            [
                "ban",
                report_id,
                "--identity",
                "device",
                "--duration",
                duration,
                "--reason",
                "duration mapping test",
            ]
        )
        == 0
    )
    capsys.readouterr()

    with sqlite3.connect(database) as db:
        starts_at, ends_at = db.execute("SELECT starts_at, ends_at FROM moderation_bans").fetchone()
    if expected_seconds is None:
        assert ends_at is None
    else:
        assert abs(ends_at - starts_at - expected_seconds) < 1
