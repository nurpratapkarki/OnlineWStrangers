"""Persistent, privacy-conscious moderation for OnlineWStrangers.

The module deliberately keeps SQLite access synchronous and short-lived. FastAPI
handlers call it for small indexed transactions only; operational database
connections close when their transaction completes.
"""

from __future__ import annotations

from .config import (
    BAN_DURATIONS,
    ENGLISH_BLOCKED_TERMS,
    ENGLISH_WARNING_TERMS,
    MESSAGE_RULES,
    NEPALI_BLOCKED_TERMS,
    NEPALI_WARNING_TERMS,
    ModerationConfig,
)
from .engine import ModerationEngine
from .filtering import _HOMOGLYPHS as _HOMOGLYPHS
from .filtering import _REPEATED_ASCII as _REPEATED_ASCII
from .filtering import (
    MessageFilter,
    contains_blocked_term,
    contains_warning_term,
)
from .filtering import _fingerprint as _fingerprint
from .filtering import _is_word_character as _is_word_character
from .filtering import _normalise_for_filter as _normalise_for_filter
from .filtering import _rule_pattern as _rule_pattern
from .ip import _trusted_networks as _trusted_networks
from .ip import canonicalize_ip, resolve_client_ip
from .models import FilterResult, ModerationDecision, RateLimitResult, ViolationResult
from .store import ModerationStorageError, ModerationStore

__all__ = [
    "BAN_DURATIONS",
    "ENGLISH_BLOCKED_TERMS",
    "ENGLISH_WARNING_TERMS",
    "MESSAGE_RULES",
    "NEPALI_BLOCKED_TERMS",
    "NEPALI_WARNING_TERMS",
    "FilterResult",
    "MessageFilter",
    "ModerationConfig",
    "ModerationDecision",
    "ModerationEngine",
    "ModerationStorageError",
    "ModerationStore",
    "RateLimitResult",
    "ViolationResult",
    "canonicalize_ip",
    "contains_blocked_term",
    "contains_warning_term",
    "resolve_client_ip",
]
