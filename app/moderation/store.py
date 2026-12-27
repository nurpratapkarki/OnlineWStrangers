from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .audit import AuditMixin
from .bans import BanMixin
from .config import ModerationConfig
from .ip import ip_key
from .rate_limits import RateLimitMixin
from .reports import ReportingMixin
from .retention import RetentionMixin
from .schema import initialize_schema
from .violations import ViolationMixin


class ModerationStorageError(RuntimeError):
    """The moderation database could not safely complete an operation."""


class ModerationStore(
    AuditMixin, BanMixin, RateLimitMixin, ViolationMixin, RetentionMixin, ReportingMixin
):
    """SQLite repository for rate events, violations, bans and audits."""

    def __init__(
        self,
        path: str | Path,
        clock: Callable[[], float] = time.time,
        config: ModerationConfig | None = None,
    ) -> None:
        self.path = str(path)
        self.clock = clock
        self.config = config or ModerationConfig()
        self._last_cleanup = float("-inf")
        self._memory_db: sqlite3.Connection | None = None
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._connections_lock = threading.Lock()
        if self.path == ":memory:":
            # Each normal :memory: connection is distinct; keep one only for
            # this test-oriented special case.
            self._memory_db = self._new_connection()
        else:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _new_connection(self) -> sqlite3.Connection:
        try:
            db = sqlite3.connect(
                self.path,
                timeout=self.config.busy_timeout_ms / 1000,
                isolation_level=None,
                check_same_thread=(self.path != ":memory:"),
            )
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute(f"PRAGMA busy_timeout = {int(self.config.busy_timeout_ms)}")
            return db
        except sqlite3.Error as exc:
            raise ModerationStorageError("moderation storage unavailable") from exc

    def _get_connection(self) -> sqlite3.Connection:
        if self._memory_db is not None:
            return self._memory_db
        db: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if db is None:
            db = self._new_connection()
            self._local.conn = db
            with self._connections_lock:
                self._connections.append(db)
        return db

    def close(self) -> None:
        """Close all open SQLite connections created by this store."""
        with self._connections_lock:
            connections = list(self._connections)
            self._connections.clear()
        for db in connections:
            try:
                db.close()
            except sqlite3.Error:
                pass
        if self._memory_db is not None:
            try:
                self._memory_db.close()
            except sqlite3.Error:
                pass
            self._memory_db = None
        self._local = threading.local()

    @staticmethod
    def _canonical_ip(ip: str) -> str:
        """Return the hashed network key. Raw IPs never reach the database."""

        # Already a hash (for example a device key)? Pass it through untouched.
        # A real IP address can never be 64 hex characters long, so this is safe.
        if len(ip) == 64 and all(c in "0123456789abcdef" for c in ip):
            return ip
        return ip_key(ip)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = self._get_connection()
        try:
            yield db
        except sqlite3.Error as exc:
            if db.in_transaction:
                db.rollback()
            raise ModerationStorageError("moderation storage operation failed") from exc

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                yield db
                db.commit()
            except sqlite3.Error as exc:
                if db.in_transaction:
                    db.rollback()
                raise ModerationStorageError("moderation storage operation failed") from exc

    def _initialize(self) -> None:
        with self._connection() as db:
            try:
                db.execute("PRAGMA journal_mode = WAL")
            except sqlite3.Error as exc:
                raise ModerationStorageError("moderation schema initialization failed") from exc

        with self._write() as db:
            initialize_schema(db, self.clock())

    def record_metrics_batch(
        self,
        days: Mapping[str, Mapping[str, Any]],
        devices: list[tuple[str, str]],
        *,
        now: float | None = None,
    ) -> None:
        """Persist aggregate daily metrics and hashed daily device activity."""
        timestamp = self.clock() if now is None else now
        with self._write() as db:
            for day, delta in days.items():
                existing = db.execute(
                    """SELECT chats_completed, chats_10_plus, messages_delivered,
                              reports_recorded, msg_buckets_json, wait_buckets_json
                    FROM daily_metrics WHERE day = ?""",
                    (day,),
                ).fetchone()
                msg_buckets: Counter[str] = Counter()
                wait_buckets: Counter[str] = Counter()
                chats_completed = int(delta.get("chats_completed", 0))
                chats_10_plus = int(delta.get("chats_10_plus", 0))
                messages_delivered = int(delta.get("messages_delivered", 0))
                reports_recorded = int(delta.get("reports_recorded", 0))
                if existing is not None:
                    chats_completed += int(existing["chats_completed"])
                    chats_10_plus += int(existing["chats_10_plus"])
                    messages_delivered += int(existing["messages_delivered"])
                    reports_recorded += int(existing["reports_recorded"])
                    try:
                        msg_buckets.update(json.loads(existing["msg_buckets_json"] or "{}"))
                    except ValueError:
                        pass
                    try:
                        wait_buckets.update(json.loads(existing["wait_buckets_json"] or "{}"))
                    except ValueError:
                        pass
                msg_buckets.update(delta.get("msg_buckets", {}))
                wait_buckets.update(delta.get("wait_buckets", {}))
                db.execute(
                    """INSERT INTO daily_metrics (
                        day, chats_completed, chats_10_plus, messages_delivered,
                        reports_recorded, msg_buckets_json, wait_buckets_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(day) DO UPDATE SET
                        chats_completed = excluded.chats_completed,
                        chats_10_plus = excluded.chats_10_plus,
                        messages_delivered = excluded.messages_delivered,
                        reports_recorded = excluded.reports_recorded,
                        msg_buckets_json = excluded.msg_buckets_json,
                        wait_buckets_json = excluded.wait_buckets_json,
                        updated_at = excluded.updated_at""",
                    (
                        day,
                        chats_completed,
                        chats_10_plus,
                        messages_delivered,
                        reports_recorded,
                        json.dumps(dict(msg_buckets), separators=(",", ":")),
                        json.dumps(dict(wait_buckets), separators=(",", ":")),
                        timestamp,
                    ),
                )
            if devices:
                db.executemany(
                    "INSERT OR IGNORE INTO daily_device_activity (day, device_hash) VALUES (?, ?)",
                    devices,
                )
