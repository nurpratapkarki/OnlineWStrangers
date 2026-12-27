import sqlite3

from app.moderation import (
    _HOMOGLYPHS,
    _REPEATED_ASCII,
    BAN_DURATIONS,
    ENGLISH_BLOCKED_TERMS,
    ENGLISH_WARNING_TERMS,
    MESSAGE_RULES,
    NEPALI_BLOCKED_TERMS,
    NEPALI_WARNING_TERMS,
    FilterResult,
    MessageFilter,
    ModerationConfig,
    ModerationDecision,
    ModerationEngine,
    ModerationStorageError,
    ModerationStore,
    RateLimitResult,
    ViolationResult,
    _fingerprint,
    _is_word_character,
    _normalise_for_filter,
    _rule_pattern,
    _trusted_networks,
    canonicalize_ip,
    contains_blocked_term,
    contains_warning_term,
    resolve_client_ip,
)


def test_original_moderation_import_surface_remains_available():
    legacy_symbols = (
        BAN_DURATIONS,
        ENGLISH_BLOCKED_TERMS,
        ENGLISH_WARNING_TERMS,
        FilterResult,
        MESSAGE_RULES,
        MessageFilter,
        ModerationConfig,
        ModerationDecision,
        ModerationEngine,
        ModerationStorageError,
        ModerationStore,
        NEPALI_BLOCKED_TERMS,
        NEPALI_WARNING_TERMS,
        RateLimitResult,
        ViolationResult,
        _HOMOGLYPHS,
        _REPEATED_ASCII,
        _fingerprint,
        _is_word_character,
        _normalise_for_filter,
        _rule_pattern,
        _trusted_networks,
        canonicalize_ip,
        contains_blocked_term,
        contains_warning_term,
        resolve_client_ip,
    )

    assert len(legacy_symbols) == 26


def test_moderation_store_creates_exact_schema_objects(tmp_path):
    database = tmp_path / "moderation.sqlite3"
    ModerationStore(database)

    with sqlite3.connect(database) as connection:
        schema_objects = set(
            connection.execute(
                "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'index')"
            )
        )

    assert schema_objects == {
        ("index", "audit_ip_time"),
        ("index", "audit_time"),
        ("index", "bans_ip_active"),
        ("index", "connection_events_ip_type_time"),
        ("index", "connection_events_identity_ip_time"),
        ("index", "connection_events_time"),
        ("index", "daily_device_activity_day"),
        ("index", "message_events_ip_fingerprint_time"),
        ("index", "message_events_ip_type_time"),
        ("index", "message_events_time"),
        ("index", "sqlite_autoindex_daily_device_activity_1"),
        ("index", "sqlite_autoindex_daily_metrics_1"),
        ("index", "sqlite_autoindex_ip_moderation_1"),
        ("index", "sqlite_autoindex_ip_moderation_state_1"),
        ("index", "sqlite_autoindex_moderation_audit_events_1"),
        ("index", "sqlite_autoindex_moderation_report_identities_1"),
        ("index", "sqlite_autoindex_moderation_reports_1"),
        ("index", "sqlite_autoindex_suspicion_scores_1"),
        ("index", "report_identities_lookup"),
        ("index", "reports_queue"),
        ("index", "reports_retention"),
        ("index", "violations_ip_time"),
        ("table", "connection_events"),
        ("table", "daily_device_activity"),
        ("table", "daily_metrics"),
        ("table", "ip_moderation"),
        ("table", "ip_moderation_state"),
        ("table", "message_events"),
        ("table", "moderation_audit_events"),
        ("table", "moderation_bans"),
        ("table", "moderation_report_identities"),
        ("table", "moderation_reports"),
        ("table", "moderation_violations"),
        ("table", "schema_migrations"),
        ("table", "suspicion_scores"),
    }
