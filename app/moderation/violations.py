from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable

from .config import ModerationConfig
from .ip import device_key
from .models import FilterResult, ViolationResult


class ViolationMixin:
    config: ModerationConfig
    clock: Callable[[], float]

    def _score(
        self,
        db: sqlite3.Connection,
        ip: str,
        weight: float,
        reason: str,
        now: float,
    ) -> tuple[float, bool]:
        row = db.execute(
            "SELECT score, updated_at FROM suspicion_scores WHERE ip = ?", (ip,)
        ).fetchone()
        if row is None:
            previous = 0.0
        else:
            elapsed = max(0.0, now - float(row["updated_at"]))
            previous = max(0.0, float(row["score"]) - elapsed / self.config.suspicion_decay_window)
        score = previous + weight
        db.execute(
            """INSERT INTO suspicion_scores (ip, score, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(ip) DO UPDATE SET score = excluded.score, updated_at = excluded.updated_at""",
            (ip, score, now),
        )
        review = score >= self.config.suspicious_score_threshold
        self._audit(
            db,
            ip,
            "suspicious_behavior",
            reason,
            now,
            metadata={"weight": weight, "score": round(score, 3), "review_required": review},
        )
        return score, review

    def record_suspicion(self, ip: str, result: FilterResult) -> bool:
        ip = self._canonical_ip(ip)
        signals: list[tuple[float, str]] = []
        if result.obfuscated or result.mixed_script:
            signals.append((self.config.suspicious_obfuscation_weight, "character_obfuscation"))
        if result.repeated_characters:
            signals.append((self.config.suspicious_repeated_chars_weight, "repeated_characters"))
        if not signals:
            return False
        now = self.clock()
        review = False
        with self._write() as db:
            for weight, reason in signals:
                _, reached = self._score(db, ip, weight, reason, now)
                review = review or reached
        return review

    def record_violation(self, ip: str, reason: str = "content_policy") -> tuple[int, float | None]:
        result = self.record_violation_detail(ip, reason)
        return result.count, result.banned_until

    def record_violation_detail(
        self,
        ip: str,
        reason: str = "content_policy",
        message_fingerprint: str | None = None,
        device_id: str | None = None,
    ) -> ViolationResult:
        ip = self._canonical_ip(ip)
        # The device key is already a hash, and _canonical_ip passes hashes through.
        device = device_key(device_id) if device_id else None
        now = self.clock()
        incident_id = uuid.uuid4().hex
        with self._write() as db:
            if message_fingerprint is not None:
                # Record the rejected attempt separately without retaining its
                # text. Blocked content must never consume an accepted slot.
                db.execute(
                    """INSERT INTO message_events (ip, event_type, fingerprint, occurred_at)
                    VALUES (?, 'content_rejected', ?, ?)""",
                    (ip, message_fingerprint, now),
                )
            identities = (("network", ip), ("device", device))
            for identity_kind, identity in identities:
                if identity is not None:
                    db.execute(
                        """INSERT INTO moderation_violations
                        (ip, event_type, reason, occurred_at, identity_kind, incident_id)
                        VALUES (?, 'content_violation', ?, ?, ?, ?)""",
                        (identity, reason, now, identity_kind, incident_id),
                    )
            count = max(
                int(
                    db.execute(
                        "SELECT COUNT(*) AS count FROM moderation_violations "
                        "WHERE ip = ? AND occurred_at > ?",
                        (identity, now - self.config.violation_window),
                    ).fetchone()["count"]
                )
                for identity in (ip, device)
                if identity is not None
            )
            self._audit(
                db,
                ip,
                "blocked_message" if reason == "blocked_term" else "warning_issued",
                reason,
                now,
                identity_kind="network",
                incident_id=incident_id,
            )
            _, review = self._score(
                db,
                ip,
                self.config.suspicious_blocked_attempt_weight,
                "moderation_violation",
                now,
            )
            duration = self._ban_duration(count)
            banned_until = None
            if duration is not None:
                results = [
                    self._apply_ban(
                        db,
                        identity,
                        now,
                        duration,
                        reason,
                        "automatic",
                        identity_kind,
                        incident_id,
                    )
                    for identity_kind, identity in identities
                    if identity is not None
                ]
                banned_until = max(results)
            self._maybe_cleanup(db, now)
            manual_review = bool(self.config.ban_escalation) and (
                count > max(minimum for minimum, _ in self.config.ban_escalation)
                and self.config.extended_ban_duration is None
            )
            return ViolationResult(count, banned_until, review or manual_review)
