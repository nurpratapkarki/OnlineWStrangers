from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Sequence
from typing import Callable

from .config import ModerationConfig
from .filtering import _fingerprint
from .ip import device_key
from .models import RateLimitResult


class RateLimitMixin:
    config: ModerationConfig
    clock: Callable[[], float]

    def _cooldown_until(self, db: sqlite3.Connection, ip: str, now: float) -> float | None:
        row = db.execute(
            "SELECT cooldown_until FROM ip_moderation_state WHERE ip = ?", (ip,)
        ).fetchone()
        if row and row["cooldown_until"] is not None and float(row["cooldown_until"]) > now:
            return float(row["cooldown_until"])
        return None

    def _set_cooldown(self, db: sqlite3.Connection, ip: str, until: float, now: float) -> None:
        db.execute(
            """INSERT INTO ip_moderation_state (ip, cooldown_until, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(ip) DO UPDATE SET cooldown_until = MAX(COALESCE(cooldown_until, 0), excluded.cooldown_until),
                updated_at = excluded.updated_at""",
            (ip, until, now),
        )

    def _record_rejection(
        self,
        db: sqlite3.Connection,
        table: str,
        ip: str,
        event_type: str,
        now: float,
        fingerprint: str | None = None,
        device_ip: str | None = None,
    ) -> float | None:
        if table == "message_events":
            db.execute(
                "INSERT INTO message_events (ip, event_type, fingerprint, occurred_at) VALUES (?, ?, ?, ?)",
                (ip, event_type, fingerprint, now),
            )
            count = db.execute(
                """SELECT COUNT(*) AS count FROM message_events
                WHERE ip = ? AND event_type LIKE '%rejected' AND occurred_at > ?""",
                (ip, now - self.config.cooldown_rejection_window),
            ).fetchone()["count"]
        else:
            incident_id = uuid.uuid4().hex if device_ip is not None else None
            db.execute(
                """INSERT INTO connection_events
                (ip, event_type, occurred_at, identity_kind, incident_id)
                VALUES (?, ?, ?, 'network', ?)""",
                (ip, event_type, now, incident_id),
            )
            if device_ip is not None:
                db.execute(
                    """INSERT INTO connection_events
                    (ip, event_type, occurred_at, identity_kind, incident_id)
                    VALUES (?, ?, ?, 'device', ?)""",
                    (device_ip, event_type, now, incident_id),
                )
            count = db.execute(
                """SELECT COUNT(*) AS count FROM connection_events
                WHERE ip = ? AND event_type LIKE '%rejected' AND occurred_at > ?""",
                (ip, now - self.config.cooldown_rejection_window),
            ).fetchone()["count"]
        existing_cooldown = self._cooldown_until(db, ip, now)
        if existing_cooldown is not None:
            # Rejected retries are recorded, but cannot prolong an existing
            # cooldown merely by hammering the endpoint.
            return existing_cooldown
        if count < self.config.cooldown_after_rejections:
            return None
        until = now + self.config.cooldown_duration
        self._set_cooldown(db, ip, until, now)
        self._score(
            db,
            ip,
            self.config.suspicious_rate_rejection_weight,
            "repeated_rate_limit_rejections",
            now,
        )
        self._audit(
            db,
            ip,
            "cooldown",
            "repeated_rate_limit_rejections",
            now,
            duration=self.config.cooldown_duration,
        )
        return until

    @staticmethod
    def _retry_after(hits: Sequence[sqlite3.Row], limit: int, window: float, now: float) -> float:
        return max(0.0, window - (now - float(hits[-limit]["occurred_at"])))

    def check_message(self, ip: str, text: str) -> RateLimitResult:
        """Atomically check and persist successful or rejected message attempts."""

        ip = self._canonical_ip(ip)
        now, fingerprint = self.clock(), _fingerprint(text)
        with self._write() as db:
            cooldown = self._cooldown_until(db, ip, now)
            if cooldown is not None:
                self._record_rejection(
                    db, "message_events", ip, "cooldown_rejected", now, fingerprint
                )
                remaining = max(0.0, cooldown - now)
                self._audit(
                    db, ip, "rate_limit_rejection", "cooldown_active", now, duration=remaining
                )
                return RateLimitResult(False, remaining, "cooldown", True)
            earliest = now - max(self.config.minute_window, self.config.duplicate_window)
            hits = db.execute(
                """SELECT occurred_at FROM message_events WHERE ip = ? AND event_type = 'accepted'
                AND occurred_at > ? ORDER BY occurred_at""",
                (ip, earliest),
            ).fetchall()
            burst = [
                row
                for row in hits
                if float(row["occurred_at"]) > now - self.config.message_burst_window
            ]
            duplicate = db.execute(
                """SELECT occurred_at FROM message_events WHERE ip = ? AND event_type = 'accepted'
                AND fingerprint = ? AND occurred_at > ? ORDER BY occurred_at""",
                (ip, fingerprint, now - self.config.duplicate_window),
            ).fetchall()
            wait, reason = 0.0, None
            if len(burst) >= self.config.message_burst_limit:
                wait, reason = (
                    self._retry_after(
                        burst,
                        self.config.message_burst_limit,
                        self.config.message_burst_window,
                        now,
                    ),
                    "burst",
                )
            if len(hits) >= self.config.messages_per_minute:
                candidate = self._retry_after(
                    hits, self.config.messages_per_minute, self.config.minute_window, now
                )
                if candidate >= wait:
                    wait, reason = candidate, "per_minute"
            if len(duplicate) >= self.config.duplicate_limit:
                candidate = self._retry_after(
                    duplicate, self.config.duplicate_limit, self.config.duplicate_window, now
                )
                if candidate >= wait:
                    wait, reason = candidate, "duplicate"
            if wait > 0:
                event_type = "duplicate_rejected" if reason == "duplicate" else "rate_rejected"
                cooldown_until = self._record_rejection(
                    db, "message_events", ip, event_type, now, fingerprint
                )
                retry = max(
                    wait, max(0.0, (cooldown_until - now)) if cooldown_until is not None else 0.0
                )
                self._audit(
                    db,
                    ip,
                    "duplicate_message_rejection"
                    if reason == "duplicate"
                    else "rate_limit_rejection",
                    reason or "rate_limit",
                    now,
                    duration=retry,
                )
                return RateLimitResult(False, retry, reason, cooldown_until is not None)
            db.execute(
                "INSERT INTO message_events (ip, event_type, fingerprint, occurred_at) VALUES (?, 'accepted', ?, ?)",
                (ip, fingerprint, now),
            )
            self._maybe_cleanup(db, now)
            return RateLimitResult(True)

    def check_message_rate_limit(self, ip: str) -> float:
        """Legacy rate API, retaining compatibility without duplicate detection."""

        ip = self._canonical_ip(ip)
        now = self.clock()
        with self._write() as db:
            cooldown = self._cooldown_until(db, ip, now)
            if cooldown is not None:
                return max(0.0, cooldown - now)
            hits = db.execute(
                """SELECT occurred_at FROM message_events WHERE ip = ? AND event_type = 'accepted'
                AND occurred_at > ? ORDER BY occurred_at""",
                (ip, now - self.config.minute_window),
            ).fetchall()
            burst = [
                row
                for row in hits
                if float(row["occurred_at"]) > now - self.config.message_burst_window
            ]
            wait = 0.0
            if len(burst) >= self.config.message_burst_limit:
                wait = self._retry_after(
                    burst, self.config.message_burst_limit, self.config.message_burst_window, now
                )
            if len(hits) >= self.config.messages_per_minute:
                wait = max(
                    wait,
                    self._retry_after(
                        hits, self.config.messages_per_minute, self.config.minute_window, now
                    ),
                )
            if wait:
                self._record_rejection(db, "message_events", ip, "rate_rejected", now)
                return wait
            db.execute(
                "INSERT INTO message_events (ip, event_type, occurred_at) VALUES (?, 'accepted', ?)",
                (ip, now),
            )
            self._maybe_cleanup(db, now)
            return 0.0

    def check_connection(
        self, ip: str, device_id: str | None = None
    ) -> RateLimitResult:
        """Persistently rate-limit WebSocket/session creation."""

        ip = self._canonical_ip(ip)
        device_ip = device_key(device_id) if device_id else None
        now = self.clock()
        with self._write() as db:
            cooldown = self._cooldown_until(db, ip, now)
            if cooldown is not None:
                self._record_rejection(
                    db,
                    "connection_events",
                    ip,
                    "cooldown_rejected",
                    now,
                    device_ip=device_ip,
                )
                remaining = max(0.0, cooldown - now)
                self._audit(
                    db,
                    ip,
                    "rate_limit_rejection",
                    "connection_cooldown_active",
                    now,
                    duration=remaining,
                )
                return RateLimitResult(False, remaining, "connection_cooldown", True)
            hits = db.execute(
                """SELECT occurred_at FROM connection_events WHERE ip = ? AND event_type = 'accepted'
                AND occurred_at > ? ORDER BY occurred_at""",
                (ip, now - self.config.connection_window),
            ).fetchall()
            if len(hits) >= self.config.connection_limit:
                wait = self._retry_after(
                    hits, self.config.connection_limit, self.config.connection_window, now
                )
                cooldown_until = self._record_rejection(
                    db,
                    "connection_events",
                    ip,
                    "rate_rejected",
                    now,
                    device_ip=device_ip,
                )
                retry = max(
                    wait, max(0.0, (cooldown_until - now)) if cooldown_until is not None else 0.0
                )
                self._audit(db, ip, "rate_limit_rejection", "connection_limit", now, duration=retry)
                return RateLimitResult(False, retry, "connection", cooldown_until is not None)
            incident_id = uuid.uuid4().hex if device_ip is not None else None
            db.execute(
                """INSERT INTO connection_events
                (ip, event_type, occurred_at, identity_kind, incident_id)
                VALUES (?, 'accepted', ?, 'network', ?)""",
                (ip, now, incident_id),
            )
            if device_ip is not None:
                db.execute(
                    """INSERT INTO connection_events
                    (ip, event_type, occurred_at, identity_kind, incident_id)
                    VALUES (?, 'accepted', ?, 'device', ?)""",
                    (device_ip, now, incident_id),
                )
            self._maybe_cleanup(db, now)
            return RateLimitResult(True)
