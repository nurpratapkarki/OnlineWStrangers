from __future__ import annotations

import sqlite3

from .ip import ip_key


def _hash_ip_values(db: sqlite3.Connection, table: str) -> None:
    for (ip,) in db.execute(f"SELECT DISTINCT ip FROM {table} WHERE ip IS NOT NULL").fetchall():
        db.execute(f"UPDATE {table} SET ip = ? WHERE ip = ?", (ip_key(ip), ip))


def _hash_legacy_bans(db: sqlite3.Connection) -> None:
    bans: dict[str, tuple[int, float]] = {}
    for ip, violations, banned_until in db.execute(
        "SELECT ip, violations, banned_until FROM ip_moderation"
    ):
        key = ip_key(ip)
        previous = bans.get(key)
        bans[key] = (
            max(int(violations), previous[0]) if previous else int(violations),
            max(float(banned_until), previous[1]) if previous else float(banned_until),
        )

    db.execute("DELETE FROM ip_moderation")
    db.executemany(
        "INSERT INTO ip_moderation (ip, violations, banned_until) VALUES (?, ?, ?)",
        ((ip, violations, banned_until) for ip, (violations, banned_until) in bans.items()),
    )


def _hash_unique_ip_rows(db: sqlite3.Connection, table: str, value_column: str) -> None:
    rows: dict[str, tuple[float | None, float]] = {}
    for ip, value, updated_at in db.execute(
        f"SELECT ip, {value_column}, updated_at FROM {table} WHERE ip IS NOT NULL"
    ):
        key = ip_key(ip)
        previous = rows.get(key)
        merged_value = (
            max(value for value in (value, previous[0]) if value is not None)
            if value is not None or (previous and previous[0] is not None)
            else None
        )
        rows[key] = (
            merged_value,
            max(float(updated_at), previous[1]) if previous else float(updated_at),
        )

    db.execute(f"DELETE FROM {table}")
    db.executemany(
        f"INSERT INTO {table} (ip, {value_column}, updated_at) VALUES (?, ?, ?)",
        ((ip, value, updated_at) for ip, (value, updated_at) in rows.items()),
    )


def initialize_schema(db: sqlite3.Connection, now: float) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY, applied_at REAL NOT NULL)""")
    # Kept as a read-compatible legacy table so an upgrade does
    # not discard pre-existing bans while new records use the
    # normalized moderation_bans table below.
    db.execute("""CREATE TABLE IF NOT EXISTS ip_moderation (
                ip TEXT PRIMARY KEY, violations INTEGER NOT NULL,
                banned_until REAL NOT NULL)""")
    # Preserve the old table and add columns rather than rewriting it.
    db.execute("""CREATE TABLE IF NOT EXISTS message_events (
                id INTEGER PRIMARY KEY, ip TEXT NOT NULL,
                event_type TEXT NOT NULL DEFAULT 'accepted', fingerprint TEXT,
                occurred_at REAL NOT NULL)""")
    columns = {row["name"] for row in db.execute("PRAGMA table_info(message_events)")}
    if "event_type" not in columns:
        db.execute(
            "ALTER TABLE message_events ADD COLUMN event_type TEXT NOT NULL DEFAULT 'accepted'"
        )
    if "fingerprint" not in columns:
        db.execute("ALTER TABLE message_events ADD COLUMN fingerprint TEXT")
    # Do not use executescript here: sqlite3 implicitly commits
    # before it runs one, which would weaken migration atomicity.
    for statement in [
        "\n                CREATE INDEX IF NOT EXISTS message_events_ip_type_time\n                  ON message_events (ip, event_type, occurred_at)",
        "\n                CREATE INDEX IF NOT EXISTS message_events_ip_fingerprint_time\n                  ON message_events (ip, fingerprint, occurred_at)",
        "\n                CREATE INDEX IF NOT EXISTS message_events_time ON message_events (occurred_at)",
        "\n                CREATE TABLE IF NOT EXISTS connection_events (\n                  id INTEGER PRIMARY KEY, ip TEXT NOT NULL, event_type TEXT NOT NULL, occurred_at REAL NOT NULL)",
        "\n                CREATE INDEX IF NOT EXISTS connection_events_ip_type_time\n                  ON connection_events (ip, event_type, occurred_at)",
        "\n                CREATE INDEX IF NOT EXISTS connection_events_time ON connection_events (occurred_at)",
        "\n                CREATE TABLE IF NOT EXISTS moderation_violations (\n                  id INTEGER PRIMARY KEY, ip TEXT NOT NULL, event_type TEXT NOT NULL,\n                  reason TEXT NOT NULL, occurred_at REAL NOT NULL)",
        "\n                CREATE INDEX IF NOT EXISTS violations_ip_time ON moderation_violations (ip, occurred_at)",
        "\n                CREATE TABLE IF NOT EXISTS ip_moderation_state (\n                  ip TEXT PRIMARY KEY, cooldown_until REAL, updated_at REAL NOT NULL)",
        "\n                CREATE TABLE IF NOT EXISTS moderation_bans (\n                  id INTEGER PRIMARY KEY, ip TEXT NOT NULL, starts_at REAL NOT NULL, ends_at REAL,\n                  reason TEXT NOT NULL, source TEXT NOT NULL, created_at REAL NOT NULL,\n                  revoked_at REAL, expired_logged_at REAL)",
        "\n                CREATE INDEX IF NOT EXISTS bans_ip_active ON moderation_bans (ip, revoked_at, ends_at)",
        "\n                CREATE TABLE IF NOT EXISTS moderation_audit_events (\n                  event_id TEXT PRIMARY KEY, ip TEXT NOT NULL, event_type TEXT NOT NULL,\n                  reason TEXT NOT NULL, occurred_at REAL NOT NULL, duration REAL,\n                  source TEXT NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}')",
        "\n                CREATE INDEX IF NOT EXISTS audit_ip_time ON moderation_audit_events (ip, occurred_at)",
        "\n                CREATE INDEX IF NOT EXISTS audit_time ON moderation_audit_events (occurred_at)",
        "\n                CREATE TABLE IF NOT EXISTS suspicion_scores (\n                  ip TEXT PRIMARY KEY, score REAL NOT NULL, updated_at REAL NOT NULL)",
        "\n            ",
    ]:
        if statement.strip():
            db.execute(statement)
    db.execute("INSERT OR IGNORE INTO schema_migrations VALUES (?, ?)", (1, now))

    # Version 2: hash existing IP identities before new writes use hashed keys.
    if db.execute("SELECT 1 FROM schema_migrations WHERE version = 2").fetchone() is None:
        _hash_legacy_bans(db)
        _hash_unique_ip_rows(db, "ip_moderation_state", "cooldown_until")
        _hash_unique_ip_rows(db, "suspicion_scores", "score")
        for table in (
            "message_events",
            "connection_events",
            "moderation_violations",
            "moderation_bans",
            "moderation_audit_events",
        ):
            _hash_ip_values(db, table)
        db.execute("INSERT INTO schema_migrations VALUES (?, ?)", (2, now))

    # Version 3: identify whether each moderation row refers to a network or
    # device key. ALTER TABLE preserves existing moderation history.
    if db.execute("SELECT 1 FROM schema_migrations WHERE version = 3").fetchone() is None:
        for table in (
            "moderation_bans",
            "moderation_violations",
            "moderation_audit_events",
        ):
            columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
            if "identity_kind" not in columns:
                db.execute(
                    f"ALTER TABLE {table} ADD COLUMN identity_kind TEXT NOT NULL DEFAULT 'network'"
                )
            if "incident_id" not in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN incident_id TEXT")
        db.execute("INSERT INTO schema_migrations VALUES (?, ?)", (3, now))

    if db.execute("SELECT 1 FROM schema_migrations WHERE version = 4").fetchone() is None:
        db.execute(
            """CREATE TABLE moderation_reports (
                report_id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                category TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                low_trust INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'open',
                priority TEXT NOT NULL DEFAULT 'normal'
            )"""
        )
        db.execute(
            """CREATE TABLE moderation_report_identities (
                report_id TEXT NOT NULL REFERENCES moderation_reports(report_id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK (role IN ('reporter', 'reported')),
                identity_kind TEXT NOT NULL CHECK (identity_kind IN ('network', 'device')),
                ip TEXT NOT NULL,
                PRIMARY KEY (report_id, role, identity_kind)
            )"""
        )
        db.execute(
            """CREATE INDEX report_identities_lookup
            ON moderation_report_identities (role, identity_kind, ip, report_id)"""
        )
        db.execute(
            """CREATE INDEX reports_queue
            ON moderation_reports (status, priority, created_at)"""
        )
        db.execute("INSERT INTO schema_migrations VALUES (?, ?)", (4, now))

    if db.execute("SELECT 1 FROM schema_migrations WHERE version = 5").fetchone() is None:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(moderation_reports)")}
        if "preserved_at" not in columns:
            db.execute("ALTER TABLE moderation_reports ADD COLUMN preserved_at REAL")
        if "snapshot_deleted_at" not in columns:
            db.execute("ALTER TABLE moderation_reports ADD COLUMN snapshot_deleted_at REAL")
        if "evidence_ciphertext" not in columns:
            db.execute("ALTER TABLE moderation_reports ADD COLUMN evidence_ciphertext TEXT")
        db.execute(
            """CREATE INDEX IF NOT EXISTS reports_retention
            ON moderation_reports (created_at, preserved_at)"""
        )
        db.execute("INSERT INTO schema_migrations VALUES (?, ?)", (5, now))

    if db.execute("SELECT 1 FROM schema_migrations WHERE version = 6").fetchone() is None:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(connection_events)")}
        if "identity_kind" not in columns:
            db.execute(
                "ALTER TABLE connection_events "
                "ADD COLUMN identity_kind TEXT NOT NULL DEFAULT 'network'"
            )
        if "incident_id" not in columns:
            db.execute("ALTER TABLE connection_events ADD COLUMN incident_id TEXT")
        db.execute(
            """CREATE INDEX IF NOT EXISTS connection_events_identity_ip_time
            ON connection_events (identity_kind, ip, occurred_at)"""
        )
        db.execute("INSERT INTO schema_migrations VALUES (?, ?)", (6, now))

    if db.execute("SELECT 1 FROM schema_migrations WHERE version = 7").fetchone() is None:
        db.execute(
            """CREATE TABLE IF NOT EXISTS daily_metrics (
                day TEXT PRIMARY KEY,
                chats_completed INTEGER NOT NULL DEFAULT 0,
                chats_10_plus INTEGER NOT NULL DEFAULT 0,
                messages_delivered INTEGER NOT NULL DEFAULT 0,
                reports_recorded INTEGER NOT NULL DEFAULT 0,
                msg_buckets_json TEXT NOT NULL DEFAULT '{}',
                wait_buckets_json TEXT NOT NULL DEFAULT '{}',
                updated_at REAL NOT NULL
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS daily_device_activity (
                day TEXT NOT NULL,
                device_hash TEXT NOT NULL,
                PRIMARY KEY (day, device_hash)
            )"""
        )
        db.execute(
            """CREATE INDEX IF NOT EXISTS daily_device_activity_day
            ON daily_device_activity (day)"""
        )
        db.execute("INSERT INTO schema_migrations VALUES (?, ?)", (7, now))
