from __future__ import annotations

import binascii
import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .ip import canonicalize_ip


class EvidenceKeyError(RuntimeError):
    """Evidence encryption is unavailable because its key is missing or invalid."""


def _fernet() -> Fernet:
    key = os.environ.get("EVIDENCE_KEY")
    if not key:
        raise EvidenceKeyError("Set the EVIDENCE_KEY environment variable.")
    try:
        return Fernet(key.encode("ascii"))
    except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
        raise EvidenceKeyError("EVIDENCE_KEY must be a valid Fernet key.") from exc


def validate_evidence_key() -> None:
    _fernet()


def _utc_timestamp(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat().replace("+00:00", "Z")


def encrypt_reported_ip(raw_ip: str, captured_at: float) -> str:
    payload = {
        "reported_ip": canonicalize_ip(raw_ip),
        "captured_at": _utc_timestamp(captured_at),
    }
    return (
        _fernet()
        .encrypt(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        .decode("ascii")
    )


def decrypt_reported_ip(ciphertext: str) -> dict[str, str]:
    try:
        decoded = _fernet().decrypt(ciphertext.encode("ascii"))
    except (InvalidToken, UnicodeEncodeError) as exc:
        raise EvidenceKeyError("EVIDENCE_KEY could not decrypt this report's evidence.") from exc
    try:
        payload = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceKeyError("The encrypted report evidence is invalid.") from exc
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("reported_ip"), str)
        or not isinstance(payload.get("captured_at"), str)
    ):
        raise EvidenceKeyError("The encrypted report evidence is invalid.")
    return payload


def export_preserved_report(
    database_path: str | Path,
    report_id: str,
    output_path: str | Path,
) -> Path:
    """Export a preserved report and its retained evidence to a text file."""

    database_uri = f"{Path(database_path).resolve().as_uri()}?mode=ro"
    with sqlite3.connect(database_uri, uri=True) as db:
        row = db.execute(
            """SELECT report_id, category, created_at, snapshot_json,
                      evidence_ciphertext, preserved_at
            FROM moderation_reports WHERE report_id = ?""",
            (report_id,),
        ).fetchone()
    if row is None:
        raise LookupError("Report not found.")
    if row[5] is None:
        raise ValueError("The report must be preserved before it can be exported.")

    snapshot = json.loads(row[3]) if row[3] is not None else None
    if not isinstance(snapshot, list):
        snapshot = None

    lines = [
        f"Report ID: {row[0]}",
        f"Category: {row[1]}",
        f"Reported at (UTC): {_utc_timestamp(float(row[2]))}",
        "",
        "Conversation snapshot (as captured at report time):",
    ]
    if snapshot is None:
        lines.append("[Snapshot expired or unavailable]")
    else:
        for item in snapshot:
            if (
                isinstance(item, dict)
                and item.get("sender") in {"reporter", "reported"}
                and isinstance(item.get("text"), str)
            ):
                lines.append(f"{item['sender'].title()}: {item['text']}")

    if row[4] is not None:
        evidence = decrypt_reported_ip(row[4])
        lines.extend(
            (
                "",
                f"Reported user's IP: {evidence['reported_ip']}",
                f"IP captured at (UTC): {evidence['captured_at']}",
            )
        )

    target = Path(output_path)
    # This evidence file contains personal data and must be handled securely.
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as evidence_file:
        os.fchmod(evidence_file.fileno(), 0o600)
        evidence_file.truncate()
        evidence_file.write("\n".join(lines) + "\n")
    return target
