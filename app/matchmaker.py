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
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.activities import DEFAULT_ACTIVITY_CONFIG, ActivityConfig, ActivityController
from app.matching import (
    DEFAULT_MATCHING_CONFIG,
    DEFAULT_PREFERENCES,
    INTERESTS,
    MatchDecision,
    MatchingConfig,
    MatchingEngine,
    MatchingPreferences,
    resolve_active_event,
    resolve_active_mode,
)
from app.metrics import MetricsCollector
from app.rematch import RematchStore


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


ReportedPairKey = frozenset[tuple[str, str]]


@dataclass(slots=True)
class RoomSession:
    """Active 1:1 conversation state owned by the Matchmaker."""

    conversation_id: str
    ws_a: Any
    ws_b: Any
    started_at: float
    active_mode: str
    shared_interests: tuple[str, ...]
    match_quality: str
    event_id: str | None = None
    message_ids: set[str] = field(default_factory=set)
    messages: deque[tuple[Any, str]] = field(default_factory=lambda: deque(maxlen=20))
    message_count: int = 0
    messages_by_ws: dict[Any, int] = field(default_factory=dict)
    timers: list[asyncio.Task[None]] = field(default_factory=list)
    had_moderation_warning: set[Any] = field(default_factory=set)
    activity: Any = None
    speed_chat: Any = None
    pomodoro: Any = None
    rematch_votes: set[Any] = field(default_factory=set)
    rematch_code: str | None = None
    is_rematch: bool = False

    def partner_of(self, ws: Any) -> Any | None:
        if ws is self.ws_a:
            return self.ws_b
        if ws is self.ws_b:
            return self.ws_a
        return None

    def cancel_timers(self) -> None:
        current = asyncio.current_task()
        for task in self.timers:
            if not task.done() and task is not current:
                task.cancel()
        self.timers.clear()


class Matchmaker:
    REACTIONS = frozenset({"❤️", "😂", "👍", "😮", "😢"})
    NEXT_LIMIT = 6

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        matching_config: MatchingConfig = DEFAULT_MATCHING_CONFIG,
        eligibility_check: Callable[[Any], Awaitable[bool]] | None = None,
        activity_config: ActivityConfig = DEFAULT_ACTIVITY_CONFIG,
        rematch_store: RematchStore | None = None,
        metrics: MetricsCollector | None = None,
    ) -> None:
        self.waiting: deque[Any] = deque()
        self.sockets: set[Any] = set()
        self.partners: dict[Any, Any] = {}
        self.rooms: dict[str, RoomSession] = {}
        self._room_by_ws: dict[Any, RoomSession] = {}
        self.preferences: dict[Any, MatchingPreferences] = {}
        self.identities: dict[Any, tuple[str | None, str | None]] = {}
        self._queued_at: dict[Any, float] = {}
        self._queue_tasks: dict[Any, asyncio.Task[None]] = {}
        self._recent_partners: dict[Any, dict[Any, float]] = {}
        self._reported_pairs: dict[ReportedPairKey, float] = {}
        self._next_events: dict[Any, deque[float]] = {}
        self._next_cooldown_until: dict[Any, float] = {}
        self._clock = clock
        self._matching_engine = MatchingEngine(matching_config, clock)
        self._matching_config = matching_config
        self._eligibility_check = eligibility_check
        self._rematch = rematch_store or RematchStore(clock=clock)
        self._metrics = metrics
        self._activities = ActivityController(
            send=self._send,
            is_room_active=self._is_room_active,
            on_speed_chat_split=self._on_speed_chat_split,
            clock=clock,
            config=activity_config,
        )
        self.messages_total = 0
        self._recent: deque[float] = deque()  # delivery times, last 60s only

    # ---- small helpers -------------------------------------------------

    @property
    def _conversation_messages(self) -> dict[str, deque[tuple[Any, str]]]:
        return {cid: room.messages for cid, room in self.rooms.items()}

    def partner_of(self, ws: Any) -> Any | None:
        return self.partners.get(ws)

    def room_of(self, ws: Any) -> RoomSession | None:
        return self._room_by_ws.get(ws)

    def set_eligibility_check(self, check: Callable[[Any], Awaitable[bool]]) -> None:
        self._eligibility_check = check

    def is_waiting(self, ws: Any) -> bool:
        return ws in self.waiting

    async def _is_eligible(self, ws: Any) -> bool:
        return True if self._eligibility_check is None else await self._eligibility_check(ws)

    @staticmethod
    async def _send(ws: Any, frame: dict) -> bool:
        """Send one frame. Returns False if the socket is dead."""
        try:
            await ws.send_json(frame)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _is_room_active(self, room: RoomSession) -> bool:
        return self.rooms.get(room.conversation_id) is room

    async def _on_speed_chat_split(self, room: RoomSession, next_requester: Any | None) -> None:
        if not self._is_room_active(room):
            return
        self._unpair(room.ws_a)
        if next_requester is not None and next_requester in self.sockets:
            await self._enqueue(next_requester)

    def _unpair(self, ws: Any) -> Any | None:
        """Break the pairing synchronously and return the old partner."""
        partner = self.partners.pop(ws, None)
        if partner is not None:
            self.partners.pop(partner, None)
            self._remember_recent_pair(ws, partner)
            room = self._room_by_ws.pop(ws, None)
            partner_room = self._room_by_ws.pop(partner, None)
            active_room = room or partner_room
            if active_room is not None:
                self._activities.cleanup_room(active_room)
                active_room.cancel_timers()
                self.rooms.pop(active_room.conversation_id, None)
                if self._metrics is not None:
                    self._metrics.record_chat_completed(active_room.message_count)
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

    def _prune_reported_pairs(self, now: float) -> None:
        for pair, expires_at in tuple(self._reported_pairs.items()):
            if expires_at <= now:
                self._reported_pairs.pop(pair, None)

    def _reported_pair_key_and_ttl(self, ws_a: Any, ws_b: Any) -> tuple[ReportedPairKey, float]:
        net_a, dev_a = self.identities.get(ws_a, (None, None))
        net_b, dev_b = self.identities.get(ws_b, (None, None))
        if dev_a is not None and dev_b is not None:
            return (
                frozenset((("device", dev_a), ("device", dev_b))),
                self._matching_config.reported_pair_ttl_seconds,
            )
        if net_a is not None and net_b is not None:
            return (
                frozenset((("network", net_a), ("network", net_b))),
                self._matching_config.reported_network_pair_ttl_seconds,
            )
        return (
            frozenset((("ws", str(id(ws_a))), ("ws", str(id(ws_b))))),
            self._matching_config.reported_pair_ttl_seconds,
        )

    def _is_reported_pair(self, ws: Any, candidate: Any, now: float) -> bool:
        net_a, dev_a = self.identities.get(ws, (None, None))
        net_b, dev_b = self.identities.get(candidate, (None, None))
        keys: list[ReportedPairKey] = []
        if dev_a is not None and dev_b is not None:
            keys.append(frozenset((("device", dev_a), ("device", dev_b))))
        if (dev_a is None or dev_b is None) and net_a is not None and net_b is not None:
            keys.append(frozenset((("network", net_a), ("network", net_b))))
        keys.append(frozenset((("ws", str(id(ws))), ("ws", str(id(candidate))))))
        return any(self._reported_pairs.get(key, 0.0) > now for key in keys)

    def _pair_is_blocked(self, ws: Any, candidate: Any, now: float) -> bool:
        identity = self.identities.get(ws, (None, None))
        candidate_identity = self.identities.get(candidate, (None, None))
        same_network = identity[0] is not None and identity[0] == candidate_identity[0]
        same_device = identity[1] is not None and identity[1] == candidate_identity[1]
        recent_partner = self._recent_partners.get(ws, {}).get(candidate, 0.0) > now
        reported_each_other = self._is_reported_pair(ws, candidate, now)
        return same_network or same_device or recent_partner or reported_each_other

    async def _connect_pair(
        self,
        ws: Any,
        partner: Any,
        decision: MatchDecision,
        *,
        is_rematch: bool = False,
    ) -> None:
        now = self._clock()
        if not is_rematch and self._metrics is not None:
            for participant in (ws, partner):
                queued_at = self._queued_at.get(participant)
                wait = max(0.0, now - queued_at) if queued_at is not None else 0.0
                self._metrics.record_match_wait(wait)

        self._drop_from_queue(ws)
        self._drop_from_queue(partner)
        self.partners[ws] = partner
        self.partners[partner] = ws
        conversation_id = uuid.uuid4().hex
        prefs_a = self.preferences.get(ws, DEFAULT_PREFERENCES)
        prefs_b = self.preferences.get(partner, DEFAULT_PREFERENCES)
        active_mode = resolve_active_mode(prefs_a, prefs_b)
        active_event = None if is_rematch else resolve_active_event(prefs_a, prefs_b)
        room = RoomSession(
            conversation_id=conversation_id,
            ws_a=ws,
            ws_b=partner,
            started_at=now,
            active_mode=active_mode,
            shared_interests=decision.shared_interests,
            match_quality=decision.quality,
            event_id=active_event,
            is_rematch=is_rematch,
        )
        self.rooms[conversation_id] = room
        self._room_by_ws[ws] = room
        self._room_by_ws[partner] = room

        connected: dict[str, Any] = {
            **_system(
                "connected",
                (
                    "You reconnected in your rematch room."
                    if is_rematch
                    else "You are now chatting with a stranger."
                ),
            ),
            "shared_interests": list(decision.shared_interests),
            "match_quality": decision.quality,
            "active_mode": active_mode,
        }
        if active_event is not None:
            connected["event_id"] = active_event
        if is_rematch:
            connected["rematch"] = True
        await self._send(ws, connected)
        await self._send(partner, connected)
        if not is_rematch and not decision.shared_interests:
            icebreaker = _system("icebreaker", random.choice(ICEBREAKERS))
            await self._send(ws, icebreaker)
            await self._send(partner, icebreaker)
        await self._activities.on_room_connected(room)

    async def _try_pair_waiting_socket(self, ws: Any) -> bool:
        now = self._clock()
        self._prune_recent_pairs(now)
        self._prune_reported_pairs(now)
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

        if not self._matching_config.allow_best_match_scan:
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

        best: tuple[tuple[int, int, float], Any, MatchDecision] | None = None
        for candidate in candidates:
            if candidate not in self.sockets or candidate not in self.waiting:
                self._drop_from_queue(candidate)
                continue
            if not await self._is_eligible(candidate):
                await self.disconnect(candidate)
                continue
            if ws not in self.sockets or ws in self.partners:
                return False
            if self._pair_is_blocked(ws, candidate, now):
                continue
            candidate_queued_at = self._queued_at.get(candidate, now)
            decision = self._matching_engine.evaluate(
                self.preferences.get(ws, DEFAULT_PREFERENCES),
                self.preferences.get(candidate, DEFAULT_PREFERENCES),
                queued_at_ws,
                candidate_queued_at,
            )
            if decision is None:
                continue
            in_fallback = int(
                now - candidate_queued_at >= self._matching_config.relaxed_window_seconds
            )
            rank = (in_fallback, decision.score, -candidate_queued_at)
            if best is None or rank > best[0]:
                best = (rank, candidate, decision)

        if best is None:
            return False
        _, best_candidate, best_decision = best
        if (
            ws not in self.sockets
            or ws in self.partners
            or best_candidate not in self.sockets
            or best_candidate not in self.waiting
        ):
            return False
        await self._connect_pair(ws, best_candidate, best_decision)
        return True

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
        self._queue_tasks[ws] = asyncio.create_task(self._retry_queue_after(ws, delay))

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
        room_code: str | None = None,
    ) -> None:
        if ws in self.sockets:
            return
        self.sockets.add(ws)
        self.preferences[ws] = preferences
        self.identities[ws] = (network_hash, device_hash)
        self._next_events[ws] = deque()
        if room_code is not None:
            await self.join_rematch(ws, room_code)
            return
        await self._enqueue(ws)

    def prune_rematch_codes(self) -> int:
        return self._rematch.prune()

    async def handle_rematch(
        self,
        ws: Any,
        action: str,
        code: str | None = None,
    ) -> bool:
        if ws not in self.sockets:
            return False
        if action == "join":
            return await self.join_rematch(ws, code)

        room = self._room_by_ws.get(ws)
        partner = room.partner_of(ws) if room is not None else None
        if room is None or partner is None:
            await self._send(ws, NO_PARTNER)
            return False

        if action in {"request", "accept"}:
            if room.rematch_code is not None:
                invite = self._rematch.get(room.rematch_code)
                if invite is not None:
                    remaining = max(1, int(invite.expires_at - self._clock()))
                    await self._send(
                        ws,
                        {
                            "type": "rematch",
                            "event": "created",
                            "code": invite.code,
                            "expires_in": remaining,
                        },
                    )
                    return True

            if ws in room.rematch_votes:
                return True
            room.rematch_votes.add(ws)

            if partner not in room.rematch_votes:
                await self._send(ws, {"type": "rematch", "event": "requested"})
                await self._send(partner, {"type": "rematch", "event": "offered"})
                return True

            invite = self._rematch.create(room.conversation_id)
            room.rematch_code = invite.code
            created = {
                "type": "rematch",
                "event": "created",
                "code": invite.code,
                "expires_in": max(1, int(invite.expires_at - self._clock())),
            }
            await self._send(room.ws_a, created)
            await self._send(room.ws_b, created)
            return True

        if action == "decline":
            room.rematch_votes.clear()
            return True

        return False

    async def join_rematch(self, ws: Any, raw_code: object) -> bool:
        if ws not in self.sockets:
            return False
        now = self._clock()
        self._prune_reported_pairs(now)
        if not await self._is_eligible(ws):
            await self.disconnect(ws)
            return False

        invite = self._rematch.get(raw_code)
        if invite is None:
            await self._send(
                ws,
                {
                    "type": "rematch",
                    "event": "error",
                    "text": "That rematch code is invalid or expired.",
                },
            )
            return False

        if ws in self.waiting:
            self._drop_from_queue(ws)
        if ws in self.partners:
            old_partner = self._unpair(ws)
            if old_partner is not None:
                await self._send(old_partner, PARTNER_LEFT)

        waiting_ws = invite.waiting_ws
        if waiting_ws is ws:
            return True

        if waiting_ws is not None:
            if waiting_ws not in self.sockets or not await self._is_eligible(waiting_ws):
                self._rematch.leave_waiting(waiting_ws)
                if waiting_ws in self.sockets:
                    await self.disconnect(waiting_ws)
                waiting_ws = None

        if waiting_ws is None:
            self._rematch.set_waiting(invite.code, ws)
            await self._send(
                ws,
                {
                    **_system("waiting", "Waiting for your friend to join this rematch room..."),
                    "rematch": True,
                    "code": invite.code,
                },
            )
            return True

        _, dev_a = self.identities.get(ws, (None, None))
        _, dev_b = self.identities.get(waiting_ws, (None, None))
        same_device = dev_a is not None and dev_a == dev_b
        if same_device or self._is_reported_pair(ws, waiting_ws, now):
            await self._send(
                ws,
                {
                    "type": "rematch",
                    "event": "error",
                    "text": "Unable to join that rematch room.",
                },
            )
            return False

        self._rematch.consume(invite.code)
        decision = MatchDecision(
            score=50,
            shared_interests=(),
            quality="great",
            relaxation_stage="strict",
            language_conflict=False,
        )
        await self._connect_pair(ws, waiting_ws, decision, is_rematch=True)
        return True

    async def set_preferences(self, ws: Any, preferences: MatchingPreferences) -> None:
        if ws not in self.sockets:
            return
        self.preferences[ws] = preferences
        if ws in self.waiting:
            await self._try_pair_waiting_socket(ws)

    def mark_reported_pair(self, reporter: Any, reported: Any) -> None:
        if reporter in self.sockets and reported in self.sockets and reporter is not reported:
            now = self._clock()
            self._prune_reported_pairs(now)
            key, ttl = self._reported_pair_key_and_ttl(reporter, reported)
            if ttl > 0:
                self._reported_pairs[key] = max(self._reported_pairs.get(key, 0.0), now + ttl)
            room = self._room_by_ws.get(reporter)
            if room is not None:
                self._rematch.revoke_for_conversation(room.conversation_id)
                if room.rematch_code is not None:
                    self._rematch.revoke_code(room.rematch_code)
                    room.rematch_code = None
                room.rematch_votes.clear()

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
            self._rematch.leave_waiting(ws)
            partner = self._unpair(ws)
            if partner is not None:
                await self._send(partner, PARTNER_LEFT)
            cooldown = self._matching_config.next_cooldown_seconds
            self._next_cooldown_until[ws] = now + cooldown
            await self._send_queue_cooldown(ws, cooldown)
            return

        self._drop_from_queue(ws)
        self._rematch.leave_waiting(ws)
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
        self._rematch.leave_waiting(ws)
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
        ws_marker = ("ws", str(id(ws)))
        self._reported_pairs = {
            pair: expires_at
            for pair, expires_at in self._reported_pairs.items()
            if ws_marker not in pair
        }

    def has_message(self, ws: Any, message_id: str) -> bool:
        room = self._room_by_ws.get(ws)
        return room is not None and message_id in room.message_ids

    def report_context(self, ws: Any) -> tuple[Any, str, list[dict[str, str]]] | None:
        room = self._room_by_ws.get(ws)
        if room is None:
            return None
        partner = room.partner_of(ws)
        if partner is None:
            return None
        snapshot = [
            {
                "sender": "reporter" if sender is ws else "reported",
                "text": text,
            }
            for sender, text in room.messages
        ]
        return partner, room.conversation_id, snapshot

    async def relay(
        self,
        ws: Any,
        text: str,
        message_id: str | None = None,
        reply_to: str | None = None,
    ) -> bool:
        room = self._room_by_ws.get(ws)
        partner = room.partner_of(ws) if room is not None else None
        if room is None or partner is None:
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
            room.message_ids.add(message_id)
        room.messages.append((ws, text))
        room.message_count += 1
        room.messages_by_ws[ws] = room.messages_by_ws.get(ws, 0) + 1
        self._count_message()
        return True

    async def react(
        self,
        ws: Any,
        message_id: str,
        emoji: str,
        active: bool,
    ) -> bool:
        room = self._room_by_ws.get(ws)
        partner = room.partner_of(ws) if room is not None else None
        if (
            room is None
            or partner is None
            or emoji not in self.REACTIONS
            or message_id not in room.message_ids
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

    def record_activity_text(self, ws: Any, text: str) -> None:
        """Append user-authored activity text to the room's report evidence buffer."""
        room = self._room_by_ws.get(ws)
        if room is not None and text:
            room.messages.append((ws, text))

    async def handle_activity(
        self,
        ws: Any,
        mode: str,
        action: str,
        payload: Mapping[str, Any] | None = None,
    ) -> bool:
        """Dispatch an in-room activity action (games, Speed Chat)."""
        room = self._room_by_ws.get(ws)
        if room is None:
            await self._send(ws, NO_PARTNER)
            return False
        return await self._activities.handle(room, ws, mode, action, payload or {})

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
        if self._metrics is not None:
            self._metrics.record_message_delivered()

    def event_counts(self) -> dict[str, dict[str, int]]:
        """Return live waiting and chatting counts grouped by event_id."""
        waiting_counts: Counter[str] = Counter()
        chatting_counts: Counter[str] = Counter()
        for ws in self.waiting:
            event_id = self.preferences.get(ws, DEFAULT_PREFERENCES).event_id
            if event_id:
                waiting_counts[event_id] += 1
        for ws in self.partners:
            event_id = self.preferences.get(ws, DEFAULT_PREFERENCES).event_id
            if event_id:
                chatting_counts[event_id] += 1
        all_ids = set(waiting_counts) | set(chatting_counts)
        return {
            event_id: {
                "waiting": waiting_counts[event_id],
                "chatting": chatting_counts[event_id],
                "active": waiting_counts[event_id] + chatting_counts[event_id],
            }
            for event_id in all_ids
        }

    def stats(self) -> dict[str, int | dict[str, int]]:
        """Return aggregate live counts without connection or identity data."""
        self._prune(self._clock())
        active_users = set(self.waiting) | set(self.partners)
        interest_totals: Counter[str] = Counter()
        for ws in active_users:
            interest_totals.update(set(self.preferences.get(ws, DEFAULT_PREFERENCES).interests))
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
