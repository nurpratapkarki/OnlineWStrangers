from __future__ import annotations

import sqlite3
from collections.abc import Callable

from .config import ModerationConfig
from .ip import device_key


class BanMixin:
    config: ModerationConfig
    clock: Callable[[], float]

    def _expire_bans(self, db: sqlite3.Connection, ip: str, now: float) -> None:
        rows = db.execute(
            """SELECT id, starts_at, ends_at, identity_kind, incident_id FROM moderation_bans
            WHERE ip = ? AND revoked_at IS NULL AND ends_at IS NOT NULL
              AND ends_at <= ? AND expired_logged_at IS NULL""",
            (ip, now),
        ).fetchall()
        for row in rows:
            db.execute(
                "UPDATE moderation_bans SET expired_logged_at = ? WHERE id = ?", (now, row["id"])
            )
            self._audit(
                db,
                ip,
                "ban_expired",
                "temporary_ban_expired",
                now,
                duration=float(row["ends_at"]) - float(row["starts_at"]),
                identity_kind=row["identity_kind"],
                incident_id=row["incident_id"],
            )

    def _has_unlogged_expired_ban(self, db: sqlite3.Connection, ip: str, now: float) -> bool:
        return (
            db.execute(
                """SELECT 1 FROM moderation_bans
                WHERE ip = ? AND revoked_at IS NULL AND ends_at IS NOT NULL
                  AND ends_at <= ? AND expired_logged_at IS NULL
                LIMIT 1""",
                (ip, now),
            ).fetchone()
            is not None
        )

    def _query_active_ban_until(self, db: sqlite3.Connection, ip: str, now: float) -> float | None:
        row = db.execute(
            """SELECT SUM(CASE WHEN ends_at IS NULL THEN 1 ELSE 0 END) AS permanent_count,
            MAX(ends_at) AS latest_end FROM moderation_bans
            WHERE ip = ? AND revoked_at IS NULL AND (ends_at IS NULL OR ends_at > ?)""",
            (ip, now),
        ).fetchone()
        active = (
            float("inf")
            if row["permanent_count"]
            else (float(row["latest_end"]) if row["latest_end"] is not None else None)
        )
        # Old installations used this table. Keep its records intact and honour
        # an unexpired legacy ban during upgrade.
        legacy = db.execute("SELECT banned_until FROM ip_moderation WHERE ip = ?", (ip,)).fetchone()
        if legacy is not None and float(legacy["banned_until"]) > now:
            active = max(active or 0.0, float(legacy["banned_until"]))
        return active

    def _active_ban_until(self, db: sqlite3.Connection, ip: str, now: float) -> float | None:
        self._expire_bans(db, ip, now)
        return self._query_active_ban_until(db, ip, now)

    def _read_active_ban_until(self, ip: str, now: float) -> tuple[float | None, bool]:
        with self._connection() as db:
            needs_expire = self._has_unlogged_expired_ban(db, ip, now)
            active = self._query_active_ban_until(db, ip, now)
        return active, needs_expire

    def active_ban_until(self, ip: str) -> float | None:
        ip = self._canonical_ip(ip)
        now = self.clock()
        active, needs_expire = self._read_active_ban_until(ip, now)
        if not needs_expire:
            return active
        with self._write() as db:
            return self._active_ban_until(db, ip, now)

    def active_ban_until_for(
        self, ip: str, device_id: str, whole_home: bool = True
    ) -> float | None:
        """Check the device and (optionally) the home network; longest ban wins."""
        now = self.clock()
        keys = [device_key(device_id)]
        if whole_home:
            keys.append(self._canonical_ip(ip))

        results: list[float] = []
        to_expire: list[str] = []
        with self._connection() as db:
            for key in keys:
                if self._has_unlogged_expired_ban(db, key, now):
                    to_expire.append(key)
                active = self._query_active_ban_until(db, key, now)
                if active is not None:
                    results.append(active)
        if to_expire:
            with self._write() as db:
                results = []
                for key in keys:
                    active = self._active_ban_until(db, key, now)
                    if active is not None:
                        results.append(active)
        return max(results) if results else None

    def _ban_duration(self, count: int) -> float | None:
        rules = sorted(self.config.ban_escalation)
        if rules and count > rules[-1][0]:
            return self.config.extended_ban_duration
        duration: float | None = None
        for minimum, candidate in rules:
            if count >= minimum:
                duration = candidate
        return duration

    def _apply_ban(
        self,
        db: sqlite3.Connection,
        ip: str,
        now: float,
        duration: float | None,
        reason: str,
        source: str,
        identity_kind: str = "network",
        incident_id: str | None = None,
    ) -> float | None:
        active, candidate = (
            self._active_ban_until(db, ip, now),
            (None if duration is None else now + duration),
        )
        # Never silently shorten an active longer or permanent ban.
        if active == float("inf") or (
            candidate is not None and active is not None and active >= candidate
        ):
            if source == "manual":
                self._audit(
                    db,
                    ip,
                    "manual_ban_unchanged",
                    reason,
                    now,
                    duration=duration,
                    source=source,
                    identity_kind=identity_kind,
                    incident_id=incident_id,
                )
            return active
        db.execute(
            """INSERT INTO moderation_bans
            (ip, starts_at, ends_at, reason, source, created_at, identity_kind, incident_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (ip, now, candidate, reason, source, now, identity_kind, incident_id),
        )
        event_type = (
            "permanent_ban"
            if candidate is None
            else ("manual_ban" if source == "manual" else "temporary_ban")
        )
        self._audit(
            db,
            ip,
            event_type,
            reason,
            now,
            duration=duration,
            source=source,
            identity_kind=identity_kind,
            incident_id=incident_id,
        )
        return float("inf") if candidate is None else candidate

    def manual_ban(
        self,
        ip: str,
        reason: str,
        duration: float | None = None,
        *,
        identity_kind: str = "network",
        incident_id: str | None = None,
    ) -> float | None:
        """Apply an explicit manual temporary or permanent ban."""

        if duration is not None and duration <= 0:
            raise ValueError("ban duration must be positive")
        if identity_kind not in {"network", "device"}:
            raise ValueError("identity_kind must be 'network' or 'device'")
        ip = self._canonical_ip(ip)
        now = self.clock()
        with self._write() as db:
            return self._apply_ban(
                db, ip, now, duration, reason, "manual", identity_kind, incident_id
            )

    def manual_unban(
        self,
        ip: str,
        reason: str = "manual_unban",
        *,
        identity_kind: str = "network",
    ) -> None:
        """Revoke active bans while preserving their historical rows."""

        if identity_kind not in {"network", "device"}:
            raise ValueError("identity_kind must be 'network' or 'device'")
        ip = self._canonical_ip(ip)
        now = self.clock()
        with self._write() as db:
            db.execute(
                """UPDATE moderation_bans SET revoked_at = ? WHERE ip = ? AND revoked_at IS NULL
                AND (ends_at IS NULL OR ends_at > ?)""",
                (now, ip, now),
            )
            # Retain legacy row but ensure it no longer enforces a ban.
            db.execute("UPDATE ip_moderation SET banned_until = ? WHERE ip = ?", (now, ip))
            self._audit(
                db,
                ip,
                "manual_unban",
                reason,
                now,
                source="manual",
                identity_kind=identity_kind,
            )
