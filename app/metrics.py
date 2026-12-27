"""Privacy-safe aggregate engagement and health metrics.

Stores zero message content, zero raw IPs, and zero raw device IDs.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

MSG_BUCKETS: tuple[tuple[str, int, float], ...] = (
    ("0", 0, 0),
    ("1-3", 1, 3),
    ("4-9", 4, 9),
    ("10-24", 10, 24),
    ("25+", 25, float("inf")),
)

WAIT_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("<1s", 0.0, 1.0),
    ("1-4s", 1.0, 4.0),
    ("4-10s", 4.0, 10.0),
    ("10-30s", 10.0, 30.0),
    ("30s+", 30.0, float("inf")),
)

_MSG_BUCKET_MIDPOINTS = {
    "0": 0.0,
    "1-3": 2.0,
    "4-9": 6.5,
    "10-24": 17.0,
    "25+": 30.0,
}

_WAIT_BUCKET_BOUNDS = {
    "<1s": (0.0, 1.0),
    "1-4s": (1.0, 4.0),
    "4-10s": (4.0, 10.0),
    "10-30s": (10.0, 30.0),
    "30s+": (30.0, 45.0),
}


def utc_day(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=UTC).strftime("%Y-%m-%d")


def _bucket_messages(count: int) -> str:
    safe = max(0, int(count))
    for label, low, high in MSG_BUCKETS:
        if low <= safe <= high:
            return label
    return "25+"


def _bucket_wait(seconds: float) -> str:
    safe = max(0.0, float(seconds))
    for label, low, high in WAIT_BUCKETS:
        if low <= safe < high:
            return label
    return "30s+"


def _percentile_from_sorted(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    idx = min(len(values) - 1, max(0, int(round((len(values) - 1) * pct))))
    return values[idx]


def _estimate_wait_percentile(bucket_counts: Mapping[str, int], pct: float) -> float | None:
    total = sum(int(v) for v in bucket_counts.values() if int(v) > 0)
    if total <= 0:
        return None
    target = total * pct
    cumulative = 0
    for label, _, _ in WAIT_BUCKETS:
        count = int(bucket_counts.get(label, 0))
        if count <= 0:
            continue
        if cumulative + count >= target:
            low, high = _WAIT_BUCKET_BOUNDS[label]
            frac = (target - cumulative) / count
            return round(low + frac * (high - low), 1)
        cumulative += count
    return 30.0


def _estimate_median_messages(bucket_counts: Mapping[str, int]) -> float | None:
    total = sum(int(v) for v in bucket_counts.values() if int(v) > 0)
    if total <= 0:
        return None
    target = total * 0.5
    cumulative = 0
    for label, _, _ in MSG_BUCKETS:
        count = int(bucket_counts.get(label, 0))
        if count <= 0:
            continue
        if cumulative + count >= target:
            return _MSG_BUCKET_MIDPOINTS[label]
        cumulative += count
    return 25.0


@dataclass(slots=True)
class _DayDelta:
    chats_completed: int = 0
    chats_10_plus: int = 0
    messages_delivered: int = 0
    reports_recorded: int = 0
    msg_buckets: Counter[str] = field(default_factory=Counter)
    wait_buckets: Counter[str] = field(default_factory=Counter)


class MetricsCollector:
    """Thread-safe aggregate metrics accumulator with batched SQLite flushing."""

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._pending_days: dict[str, _DayDelta] = defaultdict(_DayDelta)
        self._pending_devices: set[tuple[str, str]] = set()
        self._seen_devices_today: tuple[str, set[str]] = ("", set())
        self._recent_chat_messages: deque[int] = deque(maxlen=2000)
        self._recent_wait_seconds: deque[float] = deque(maxlen=2000)

    def _today(self) -> str:
        return utc_day(self._clock())

    def record_match_wait(self, wait_seconds: float) -> None:
        safe = max(0.0, float(wait_seconds))
        bucket = _bucket_wait(safe)
        with self._lock:
            day = self._today()
            self._pending_days[day].wait_buckets[bucket] += 1
            self._recent_wait_seconds.append(safe)

    def record_chat_completed(self, message_count: int) -> None:
        safe = max(0, int(message_count))
        bucket = _bucket_messages(safe)
        with self._lock:
            day = self._today()
            delta = self._pending_days[day]
            delta.chats_completed += 1
            if safe >= 10:
                delta.chats_10_plus += 1
            delta.msg_buckets[bucket] += 1
            self._recent_chat_messages.append(safe)

    def record_message_delivered(self) -> None:
        with self._lock:
            day = self._today()
            self._pending_days[day].messages_delivered += 1

    def record_report(self) -> None:
        with self._lock:
            day = self._today()
            self._pending_days[day].reports_recorded += 1

    def record_device_seen(self, device_hash: str | None) -> None:
        if not device_hash:
            return
        with self._lock:
            day = self._today()
            cached_day, cached_set = self._seen_devices_today
            if cached_day != day:
                cached_set = set()
                self._seen_devices_today = (day, cached_set)
            if device_hash not in cached_set:
                cached_set.add(device_hash)
                self._pending_devices.add((day, device_hash))

    def drain_pending(self) -> tuple[dict[str, dict[str, Any]], list[tuple[str, str]]]:
        with self._lock:
            days = {
                day: {
                    "chats_completed": delta.chats_completed,
                    "chats_10_plus": delta.chats_10_plus,
                    "messages_delivered": delta.messages_delivered,
                    "reports_recorded": delta.reports_recorded,
                    "msg_buckets": dict(delta.msg_buckets),
                    "wait_buckets": dict(delta.wait_buckets),
                }
                for day, delta in self._pending_days.items()
            }
            devices = list(self._pending_devices)
            self._pending_days.clear()
            self._pending_devices.clear()
        return days, devices

    def restore_pending(
        self,
        days: Mapping[str, Mapping[str, Any]],
        devices: list[tuple[str, str]],
    ) -> None:
        """Re-queue drained deltas if a SQLite flush fails."""
        with self._lock:
            for day, item in days.items():
                delta = self._pending_days[day]
                delta.chats_completed += int(item.get("chats_completed", 0))
                delta.chats_10_plus += int(item.get("chats_10_plus", 0))
                delta.messages_delivered += int(item.get("messages_delivered", 0))
                delta.reports_recorded += int(item.get("reports_recorded", 0))
                delta.msg_buckets.update(item.get("msg_buckets", {}))
                delta.wait_buckets.update(item.get("wait_buckets", {}))
            self._pending_devices.update(devices)

    def flush_to_store(self, store: Any) -> bool:
        days, devices = self.drain_pending()
        if not days and not devices:
            return False
        if not hasattr(store, "record_metrics_batch"):
            return False
        try:
            store.record_metrics_batch(days, devices, now=self._clock())
            return True
        except Exception:
            self.restore_pending(days, devices)
            raise

    def live_summary(self) -> dict[str, float | int | None]:
        with self._lock:
            msgs = sorted(self._recent_chat_messages)
            waits = sorted(self._recent_wait_seconds)
        median_msgs = _percentile_from_sorted([float(m) for m in msgs], 0.5)
        pct_10_plus = (
            round(sum(1 for m in msgs if m >= 10) / len(msgs) * 100.0, 1) if msgs else None
        )
        return {
            "sample_chats": len(msgs),
            "median_messages_per_chat": median_msgs,
            "pct_chats_10_plus": pct_10_plus,
            "wait_p50_seconds": (
                round(p50, 2) if (p50 := _percentile_from_sorted(waits, 0.5)) is not None else None
            ),
            "wait_p95_seconds": (
                round(p95, 2) if (p95 := _percentile_from_sorted(waits, 0.95)) is not None else None
            ),
        }


def query_engagement_summary(
    db: sqlite3.Connection,
    *,
    now: float | None = None,
    days: int = 7,
) -> dict[str, Any] | None:
    """Read-only 7-day engagement & health summary for the admin dashboard."""
    tables = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name IN ('daily_metrics', 'daily_device_activity')"
        ).fetchall()
    }
    if "daily_metrics" not in tables:
        return None

    current = time.time() if now is None else now
    today_dt = datetime.fromtimestamp(current, tz=UTC).date()
    today_str = today_dt.strftime("%Y-%m-%d")
    since_str = (today_dt - timedelta(days=max(1, days) - 1)).strftime("%Y-%m-%d")

    rows = db.execute(
        """SELECT chats_completed, chats_10_plus, messages_delivered, reports_recorded,
                  msg_buckets_json, wait_buckets_json
        FROM daily_metrics
        WHERE day >= ?""",
        (since_str,),
    ).fetchall()

    chats_completed = 0
    chats_10_plus = 0
    messages_delivered = 0
    reports_recorded = 0
    msg_buckets: Counter[str] = Counter()
    wait_buckets: Counter[str] = Counter()

    for row in rows:
        chats_completed += int(row["chats_completed"])
        chats_10_plus += int(row["chats_10_plus"])
        messages_delivered += int(row["messages_delivered"])
        reports_recorded += int(row["reports_recorded"])
        try:
            msg_buckets.update(json.loads(row["msg_buckets_json"] or "{}"))
        except ValueError:
            pass
        try:
            wait_buckets.update(json.loads(row["wait_buckets_json"] or "{}"))
        except ValueError:
            pass

    returning_ratio: float | None = None
    active_devices_today = 0
    if "daily_device_activity" in tables:
        prior_cutoff = (today_dt - timedelta(days=14)).strftime("%Y-%m-%d")
        active_devices_today = int(
            db.execute(
                "SELECT COUNT(*) FROM daily_device_activity WHERE day = ?",
                (today_str,),
            ).fetchone()[0]
        )
        if active_devices_today > 0:
            returning_today = int(
                db.execute(
                    """SELECT COUNT(*)
                    FROM daily_device_activity AS today
                    WHERE today.day = ?
                      AND EXISTS (
                          SELECT 1 FROM daily_device_activity AS prior
                          WHERE prior.device_hash = today.device_hash
                            AND prior.day < ?
                            AND prior.day >= ?
                      )""",
                    (today_str, today_str, prior_cutoff),
                ).fetchone()[0]
            )
            returning_ratio = round(returning_today / active_devices_today * 100.0, 1)

    pct_10_plus = (
        round(chats_10_plus / chats_completed * 100.0, 1) if chats_completed > 0 else None
    )
    report_rate_per_1k = (
        round(reports_recorded / messages_delivered * 1000.0, 2)
        if messages_delivered > 0
        else None
    )

    return {
        "window_days": days,
        "chats_completed": chats_completed,
        "messages_delivered": messages_delivered,
        "reports_recorded": reports_recorded,
        "median_messages_per_chat": _estimate_median_messages(msg_buckets),
        "pct_chats_10_plus": pct_10_plus,
        "wait_p50_seconds": _estimate_wait_percentile(wait_buckets, 0.5),
        "wait_p95_seconds": _estimate_wait_percentile(wait_buckets, 0.95),
        "report_rate_per_1k": report_rate_per_1k,
        "active_devices_today": active_devices_today,
        "returning_device_pct": returning_ratio,
    }
