"""Operator CLI for reviewing reports and applying moderation actions."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Sequence

from app.moderation import ModerationStore
from app.moderation.evidence import EvidenceKeyError, export_preserved_report
from app.moderation.store import ModerationStorageError


_REPORT_ID_RE = re.compile(r"[0-9a-f]{32}")
_DURATIONS = {"10m": 10 * 60, "3d": 3 * 24 * 60 * 60, "14d": 14 * 24 * 60 * 60}
_IDENTITY_KINDS = ("network", "device")


def _database_path() -> Path:
    return Path(os.environ.get("ONLINEWSTRANGERS_MODERATION_DB", "onlinewstrangers.sqlite3"))


@contextmanager
def _read_database() -> Iterator[sqlite3.Connection]:
    uri = f"{_database_path().resolve().as_uri()}?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


def _utc(timestamp: float | int | None) -> str:
    if timestamp is None:
        return "—"
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def _short_hash(value: str) -> str:
    return value[:8]


def _validate_report_id(parser: argparse.ArgumentParser, report_id: str) -> None:
    if _REPORT_ID_RE.fullmatch(report_id) is None:
        parser.error("report_id must be a 32-character lowercase hexadecimal ID")


def _confirm(action: str) -> bool:
    try:
        answer = input(f"Proceed with {action}? [y/N] ")
    except EOFError:
        print("Action cancelled.")
        return False
    if answer.strip().lower() not in {"y", "yes"}:
        print("Action cancelled.")
        return False
    return True


def _report_identities(report_id: str) -> dict[str, str]:
    with _read_database() as db:
        rows = db.execute(
            """SELECT identity_kind, ip
            FROM moderation_report_identities
            WHERE report_id = ? AND role = 'reported'""",
            (report_id,),
        ).fetchall()
    return {row["identity_kind"]: row["ip"] for row in rows}


def _list_reports() -> None:
    with _read_database() as db:
        rows = db.execute(
            """SELECT report_id, created_at, category, status, priority, low_trust
            FROM moderation_reports
            ORDER BY CASE status WHEN 'needs_review' THEN 0 ELSE 1 END,
                     CASE priority WHEN 'high' THEN 0 ELSE 1 END,
                     created_at ASC"""
        ).fetchall()
    if not rows:
        print("No reports.")
        return
    print("REPORT ID                         RECEIVED (UTC)         CATEGORY          STATUS       PRIORITY  LOW TRUST")
    for row in rows:
        print(
            f"{row['report_id']}  {_utc(row['created_at']):22} "
            f"{row['category']:17} {row['status']:12} "
            f"{row['priority']:9} {'yes' if row['low_trust'] else 'no'}"
        )


def _show_report(report_id: str) -> None:
    with _read_database() as db:
        report = db.execute(
            """SELECT report_id, created_at, category, snapshot_json, low_trust,
                      status, priority, preserved_at, snapshot_deleted_at
            FROM moderation_reports WHERE report_id = ?""",
            (report_id,),
        ).fetchone()
        if report is None:
            raise LookupError("Report not found.")
        identities = db.execute(
            """SELECT identity_kind, ip FROM moderation_report_identities
            WHERE report_id = ? AND role = 'reported' ORDER BY identity_kind""",
            (report_id,),
        ).fetchall()
        device_row = next(
            (row for row in identities if row["identity_kind"] == "device"), None
        )
        reporter_count = 0
        if device_row is not None:
            reporter_count = int(
                db.execute(
                    """SELECT COUNT(DISTINCT reporter.ip)
                    FROM moderation_reports AS r
                    JOIN moderation_report_identities AS reporter
                      ON reporter.report_id = r.report_id
                     AND reporter.role = 'reporter'
                     AND reporter.identity_kind = 'device'
                    JOIN moderation_report_identities AS reported
                      ON reported.report_id = r.report_id
                     AND reported.role = 'reported'
                     AND reported.identity_kind = 'device'
                    WHERE reported.ip = ? AND r.low_trust = 0 AND r.created_at > ?""",
                    (device_row["ip"], time.time() - 24 * 60 * 60),
                ).fetchone()[0]
            )
        target_hashes = [row["ip"] for row in identities]
        violations: list[sqlite3.Row] = []
        bans: list[sqlite3.Row] = []
        if target_hashes:
            placeholders = ",".join("?" for _ in target_hashes)
            violations = db.execute(
                f"""SELECT ip, identity_kind, incident_id, event_type, reason, occurred_at
                FROM moderation_violations WHERE ip IN ({placeholders})
                ORDER BY occurred_at DESC""",
                target_hashes,
            ).fetchall()
            bans = db.execute(
                f"""SELECT ip, identity_kind, incident_id, reason, source, starts_at,
                           ends_at, revoked_at
                FROM moderation_bans WHERE ip IN ({placeholders})
                ORDER BY starts_at DESC""",
                target_hashes,
            ).fetchall()

    print(f"Report ID: {report['report_id']}")
    print(f"Category: {report['category']}")
    print(f"Received (UTC): {_utc(report['created_at'])}")
    print(f"Status: {report['status']}  Priority: {report['priority']}")
    print(f"Low trust: {'yes' if report['low_trust'] else 'no'}")
    print(f"Distinct trusted reporters (24h): {reporter_count}")
    print("Reported identity:")
    for row in identities:
        print(f"  {row['identity_kind'].upper()} #{_short_hash(row['ip'])}")

    snapshot = json.loads(report["snapshot_json"]) if report["snapshot_json"] else None
    print("Conversation snapshot:")
    if isinstance(snapshot, list):
        messages = [
            item
            for item in snapshot
            if isinstance(item, dict)
            and item.get("sender") in {"reporter", "reported"}
            and isinstance(item.get("text"), str)
        ]
        if messages:
            for item in messages:
                print(f"  {item['sender'].title()}: {item['text']}")
        else:
            print("  No messages in snapshot.")
    else:
        print("  Snapshot expired or unavailable.")

    print("Violations:")
    _print_incidents(violations, is_ban=False)
    print("Bans:")
    _print_incidents(bans, is_ban=True)


def _print_incidents(rows: Sequence[sqlite3.Row], *, is_ban: bool) -> None:
    if not rows:
        print("  None.")
        return
    for row in rows:
        identity = f"{row['identity_kind'].upper()} #{_short_hash(row['ip'])}"
        incident_id = row["incident_id"] or "unlinked"
        if is_ban:
            details = (
                f"{row['reason']} ({row['source']}; started {_utc(row['starts_at'])}; "
                f"ends {_utc(row['ends_at'])}; revoked {_utc(row['revoked_at'])})"
            )
        else:
            details = (
                f"{row['event_type']}: {row['reason']} "
                f"({_utc(row['occurred_at'])})"
            )
        print(f"  Incident {incident_id}: {identity} — {details}")


def _selected_identities(report_id: str, selection: str) -> list[tuple[str, str]]:
    identities = _report_identities(report_id)
    if not identities:
        raise LookupError("Report not found.")
    kinds = _IDENTITY_KINDS if selection == "both" else (selection,)
    selected = [(kind, identities[kind]) for kind in kinds if kind in identities]
    if len(selected) != len(kinds):
        raise LookupError(f"Report does not contain the selected {selection} identity.")
    return selected


def _ban(report_id: str, identity: str, duration: str, reason: str) -> None:
    seconds = None if duration == "permanent" else _DURATIONS[duration]
    targets = _selected_identities(report_id, identity)
    incident_id = uuid.uuid4().hex
    store = ModerationStore(_database_path())
    for kind, identity_hash in targets:
        store.manual_ban(
            identity_hash,
            reason,
            duration=seconds,
            identity_kind=kind,
            incident_id=incident_id,
        )
        print(f"Applied {duration} {kind} ban for report {report_id}.")


def _unban(report_id: str, identity: str, reason: str) -> None:
    targets = _selected_identities(report_id, identity)
    store = ModerationStore(_database_path())
    for kind, identity_hash in targets:
        store.manual_unban(identity_hash, reason, identity_kind=kind)
        print(f"Revoked active {kind} bans for report {report_id}.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Review and manually manage OnlineWStrangers reports."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list-reports", help="List reports in review order.")

    show = commands.add_parser("show-report", help="Show a report and related history.")
    show.add_argument("report_id")

    ban = commands.add_parser("ban", help="Manually ban identity hashes linked to a report.")
    ban.add_argument("report_id")
    ban.add_argument("--identity", choices=("network", "device", "both"), required=True)
    ban.add_argument(
        "--duration",
        choices=("10m", "3d", "14d", "permanent"),
        required=True,
    )
    ban.add_argument("--reason", required=True)

    unban = commands.add_parser("unban", help="Revoke report-linked bans.")
    unban.add_argument("report_id")
    unban.add_argument(
        "--identity", choices=("network", "device", "both"), default="both"
    )
    unban.add_argument("--reason", default="manual unban from report")

    dismiss = commands.add_parser("dismiss", help="Dismiss a report.")
    dismiss.add_argument("report_id")
    dismiss.add_argument("--reason", default="manual report dismissal")

    preserve = commands.add_parser("preserve", help="Preserve a report and its evidence.")
    preserve.add_argument("report_id")
    preserve.add_argument("--reason", default="manual report preservation")

    export = commands.add_parser(
        "export-evidence", help="Export one preserved report as a plain-text evidence file."
    )
    export.add_argument("report_id")
    export.add_argument("--output", type=Path)

    args = parser.parse_args(argv)
    if hasattr(args, "report_id"):
        _validate_report_id(parser, args.report_id)

    if args.command == "list-reports":
        action = "list reports"
    elif args.command == "show-report":
        action = f"show report {args.report_id}"
    elif args.command == "ban":
        action = (
            f"ban report {args.report_id} ({args.identity}, {args.duration}; "
            f"reason: {args.reason})"
        )
    elif args.command == "unban":
        action = f"unban report {args.report_id} ({args.identity}; reason: {args.reason})"
    elif args.command == "dismiss":
        action = f"dismiss report {args.report_id}"
    elif args.command == "preserve":
        action = f"preserve report {args.report_id}"
    else:
        output_path = args.output or Path.cwd() / f"evidence-{args.report_id}.txt"
        action = f"export preserved report {args.report_id} to {output_path}"

    if not _confirm(action):
        return 0

    try:
        if args.command == "list-reports":
            _list_reports()
        elif args.command == "show-report":
            _show_report(args.report_id)
        elif args.command == "ban":
            _ban(args.report_id, args.identity, args.duration, args.reason)
        elif args.command == "unban":
            _unban(args.report_id, args.identity, args.reason)
        elif args.command == "dismiss":
            store = ModerationStore(_database_path())
            store.dismiss_report(args.report_id, args.reason)
            print(f"Dismissed report {args.report_id}.")
        elif args.command == "preserve":
            store = ModerationStore(_database_path())
            preserved_at = store.preserve_report(args.report_id, args.reason)
            print(f"Preserved report {args.report_id} at {_utc(preserved_at)}.")
        else:
            written = export_preserved_report(
                _database_path(), args.report_id, output_path
            )
            print(f"Evidence exported to {written}")
    except (
        EvidenceKeyError,
        LookupError,
        ModerationStorageError,
        OSError,
        sqlite3.Error,
        ValueError,
    ) as exc:
        print(f"Moderation action failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
