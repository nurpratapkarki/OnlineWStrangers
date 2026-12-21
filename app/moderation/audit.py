from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping
from typing import Any


class AuditMixin:
    @staticmethod
    def _metadata(metadata: Mapping[str, Any] | None) -> str:
        return json.dumps(metadata or {}, sort_keys=True, separators=(",", ":"), default=str)

    def _audit(
        self,
        db: sqlite3.Connection,
        ip: str,
        event_type: str,
        reason: str,
        now: float,
        *,
        duration: float | None = None,
        source: str = "automatic",
        metadata: Mapping[str, Any] | None = None,
        identity_kind: str = "network",
        incident_id: str | None = None,
    ) -> None:
        db.execute(
            """INSERT INTO moderation_audit_events
            (event_id, ip, event_type, reason, occurred_at, duration, source, metadata_json,
             identity_kind, incident_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(uuid.uuid4()),
                ip,
                event_type,
                reason,
                now,
                duration,
                source,
                self._metadata(metadata),
                identity_kind,
                incident_id,
            ),
        )
