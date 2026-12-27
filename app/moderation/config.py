from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

# Kept importable for existing deployments. Prefer ModerationConfig for new code.
ENGLISH_WARNING_TERMS = ("crap", "damn", "fuck", "fucking", "shit")
ENGLISH_BLOCKED_TERMS = (
    "asshole",
    "bastard",
    "bitch",
    "bullshit",
    "fuck you",
    "go die",
    "kill yourself",
    "motherfucker",
)
NEPALI_WARNING_TERMS: tuple[str, ...] = ()
NEPALI_BLOCKED_TERMS: tuple[str, ...] = ()

# Compatibility constants; policy is configured through ModerationConfig.
MESSAGE_RULES = ((5, 5.0), (40, 60.0))
BAN_DURATIONS = {2: 10 * 60, 3: 10 * 60 * 60, 4: 14 * 24 * 60 * 60}


@dataclass(frozen=True)
class ModerationConfig:
    """All policy knobs in one place; durations are in seconds."""

    warning_terms: tuple[str, ...] = ENGLISH_WARNING_TERMS + NEPALI_WARNING_TERMS
    blocked_terms: tuple[str, ...] = ENGLISH_BLOCKED_TERMS + NEPALI_BLOCKED_TERMS
    max_message_length: int = 2_000
    max_filter_input: int = 2_000
    message_burst_limit: int = 5
    message_burst_window: float = 5.0
    messages_per_minute: int = 40
    minute_window: float = 60.0
    duplicate_limit: int = 5
    duplicate_window: float = 60.0
    connection_limit: int = 20
    connection_window: float = 60.0
    cooldown_after_rejections: int = 3
    cooldown_rejection_window: float = 60.0
    cooldown_duration: float = 60.0
    violation_window: float = 30 * 24 * 60 * 60
    # (minimum violations in the rolling window, ban duration)
    ban_escalation: tuple[tuple[int, float], ...] = (
        (2, 10 * 60),
        (3, 10 * 60 * 60),
        (4, 14 * 24 * 60 * 60),
    )
    extended_ban_duration: float | None = 14 * 24 * 60 * 60
    suspicious_score_threshold: float = 6.0
    suspicious_obfuscation_weight: float = 2.0
    suspicious_repeated_chars_weight: float = 1.0
    suspicious_rate_rejection_weight: float = 1.0
    suspicious_blocked_attempt_weight: float = 2.0
    suspicion_decay_window: float = 24 * 60 * 60
    retention_seconds: float = 30 * 24 * 60 * 60
    cleanup_interval: float = 60 * 60
    busy_timeout_ms: int = 5_000
    trusted_proxy_networks: tuple[str, ...] = ()

    @classmethod
    def from_environment(cls, environ: Mapping[str, str]) -> ModerationConfig:
        """Read deployment-safe settings; malformed numeric values use defaults."""

        def terms(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
            value = environ.get(name)
            if value is None:
                return default
            return tuple(part.strip() for part in value.split(",") if part.strip())

        def number(name: str, default: int) -> int:
            try:
                value = int(environ.get(name, default))
                return value if value > 0 else default
            except (TypeError, ValueError):
                return default

        default = cls()
        proxies = tuple(
            value.strip()
            for value in environ.get("ONLINEWSTRANGERS_TRUSTED_PROXIES", "").split(",")
            if value.strip()
        )
        return cls(
            warning_terms=terms("ONLINEWSTRANGERS_WARNING_TERMS", default.warning_terms),
            blocked_terms=terms("ONLINEWSTRANGERS_BLOCKED_TERMS", default.blocked_terms),
            max_message_length=number(
                "ONLINEWSTRANGERS_MAX_MESSAGE_LENGTH", default.max_message_length
            ),
            max_filter_input=number("ONLINEWSTRANGERS_MAX_FILTER_INPUT", default.max_filter_input),
            message_burst_limit=number("ONLINEWSTRANGERS_BURST_LIMIT", default.message_burst_limit),
            messages_per_minute=number(
                "ONLINEWSTRANGERS_MESSAGES_PER_MINUTE", default.messages_per_minute
            ),
            duplicate_limit=number("ONLINEWSTRANGERS_DUPLICATE_LIMIT", default.duplicate_limit),
            connection_limit=number("ONLINEWSTRANGERS_CONNECTION_LIMIT", default.connection_limit),
            trusted_proxy_networks=proxies,
        )
