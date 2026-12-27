"""In-memory single-use rematch invite store for anonymous continuity."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# Unambiguous Crockford Base32 alphabet (omits I, L, O, U).
_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
_ALLOWED_CHARS = frozenset(_ALPHABET)
_CODE_LENGTH = 8
DEFAULT_REMATCH_TTL_SECONDS = 24 * 60 * 60
DEFAULT_MAX_REMATCH_CODES = 5000


def normalize_rematch_code(raw: object) -> str | None:
    """Normalize a user-entered rematch code to XXXX-XXXX, or return None."""
    if not isinstance(raw, str):
        return None
    compact = "".join(ch for ch in raw.strip().upper() if ch not in {"-", " ", "_"})
    if len(compact) != _CODE_LENGTH or any(ch not in _ALLOWED_CHARS for ch in compact):
        return None
    return f"{compact[:4]}-{compact[4:]}"


def _generate_code() -> str:
    chars = "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LENGTH))
    return f"{chars[:4]}-{chars[4:]}"


@dataclass(slots=True)
class RematchInvite:
    code: str
    origin_conversation_id: str
    created_at: float
    expires_at: float
    waiting_ws: Any | None = None
    consumed: bool = False


class RematchStore:
    """Bounded, TTL-enforced store for single-use rematch room codes."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl_seconds: float = DEFAULT_REMATCH_TTL_SECONDS,
        max_codes: int = DEFAULT_MAX_REMATCH_CODES,
    ) -> None:
        if ttl_seconds <= 0 or max_codes <= 0:
            raise ValueError("ttl_seconds and max_codes must be positive")
        self._clock = clock
        self._ttl_seconds = ttl_seconds
        self._max_codes = max_codes
        self._invites: dict[str, RematchInvite] = {}
        self._by_conversation: dict[str, str] = {}
        self._code_by_waiting_ws: dict[Any, str] = {}

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    def prune(self, now: float | None = None) -> int:
        current = self._clock() if now is None else now
        removed = 0
        for code, invite in tuple(self._invites.items()):
            if invite.consumed or invite.expires_at <= current:
                self._remove_invite(code)
                removed += 1
        return removed

    def _remove_invite(self, code: str) -> None:
        invite = self._invites.pop(code, None)
        if invite is None:
            return
        if self._by_conversation.get(invite.origin_conversation_id) == code:
            self._by_conversation.pop(invite.origin_conversation_id, None)
        if invite.waiting_ws is not None:
            self._code_by_waiting_ws.pop(invite.waiting_ws, None)

    def create(self, conversation_id: str) -> RematchInvite:
        now = self._clock()
        self.prune(now)

        existing_code = self._by_conversation.get(conversation_id)
        if existing_code is not None:
            existing = self._invites.get(existing_code)
            if existing is not None and not existing.consumed and existing.expires_at > now:
                return existing

        # Evict oldest unwaited invite if capacity is reached.
        while len(self._invites) >= self._max_codes:
            oldest_code = next(iter(self._invites))
            self._remove_invite(oldest_code)

        code = _generate_code()
        while code in self._invites:
            code = _generate_code()

        invite = RematchInvite(
            code=code,
            origin_conversation_id=conversation_id,
            created_at=now,
            expires_at=now + self._ttl_seconds,
        )
        self._invites[code] = invite
        self._by_conversation[conversation_id] = code
        return invite

    def get(self, raw_code: object) -> RematchInvite | None:
        code = normalize_rematch_code(raw_code)
        if code is None:
            return None
        now = self._clock()
        invite = self._invites.get(code)
        if invite is None or invite.consumed or invite.expires_at <= now:
            if invite is not None:
                self._remove_invite(code)
            return None
        return invite

    def set_waiting(self, code: str, ws: Any) -> bool:
        invite = self.get(code)
        if invite is None or invite.waiting_ws is not None:
            return False
        self.leave_waiting(ws)
        invite.waiting_ws = ws
        self._code_by_waiting_ws[ws] = invite.code
        return True

    def leave_waiting(self, ws: Any) -> str | None:
        code = self._code_by_waiting_ws.pop(ws, None)
        if code is None:
            return None
        invite = self._invites.get(code)
        if invite is not None and invite.waiting_ws is ws:
            invite.waiting_ws = None
        return code

    def is_waiting(self, ws: Any) -> bool:
        return ws in self._code_by_waiting_ws

    def consume(self, code: str) -> RematchInvite | None:
        invite = self.get(code)
        if invite is None:
            return None
        invite.consumed = True
        self._remove_invite(invite.code)
        return invite

    def revoke_for_conversation(self, conversation_id: str) -> bool:
        code = self._by_conversation.get(conversation_id)
        if code is None:
            return False
        self._remove_invite(code)
        return True

    def revoke_code(self, raw_code: object) -> bool:
        code = normalize_rematch_code(raw_code)
        if code is None or code not in self._invites:
            return False
        self._remove_invite(code)
        return True

    def active_count(self) -> int:
        self.prune()
        return len(self._invites)
