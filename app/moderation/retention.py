from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from .config import ModerationConfig


class RetentionMixin:
    config: ModerationConfig
    clock: Callable[[], float]
    _last_cleanup: float

    def cleanup_expired_data(self) -> dict[str, int]:
        """Apply retention; active bans are never deleted."""

        now = self.clock()
        with self._write() as db:
            deleted = self._cleanup(db, now)
            self._last_cleanup = now
            return deleted

    def _maybe_cleanup(self, db: sqlite3.Connection, now: float) -> None:
        if now - self._last_cleanup >= self.config.cleanup_interval:
            self._cleanup(db, now)
            self._last_cleanup = now

    def _cleanup(self, db: sqlite3.Connection, now: float) -> dict[str, int]:
        cutoff = now - self.config.retention_seconds
        deleted: dict[str, int] = {}
        deleted["message_events"] = db.execute(
            "DELETE FROM message_events WHERE occurred_at < ?", (cutoff,)
        ).rowcount
        deleted["connection_events"] = db.execute(
            "DELETE FROM connection_events WHERE occurred_at < ?", (cutoff,)
        ).rowcount
        deleted["moderation_violations"] = db.execute(
            "DELETE FROM moderation_violations WHERE occurred_at < ?", (cutoff,)
        ).rowcount
        deleted["moderation_audit_events"] = db.execute(
            "DELETE FROM moderation_audit_events WHERE occurred_at < ?", (cutoff,)
        ).rowcount
        deleted["suspicion_scores"] = db.execute(
            "DELETE FROM suspicion_scores WHERE updated_at < ?", (cutoff,)
        ).rowcount
        # Expired/revoked historical bans can be pruned; active ones cannot.
        deleted["moderation_bans"] = db.execute(
            """DELETE FROM moderation_bans
            WHERE (revoked_at IS NOT NULL AND revoked_at < ?)
               OR (ends_at IS NOT NULL AND ends_at < ? AND expired_logged_at IS NOT NULL)""",
            (cutoff, cutoff),
        ).rowcount
        deleted["report_snapshots"] = db.execute(
            """UPDATE moderation_reports
            SET snapshot_json = 'null', snapshot_deleted_at = ?
            WHERE created_at < ? AND preserved_at IS NULL AND snapshot_json != 'null'""",
            (now, now - 14 * 24 * 60 * 60),
        ).rowcount
        deleted["report_evidence"] = db.execute(
            """UPDATE moderation_reports
            SET evidence_ciphertext = NULL
            WHERE created_at < ? AND preserved_at IS NULL AND evidence_ciphertext IS NOT NULL""",
            (now - 60 * 24 * 60 * 60,),
        ).rowcount
        today = datetime.fromtimestamp(now, tz=UTC).date()
        device_cutoff = (today - timedelta(days=14)).strftime("%Y-%m-%d")
        metrics_cutoff = (today - timedelta(days=90)).strftime("%Y-%m-%d")
        deleted["daily_device_activity"] = db.execute(
            "DELETE FROM daily_device_activity WHERE day < ?",
            (device_cutoff,),
        ).rowcount
        deleted["daily_metrics"] = db.execute(
            "DELETE FROM daily_metrics WHERE day < ?",
            (metrics_cutoff,),
        ).rowcount
        return deleted
