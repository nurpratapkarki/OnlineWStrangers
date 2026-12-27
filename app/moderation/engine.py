from __future__ import annotations

import re

from .config import ModerationConfig
from .filtering import MessageFilter, _fingerprint
from .models import ModerationDecision
from .privacy_filter import contains_sensitive_content
from .store import ModerationStore

_DEVICE_ID_RE = re.compile(r"[A-Za-z0-9_-]{16,128}")


def clean_device_id(device_id: str | None) -> str | None:
    """Accept only a sane-looking id. Anything else is treated as 'no device'."""

    if isinstance(device_id, str) and _DEVICE_ID_RE.fullmatch(device_id):
        return device_id
    return None


_clean_device_id = clean_device_id


class ModerationEngine:
    """Policy orchestration used by the HTTP/WebSocket lifecycle."""

    def __init__(self, store: ModerationStore, config: ModerationConfig | None = None) -> None:
        self.store = store
        self.config = config or store.config
        self.filter = MessageFilter(self.config.warning_terms, self.config.blocked_terms)

    def check_ban(self, ip: str, device_id: str | None = None) -> ModerationDecision | None:
        device_id = _clean_device_id(device_id)
        if device_id is None:
            until = self.store.active_ban_until(ip)
        else:
            until = self.store.active_ban_until_for(ip, device_id)
        if until is None:
            return None
        if until == float("inf"):
            return ModerationDecision(False, banned=True, reason="banned")
        return ModerationDecision(
            False,
            banned=True,
            reason="banned",
            retry_after=max(1.0, until - self.store.clock()),
        )

    def check_connection(self, ip: str, device_id: str | None = None) -> ModerationDecision:
        device_id = _clean_device_id(device_id)
        ban = self.check_ban(ip, device_id)
        if ban is not None:
            return ban
        rate = self.store.check_connection(ip, device_id)
        return ModerationDecision(
            rate.allowed,
            rate_limited=not rate.allowed,
            reason=rate.reason,
            retry_after=rate.retry_after,
        )

    def evaluate_message(
        self, ip: str, text: str, device_id: str | None = None
    ) -> ModerationDecision:
        """Evaluate content first, then persistent anti-spam controls.

        Warning terms remain deliverable until a ban triggers. Blocked terms are
        never deliverable. Audits and rate data contain no full message content.
        """

        device_id = _clean_device_id(device_id)
        ban = self.check_ban(ip, device_id)
        if ban is not None:
            return ban
        if not isinstance(text, str) or not text:
            return ModerationDecision(False, blocked=True, reason="invalid_message")
        if len(text) > self.config.max_message_length:
            return ModerationDecision(False, blocked=True, reason="message_too_long")
        if len(text) > self.config.max_filter_input:
            return ModerationDecision(False, blocked=True, reason="filter_input_too_long")
        if contains_sensitive_content(text):
            return ModerationDecision(
                False,
                warning=True,
                blocked=True,
                reason="sensitive_info",
            )
        filtered = self.filter.evaluate(text)
        review = False
        if filtered.blocked or filtered.warning or filtered.suspicious:
            review = self.store.record_suspicion(ip, filtered)
        if filtered.blocked:
            violation = self.store.record_violation_detail(
                ip, "blocked_term", _fingerprint(text), device_id=device_id
            )
            retry = (
                0.0
                if violation.banned_until is None
                else max(1.0, violation.banned_until - self.store.clock())
            )
            return ModerationDecision(
                False,
                warning=violation.banned_until is None,
                blocked=True,
                banned=violation.banned_until is not None,
                reason="blocked_term",
                retry_after=retry,
                violation_count=violation.count,
                review_required=review or violation.review_required,
            )
        if filtered.warning:
            rate = self.store.check_message(ip, text)
            if not rate.allowed:
                return ModerationDecision(
                    False,
                    rate_limited=True,
                    reason=rate.reason,
                    retry_after=rate.retry_after,
                    review_required=review,
                )
            violation = self.store.record_violation_detail(ip, "warning_term", device_id=device_id)
            # Preserve established UX: this frame delivers, then a resulting
            # escalation closes the session if required.
            return ModerationDecision(
                True,
                warning=True,
                banned=violation.banned_until is not None,
                reason="warning_term",
                retry_after=0.0
                if violation.banned_until is None
                else max(1.0, violation.banned_until - self.store.clock()),
                violation_count=violation.count,
                review_required=review or violation.review_required,
            )
        rate = self.store.check_message(ip, text)
        return ModerationDecision(
            rate.allowed,
            rate_limited=not rate.allowed,
            reason=rate.reason,
            retry_after=rate.retry_after,
            review_required=review,
        )
