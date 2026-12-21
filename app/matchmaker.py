"""Pairing logic for OnlineWStrangers.

No web framework imports. A socket is anything with an async
`send_json(frame)` method, which Starlette's WebSocket already has.
All state is in memory and disappears when the process stops.
"""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from typing import Any

from app.matching import (
    DEFAULT_MATCHING_CONFIG,
    DEFAULT_PREFERENCES,
    INTERESTS,
    MatchDecision,
    MatchingConfig,
    MatchingEngine,
    MatchingPreferences,
    shared_interests,
)


def _system(event: str, text: str) -> dict:
    return {"type": "system", "event": event, "text": text}


WAITING = _system("waiting", "Looking for a stranger...")
PARTNER_LEFT = _system("partner_left", "The stranger has left the chat.")
NO_PARTNER = _system("no_partner", "Nobody is here yet. Hang tight.")
QUEUE_COOLDOWN_TEXT = "Please wait a few seconds before searching again."

ICEBREAKERS = (
    "What tiny thing can instantly make your day better?",
    "What is a food combination you enjoy that others might find unusual?",
    "If you could instantly learn one skill, what would it be?",
    "What is a movie you can rewatch without getting bored?",
    "Which song always improves your mood?",
    "What is the funniest thing you believed as a child?",
    "If you could visit any fictional world, where would you go?",
    "What is one app you use more than you expected?",
    "What would your ideal lazy afternoon look like?",
    "What is the most interesting fact you learned recently?",
    "Would you rather explore the ocean or outer space?",
    "Would you rather have a pause button or a rewind button for your day?",
    "Would you rather always find a perfect parking spot or never wait in a queue?",
    "Would you rather speak every language or play every instrument?",
    "Would you rather have a tiny friendly dragon or a robot assistant?",
    "Would you rather travel by train across a country or sail between islands?",
    "Would you rather have endless books or endless music?",
    "Would you rather be able to teleport nearby or fly slowly?",
    "Would you rather eat only sweet food or only savoury food for a week?",
    "Would you rather watch a sunrise in the mountains or a sunset by the sea?",
    "What fictional character would make a great teammate for a quiz?",
    "What is a simple thing you are looking forward to?",
    "If you could design a new holiday, what would people celebrate?",
    "What would you name a tiny library in your neighbourhood?",
)


class Matchmaker:
    REACTIONS = {"❤️", "😂", "👍", "😮", "😢", "😡", "👎", "🎉", "💯", "🔥"}
    NEXT_LIMIT = 6

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        matching_config: MatchingConfig = DEFAULT_MATCHING_CONFIG,
        eligibility_check: Callable[[Any], Awaitable[bool]] | None = None,
    ) -> None:
        self.waiting: deque[Any] = deque()
        self.sockets: set[Any] = set()
        self.partners: dict[Any, Any] = {}
        self.preferences: dict[Any, MatchingPreferences] = {}
        self.identities: dict[Any, tuple[str | None, str | None]] = {}
        self._queued_at: dict[Any, float] = {}
        self._queue_tasks: dict[Any, asyncio.Task[None]] = {}
        self._recent_partners: dict[Any, dict[Any, float]] = {}
        self._reported_pairs: set[frozenset[Any]] = set()
        self._next_events: dict[Any, deque[float]] = {}
        self._next_cooldown_until: dict[Any, float] = {}
        self._message_ids: dict[Any, set[str]] = {}
        self._conversation_ids: dict[Any, str] = {}
        self._conversation_messages: dict[str, deque[tuple[Any, str]]] = {}
        self._clock = clock
        self._matching_engine = MatchingEngine(matching_config, clock)
        self._matching_config = matching_config
        self._eligibility_check = eligibility_check
        self.messages_total = 0
        self._recent: deque[float] = deque()  # delivery times, last 60s only

    # ---- small helpers -------------------------------------------------

    def partner_of(self, ws: Any) -> Any | None:
        return self.partners.get(ws)

    def set_eligibility_check(
        self, check: Callable[[Any], Awaitable[bool]]
    ) -> None:
        self._eligibility_check = check

    def is_waiting(self, ws: Any) -> bool:
        return ws in self.waiting

    async def _is_eligible(self, ws: Any) -> bool:
        return (
            True
            if self._eligibility_check is None
            else await self._eligibility_check(ws)
        )

    @staticmethod
    async def _send(ws: Any, frame: dict) -> bool:
        """Send one frame. Returns False if the socket is dead."""
        try:
            await ws.send_json(frame)
            return True
        except Exception:
            return False

    def _unpair(self, ws: Any) -> Any | None:
        """Break the pairing synchronously and return the old partner."""
        partner = self.partners.pop(ws, None)
        if partner is not None:
            self.partners.pop(partner, None)
            self._remember_recent_pair(ws, partner)
            self._message_ids.pop(ws, None)
            self._message_ids.pop(partner, None)
            conversation_id = self._conversation_ids.pop(ws, None)
            self._conversation_ids.pop(partner, None)
            if conversation_id is not None:
                self._conversation_messages.pop(conversation_id, None)
        return partner

    def _drop_from_queue(self, ws: Any) -> None:
        try:
            self.waiting.remove(ws)
        except ValueError:
            pass
        self._queued_at.pop(ws, None)
        task = self._queue_tasks.pop(ws, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _remember_recent_pair(self, ws: Any, partner: Any) -> None:
        expires_at = self._clock() + self._matching_config.recent_partner_seconds
        self._recent_partners.setdefault(ws, {})[partner] = expires_at
        self._recent_partners.setdefault(partner, {})[ws] = expires_at

    def _prune_recent_pairs(self, now: float) -> None:
        for ws, partners in tuple(self._recent_partners.items()):
            for partner, expires_at in tuple(partners.items()):
                if expires_at <= now:
                    partners.pop(partner, None)
            if not partners:
                self._recent_partners.pop(ws, None)

    def _pair_is_blocked(self, ws: Any, candidate: Any, now: float) -> bool:
        identity = self.identities.get(ws, (None, None))
        candidate_identity = self.identities.get(candidate, (None, None))
        same_network = identity[0] is not None and identity[0] == candidate_identity[0]
        same_device = identity[1] is not None and identity[1] == candidate_identity[1]
        recent_partner = (
            self._recent_partners.get(ws, {}).get(candidate, 0.0) > now
        )
        reported_each_other = frozenset((ws, candidate)) in self._reported_pairs
        return same_network or same_device or recent_partner or reported_each_other

    async def _connect_pair(
        self, ws: Any, partner: Any, decision: MatchDecision
    ) -> None:
        self._drop_from_queue(ws)
        self._drop_from_queue(partner)
        self.partners[ws] = partner
        self.partners[partner] = ws
        self._message_ids[ws] = set()
        self._message_ids[partner] = set()
        conversation_id = uuid.uuid4().hex
        self._conversation_ids[ws] = conversation_id
        self._conversation_ids[partner] = conversation_id
        self._conversation_messages[conversation_id] = deque(maxlen=20)

        connected = {
            **_system("connected", "You are now chatting with a stranger."),
            "shared_interests": list(decision.shared_interests),
            "match_quality": decision.quality,
        }
        await self._send(ws, connected)
        await self._send(partner, connected)
        if not decision.shared_interests:
            icebreaker = _system("icebreaker", random.choice(ICEBREAKERS))
            await self._send(ws, icebreaker)
            await self._send(partner, icebreaker)

    async def _try_pair_waiting_socket(self, ws: Any) -> bool:
        now = self._clock()
        self._prune_recent_pairs(now)
        if ws not in self.sockets:
            return False
        if self._next_cooldown_until.get(ws, 0.0) > now:
            return False
        if not await self._is_eligible(ws):
            await self.disconnect(ws)
            return False

        if ws in self.waiting:
            candidates = [candidate for candidate in self.waiting if candidate is not ws]
            queued_at_ws = self._queued_at.get(ws, now)
        else:
            candidates = list(self.waiting)
            queued_at_ws = now

        for candidate in candidates:
            if candidate not in self.sockets:
                self._drop_from_queue(candidate)
                continue
            if not await self._is_eligible(candidate):
                await self.disconnect(candidate)
                continue
            if self._pair_is_blocked(ws, candidate, now):
                continue
            decision = self._matching_engine.evaluate(
                self.preferences.get(ws, DEFAULT_PREFERENCES),
                self.preferences.get(candidate, DEFAULT_PREFERENCES),
                queued_at_ws,
                self._queued_at.get(candidate, now),
            )
            if decision is not None:
                await self._connect_pair(ws, candidate, decision)
                return True
            break
        return False

    async def _enqueue(self, ws: Any) -> None:
        # State is changed before any await so concurrent tasks never
        # see a half-made pairing.
        if ws not in self.sockets or ws in self.partners or ws in self.waiting:
            return
        now = self._clock()
        if self._next_cooldown_until.get(ws, 0.0) > now:
            await self._send_queue_cooldown(ws, self._next_cooldown_until[ws] - now)
            return
        if await self._try_pair_waiting_socket(ws):
            return
        if ws not in self.sockets:
            return
        self.waiting.append(ws)
        self._queued_at[ws] = now
        await self._send(ws, WAITING)
        self._schedule_queue_retry(ws)

    def _schedule_queue_retry(self, ws: Any) -> None:
        task = self._queue_tasks.get(ws)
        if task is not None and not task.done():
            return
        queued_at = self._queued_at.get(ws)
        if queued_at is None or ws not in self.waiting:
            return

        elapsed = max(0.0, self._clock() - queued_at)
        if elapsed < self._matching_config.strict_window_seconds:
            delay = self._matching_config.strict_window_seconds - elapsed
        elif elapsed < self._matching_config.relaxed_window_seconds:
            delay = self._matching_config.relaxed_window_seconds - elapsed
        else:
            return
        self._queue_tasks[ws] = asyncio.create_task(
            self._retry_queue_after(ws, delay)
        )

    async def _retry_queue_after(self, ws: Any, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        self._queue_tasks.pop(ws, None)
        if ws not in self.waiting:
            return
        await self._try_pair_waiting_socket(ws)
        if ws in self.waiting:
            self._schedule_queue_retry(ws)

    async def _send_queue_cooldown(self, ws: Any, retry_after: float) -> None:
        await self._send(
            ws,
            {
                **_system("queue_cooldown", QUEUE_COOLDOWN_TEXT),
                "retry_after": max(1, int(retry_after + 0.999)),
            },
        )

    # ---- public API ----------------------------------------------------

    async def connect(
        self,
        ws: Any,
        *,
        preferences: MatchingPreferences = DEFAULT_PREFERENCES,
        network_hash: str | None = None,
        device_hash: str | None = None,
    ) -> None:
        if ws in self.sockets:
            return
        self.sockets.add(ws)
        self.preferences[ws] = preferences
        self.identities[ws] = (network_hash, device_hash)
        self._next_events[ws] = deque()
        await self._enqueue(ws)

    async def set_preferences(
        self, ws: Any, preferences: MatchingPreferences
    ) -> None:
        if ws not in self.sockets:
            return
        self.preferences[ws] = preferences
        if ws in self.waiting:
            await self._try_pair_waiting_socket(ws)

    def mark_reported_pair(self, reporter: Any, reported: Any) -> None:
        if reporter in self.sockets and reported in self.sockets and reporter is not reported:
            self._reported_pairs.add(frozenset((reporter, reported)))

    async def next_partner(self, ws: Any) -> None:
        if ws not in self.sockets:
            return
        now = self._clock()
        cooldown_until = self._next_cooldown_until.get(ws, 0.0)
        if cooldown_until > now:
            await self._send_queue_cooldown(ws, cooldown_until - now)
            return
        self._next_cooldown_until.pop(ws, None)

        attempts = self._next_events.setdefault(ws, deque())
        while attempts and now - attempts[0] >= self._matching_config.next_window_seconds:
            attempts.popleft()
        attempts.append(now)
        if len(attempts) > self.NEXT_LIMIT:
            attempts.clear()
            self._drop_from_queue(ws)
            partner = self._unpair(ws)
            if partner is not None:
                await self._send(partner, PARTNER_LEFT)
            cooldown = self._matching_config.next_cooldown_seconds
            self._next_cooldown_until[ws] = now + cooldown
            await self._send_queue_cooldown(ws, cooldown)
            return

        self._drop_from_queue(ws)
        partner = self._unpair(ws)
        if partner is not None:
            await self._send(partner, PARTNER_LEFT)
        await self._enqueue(ws)

    async def disconnect(self, ws: Any) -> None:
        """Safe to call more than once for the same socket."""
        if ws not in self.sockets:
            return
        self.sockets.discard(ws)
        self._drop_from_queue(ws)
        partner = self._unpair(ws)
        if partner is not None:
            await self._send(partner, PARTNER_LEFT)
        self.preferences.pop(ws, None)
        self.identities.pop(ws, None)
        self._next_events.pop(ws, None)
        self._next_cooldown_until.pop(ws, None)
        self._recent_partners.pop(ws, None)
        for recent in self._recent_partners.values():
            recent.pop(ws, None)
        self._queue_tasks.pop(ws, None)
        self._reported_pairs = {
            pair for pair in self._reported_pairs if ws not in pair
        }

    def has_message(self, ws: Any, message_id: str) -> bool:
        return message_id in self._message_ids.get(ws, set())

    def report_context(self, ws: Any) -> tuple[Any, str, list[dict[str, str]]] | None:
        partner = self.partners.get(ws)
        conversation_id = self._conversation_ids.get(ws)
        if partner is None or conversation_id is None:
            return None
        messages = self._conversation_messages.get(conversation_id, ())
        snapshot = [
            {
                "sender": "reporter" if sender is ws else "reported",
                "text": text,
            }
            for sender, text in messages
        ]
        return partner, conversation_id, snapshot

    async def relay(
        self,
        ws: Any,
        text: str,
        message_id: str | None = None,
        reply_to: str | None = None,
    ) -> bool:
        partner = self.partners.get(ws)
        if partner is None:
            await self._send(ws, NO_PARTNER)
            return False

        frame = {"type": "msg", "text": text}
        if message_id is not None:
            frame["message_id"] = message_id
        if reply_to is not None:
            frame["reply_to"] = reply_to

        if not await self._send(partner, frame):
            await self.disconnect(partner)  # also tells ws the partner left
            return False
        if message_id is not None:
            self._message_ids.setdefault(ws, set()).add(message_id)
            self._message_ids.setdefault(partner, set()).add(message_id)
        conversation_id = self._conversation_ids.get(ws)
        if conversation_id is not None:
            self._conversation_messages[conversation_id].append((ws, text))
        self._count_message()
        return True

    async def react(
        self,
        ws: Any,
        message_id: str,
        emoji: str,
        active: bool,
    ) -> bool:
        partner = self.partners.get(ws)
        if (
            partner is None
            or emoji not in self.REACTIONS
            or message_id not in self._message_ids.get(ws, set())
        ):
            return False

        frame = {
            "type": "reaction",
            "message_id": message_id,
            "emoji": emoji,
            "active": active,
        }
        if not await self._send(ws, {**frame, "actor": "mine"}):
            await self.disconnect(ws)
            return False
        if not await self._send(partner, {**frame, "actor": "theirs"}):
            await self.disconnect(partner)
            return False
        return True

    async def typing(self, ws: Any) -> None:
        """Forward a typing event to the partner only. Dropped if no partner."""
        partner = self.partners.get(ws)
        if partner is None:
            return
        if not await self._send(partner, {"type": "typing"}):
            await self.disconnect(partner)

    # ---- live numbers --------------------------------------------------

    def _prune(self, now: float) -> None:
        while self._recent and now - self._recent[0] >= 60.0:
            self._recent.popleft()

    def _count_message(self) -> None:
        now = self._clock()
        self._prune(now)
        self._recent.append(now)
        self.messages_total += 1

    def stats(self) -> dict[str, int | dict[str, int]]:
        """Return aggregate live counts without connection or identity data."""
        self._prune(self._clock())
        active_users = set(self.waiting) | set(self.partners)
        interest_totals: Counter[str] = Counter()
        for ws in active_users:
            interest_totals.update(
                set(self.preferences.get(ws, DEFAULT_PREFERENCES).interests)
            )
        return {
            "online": len(self.sockets),
            "people_online": len(self.sockets),
            "chatting": len(self.partners),
            "waiting": len(self.waiting),
            "interest_counts": {
                interest: interest_totals[interest]
                for interest in INTERESTS
                if interest_totals[interest] >= 3
            },
            "messages_total": self.messages_total,
            "messages_per_minute": len(self._recent),
        }
