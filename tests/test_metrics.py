import sqlite3
from datetime import UTC, datetime, timedelta

from app.metrics import MetricsCollector, query_engagement_summary
from app.moderation import ModerationStore


def test_metrics_collector_flushes_aggregates_and_computes_dashboard_summary(tmp_path):
    day1 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC).timestamp()
    day2 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC).timestamp()
    now = [day1]

    store = ModerationStore(tmp_path / "mod.sqlite3", clock=lambda: now[0])
    collector = MetricsCollector(clock=lambda: now[0])

    # Day 1 activity
    collector.record_device_seen("dev_hash_1")
    collector.record_device_seen("dev_hash_2")
    collector.record_match_wait(0.5)
    collector.record_match_wait(2.5)
    for _ in range(12):
        collector.record_message_delivered()
    collector.record_chat_completed(12)
    collector.record_chat_completed(2)
    assert collector.flush_to_store(store) is True
    assert collector.flush_to_store(store) is False

    # Day 2 activity: dev_hash_1 returns, dev_hash_3 is new.
    now[0] = day2
    collector.record_device_seen("dev_hash_1")
    collector.record_device_seen("dev_hash_1")  # deduped in memory
    collector.record_device_seen("dev_hash_3")
    collector.record_match_wait(8.0)
    for _ in range(18):
        collector.record_message_delivered()
    collector.record_chat_completed(15)
    collector.record_report()
    assert collector.flush_to_store(store) is True

    with sqlite3.connect(tmp_path / "mod.sqlite3") as db:
        db.row_factory = sqlite3.Row
        summary = query_engagement_summary(db, now=day2, days=7)

    assert summary is not None
    assert summary["chats_completed"] == 3
    assert summary["messages_delivered"] == 30
    assert summary["reports_recorded"] == 1
    assert summary["pct_chats_10_plus"] == 66.7
    assert summary["report_rate_per_1k"] == 33.33
    assert summary["active_devices_today"] == 2
    assert summary["returning_device_pct"] == 50.0
    assert summary["wait_p50_seconds"] is not None
    assert summary["wait_p95_seconds"] is not None
    store.close()


def test_metrics_retention_prunes_old_device_activity_and_metrics(tmp_path):
    start = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    now = [start.timestamp()]
    store = ModerationStore(tmp_path / "mod.sqlite3", clock=lambda: now[0])
    collector = MetricsCollector(clock=lambda: now[0])

    collector.record_device_seen("old_device_hash")
    collector.record_chat_completed(5)
    collector.flush_to_store(store)

    # After 20 days: daily_device_activity (>14d) is pruned, daily_metrics (<90d) stays.
    now[0] = (start + timedelta(days=20)).timestamp()
    deleted = store.cleanup_expired_data()
    assert deleted["daily_device_activity"] == 1
    assert deleted["daily_metrics"] == 0

    # After 100 days: daily_metrics (>90d) is also pruned.
    now[0] = (start + timedelta(days=100)).timestamp()
    deleted_late = store.cleanup_expired_data()
    assert deleted_late["daily_metrics"] == 1
    store.close()
