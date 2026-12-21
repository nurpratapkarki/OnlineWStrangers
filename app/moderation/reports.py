from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from typing import Callable

from .config import ModerationConfig
from .evidence import encrypt_reported_ip
from .ip import device_key

REPORT_CATEGORIES = frozenset(
    {
        "harassment",
        "sexual_content",
        "threats",
        "scam_or_links",
        "minor_safety",
        "spam",
        "other",
    }
)
_URGENT_CATEGORIES = frozenset({"threats", "minor_safety"})


class ReportingMixin:
    config: ModerationConfig
    clock: Callable[[], float]

    def dismiss_report(self, report_id: str, reason: str = "manual report dismissal") -> None:
        self._record_report_action(report_id, "dismissed", "report_dismissed", reason)

    def preserve_report(self, report_id: str, reason: str = "manual report preservation") -> float:
        now = self.clock()
        with self._write() as db:
            row = db.execute(
                """SELECT network.ip
                FROM moderation_reports AS report
                JOIN moderation_report_identities AS network
                  ON network.report_id = report.report_id
                 AND network.role = 'reported'
                 AND network.identity_kind = 'network'
                WHERE report.report_id = ?""",
                (report_id,),
            ).fetchone()
            if row is None:
                raise LookupError("Report not found.")
            db.execute(
                """UPDATE moderation_reports SET preserved_at = COALESCE(preserved_at, ?)
                WHERE report_id = ?""",
                (now, report_id),
            )
            self._audit(
                db,
                row["ip"],
                "report_preserved",
                reason,
                now,
                source="manual",
                metadata={"report_id": report_id},
                identity_kind="network",
                incident_id=uuid.uuid4().hex,
            )
        return now

    def _record_report_action(
        self, report_id: str, status: str, event_type: str, reason: str
    ) -> None:
        now = self.clock()
        with self._write() as db:
            row = db.execute(
                """SELECT network.ip
                FROM moderation_reports AS report
                JOIN moderation_report_identities AS network
                  ON network.report_id = report.report_id
                 AND network.role = 'reported'
                 AND network.identity_kind = 'network'
                WHERE report.report_id = ?""",
                (report_id,),
            ).fetchone()
            if row is None:
                raise LookupError("Report not found.")
            db.execute(
                "UPDATE moderation_reports SET status = ? WHERE report_id = ?",
                (status, report_id),
            )
            self._audit(
                db,
                row["ip"],
                event_type,
                reason,
                now,
                source="manual",
                metadata={"report_id": report_id},
                identity_kind="network",
                incident_id=uuid.uuid4().hex,
            )

    def record_report(
        self,
        conversation_id: str,
        category: str,
        reporter_ip: str,
        reporter_device_id: str,
        reported_ip: str,
        reported_device_id: str,
        snapshot: Sequence[Mapping[str, str]],
        reported_raw_ip: str | None = None,
    ) -> str | None:
        """Store a report using hashed identities and the bounded chat snapshot."""

        if not isinstance(category, str) or category not in REPORT_CATEGORIES:
            raise ValueError("invalid report category")
        if not isinstance(conversation_id, str) or not conversation_id:
            raise ValueError("invalid conversation id")
        if not isinstance(snapshot, Sequence) or isinstance(snapshot, (str, bytes)):
            raise ValueError("invalid report snapshot")
        if len(snapshot) > 20:
            raise ValueError("report snapshot exceeds 20 messages")

        safe_snapshot: list[dict[str, str]] = []
        for message in snapshot:
            if (
                not isinstance(message, Mapping)
                or message.get("sender") not in {"reporter", "reported"}
                or not isinstance(message.get("text"), str)
            ):
                raise ValueError("invalid report snapshot message")
            safe_snapshot.append(
                {"sender": message["sender"], "text": message["text"]}
            )

        reporter_network = self._canonical_ip(reporter_ip)
        reported_network = self._canonical_ip(reported_ip)
        reporter_device = device_key(reporter_device_id)
        reported_device = device_key(reported_device_id)
        now = self.clock()
        report_id = uuid.uuid4().hex
        evidence_ciphertext = None
        if category in _URGENT_CATEGORIES:
            if reported_raw_ip is None:
                raise ValueError("reported raw IP is required for this report category")
            evidence_ciphertext = encrypt_reported_ip(reported_raw_ip, now)

        with self._write() as db:
            duplicate = db.execute(
                """SELECT 1
                FROM moderation_reports AS r
                JOIN moderation_report_identities AS reporter
                  ON reporter.report_id = r.report_id
                 AND reporter.role = 'reporter'
                 AND reporter.identity_kind = 'device'
                JOIN moderation_report_identities AS reported
                  ON reported.report_id = r.report_id
                 AND reported.role = 'reported'
                 AND reported.identity_kind = 'device'
                WHERE r.conversation_id = ?
                  AND reporter.ip = ? AND reported.ip = ?
                LIMIT 1""",
                (conversation_id, reporter_device, reported_device),
            ).fetchone()
            if duplicate is not None:
                return None

            recent_reports = int(
                db.execute(
                    """SELECT COUNT(DISTINCT r.report_id)
                    FROM moderation_reports AS r
                    JOIN moderation_report_identities AS reporter
                      ON reporter.report_id = r.report_id
                     AND reporter.role = 'reporter'
                     AND reporter.identity_kind = 'device'
                    WHERE reporter.ip = ? AND r.created_at > ?""",
                    (reporter_device, now - 60 * 60),
                ).fetchone()[0]
            )
            network_ban = self._active_ban_until(db, reporter_network, now)
            device_ban = self._active_ban_until(db, reporter_device, now)
            low_trust = recent_reports >= 5 or network_ban is not None or device_ban is not None
            urgent = category in _URGENT_CATEGORIES
            db.execute(
                """INSERT INTO moderation_reports
                (report_id, conversation_id, created_at, category, snapshot_json,
                 low_trust, status, priority, evidence_ciphertext)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    report_id,
                    conversation_id,
                    now,
                    category,
                    json.dumps(safe_snapshot, ensure_ascii=False, separators=(",", ":")),
                    int(low_trust),
                    "needs_review" if urgent else "open",
                    "high" if urgent else "normal",
                    evidence_ciphertext,
                ),
            )
            db.executemany(
                """INSERT INTO moderation_report_identities
                (report_id, role, identity_kind, ip) VALUES (?, ?, ?, ?)""",
                (
                    (report_id, "reporter", "network", reporter_network),
                    (report_id, "reporter", "device", reporter_device),
                    (report_id, "reported", "network", reported_network),
                    (report_id, "reported", "device", reported_device),
                ),
            )

            if not low_trust and not urgent:
                distinct_reporters = int(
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
                        WHERE reported.ip = ?
                          AND r.created_at > ?
                          AND r.low_trust = 0""",
                        (reported_device, now - 24 * 60 * 60),
                    ).fetchone()[0]
                )
                if distinct_reporters >= 3:
                    db.execute(
                        """UPDATE moderation_reports SET status = 'needs_review', priority = 'high'
                        WHERE low_trust = 0 AND report_id IN (
                            SELECT r.report_id
                            FROM moderation_reports AS r
                            JOIN moderation_report_identities AS reported
                              ON reported.report_id = r.report_id
                             AND reported.role = 'reported'
                             AND reported.identity_kind = 'device'
                            WHERE reported.ip = ? AND r.created_at > ?
                        )""",
                        (reported_device, now - 24 * 60 * 60),
                    )

            self._maybe_cleanup(db, now)

        return report_id
