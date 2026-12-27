"""Server-driven state machines for Speed Chat, Would You Rather, and Quick Trivia."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .data import TRIVIA_QUESTIONS, WYR_PROMPTS, TriviaQuestion, WyrPrompt


@dataclass(frozen=True, slots=True)
class ActivityConfig:
    speed_chat_duration_seconds: float = 180.0
    speed_chat_warning_seconds: float = 30.0
    speed_chat_vote_timeout_seconds: float = 20.0
    trivia_rounds: int = 5
    trivia_question_seconds: float = 15.0
    trivia_between_rounds_seconds: float = 2.5

    def __post_init__(self) -> None:
        if (
            self.speed_chat_duration_seconds <= 0
            or self.speed_chat_warning_seconds < 0
            or self.speed_chat_vote_timeout_seconds <= 0
        ):
            raise ValueError("speed chat timing settings must be valid")
        if (
            self.trivia_rounds <= 0
            or self.trivia_question_seconds <= 0
            or self.trivia_between_rounds_seconds < 0
        ):
            raise ValueError("trivia settings must be valid")


DEFAULT_ACTIVITY_CONFIG = ActivityConfig()


@dataclass(slots=True)
class SpeedChatState:
    phase: str  # "running" | "voting" | "extended" | "ended"
    started_at: float
    ends_at: float
    votes: dict[Any, str] = field(default_factory=dict)
    timer_task: asyncio.Task[None] | None = None

    def cancel_timer(self) -> None:
        current = asyncio.current_task()
        if (
            self.timer_task is not None
            and not self.timer_task.done()
            and self.timer_task is not current
        ):
            self.timer_task.cancel()
        self.timer_task = None


@dataclass(slots=True)
class WyrState:
    round_num: int
    prompt: WyrPrompt
    votes: dict[Any, str] = field(default_factory=dict)
    used_ids: set[str] = field(default_factory=set)
    revealed: bool = False


@dataclass(slots=True)
class TriviaState:
    questions: list[TriviaQuestion]
    round_index: int = 0
    answers: dict[Any, int] = field(default_factory=dict)
    scores: dict[Any, int] = field(default_factory=dict)
    round_revealed: bool = False
    finished: bool = False
    timer_task: asyncio.Task[None] | None = None

    @property
    def current_question(self) -> TriviaQuestion:
        return self.questions[self.round_index]

    def cancel_timer(self) -> None:
        current = asyncio.current_task()
        if (
            self.timer_task is not None
            and not self.timer_task.done()
            and self.timer_task is not current
        ):
            self.timer_task.cancel()
        self.timer_task = None


def _activity_frame(mode: str, event: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "activity",
        "mode": mode,
        "event": event,
        "payload": payload,
    }


class ActivityController:
    """Manages interactive activity state for Matchmaker rooms."""

    def __init__(
        self,
        *,
        send: Callable[[Any, dict[str, Any]], Awaitable[bool]],
        is_room_active: Callable[[Any], bool],
        on_speed_chat_split: Callable[[Any, Any | None], Awaitable[None]],
        clock: Callable[[], float] = time.monotonic,
        config: ActivityConfig = DEFAULT_ACTIVITY_CONFIG,
        rng: random.Random | None = None,
    ) -> None:
        self._send = send
        self._is_room_active = is_room_active
        self._on_speed_chat_split = on_speed_chat_split
        self._clock = clock
        self._config = config
        self._rng = rng or random.Random()

    async def on_room_connected(self, room: Any) -> None:
        if room.active_mode == "speed_chat":
            await self.start_speed_chat(room)

    def cleanup_room(self, room: Any) -> None:
        if room.speed_chat is not None:
            room.speed_chat.cancel_timer()
            room.speed_chat = None
        if isinstance(room.activity, TriviaState):
            room.activity.cancel_timer()
        room.activity = None

    async def handle(
        self,
        room: Any,
        ws: Any,
        mode: str,
        action: str,
        payload: Mapping[str, Any],
    ) -> bool:
        if mode == "wyr":
            return await self._handle_wyr(room, ws, action, payload)
        if mode == "trivia":
            return await self._handle_trivia(room, ws, action, payload)
        if mode == "speed_chat":
            return await self._handle_speed_chat(room, ws, action, payload)
        return False

    # ---- Would You Rather ----------------------------------------------

    def _draw_wyr_prompt(self, used_ids: set[str]) -> WyrPrompt:
        available = [p for p in WYR_PROMPTS if p.prompt_id not in used_ids]
        if not available:
            used_ids.clear()
            available = list(WYR_PROMPTS)
        prompt = self._rng.choice(available)
        used_ids.add(prompt.prompt_id)
        return prompt

    async def _handle_wyr(
        self,
        room: Any,
        ws: Any,
        action: str,
        payload: Mapping[str, Any],
    ) -> bool:
        if action in {"start", "next"}:
            if isinstance(room.activity, TriviaState):
                room.activity.cancel_timer()
            if isinstance(room.activity, WyrState):
                used = room.activity.used_ids
                round_num = room.activity.round_num + 1
            else:
                used = set()
                round_num = 1
            prompt = self._draw_wyr_prompt(used)
            room.activity = WyrState(round_num=round_num, prompt=prompt, used_ids=used)
            frame = _activity_frame(
                "wyr",
                "prompt",
                {
                    "round": round_num,
                    "prompt_id": prompt.prompt_id,
                    "option_a": prompt.option_a,
                    "option_b": prompt.option_b,
                },
            )
            await self._send(room.ws_a, frame)
            await self._send(room.ws_b, frame)
            return True

        if action == "vote":
            state = room.activity
            choice = payload.get("choice")
            if (
                not isinstance(state, WyrState)
                or state.revealed
                or choice not in {"a", "b"}
                or ws in state.votes
            ):
                return False
            prompt_id = payload.get("prompt_id")
            if prompt_id is not None and prompt_id != state.prompt.prompt_id:
                return False

            state.votes[ws] = choice
            partner = room.partner_of(ws)
            if partner is None:
                return False

            if partner not in state.votes:
                await self._send(
                    ws,
                    _activity_frame(
                        "wyr",
                        "voted",
                        {
                            "prompt_id": state.prompt.prompt_id,
                            "your_choice": choice,
                        },
                    ),
                )
                await self._send(
                    partner,
                    _activity_frame(
                        "wyr",
                        "partner_voted",
                        {"prompt_id": state.prompt.prompt_id},
                    ),
                )
                return True

            state.revealed = True
            choice_a = state.votes[room.ws_a]
            choice_b = state.votes[room.ws_b]
            matched = choice_a == choice_b
            for target, mine, theirs in (
                (room.ws_a, choice_a, choice_b),
                (room.ws_b, choice_b, choice_a),
            ):
                await self._send(
                    target,
                    _activity_frame(
                        "wyr",
                        "reveal",
                        {
                            "prompt_id": state.prompt.prompt_id,
                            "your_choice": mine,
                            "partner_choice": theirs,
                            "matched": matched,
                            "option_a": state.prompt.option_a,
                            "option_b": state.prompt.option_b,
                        },
                    ),
                )
            return True

        return False

    # ---- Quick Trivia --------------------------------------------------

    async def _handle_trivia(
        self,
        room: Any,
        ws: Any,
        action: str,
        payload: Mapping[str, Any],
    ) -> bool:
        if action == "start":
            if isinstance(room.activity, TriviaState):
                room.activity.cancel_timer()
            count = min(self._config.trivia_rounds, len(TRIVIA_QUESTIONS))
            questions = self._rng.sample(TRIVIA_QUESTIONS, k=count)
            state = TriviaState(
                questions=questions,
                scores={room.ws_a: 0, room.ws_b: 0},
            )
            room.activity = state
            await self._start_trivia_round(room, state)
            return True

        if action == "answer":
            state = room.activity
            choice = payload.get("choice")
            if (
                not isinstance(state, TriviaState)
                or state.finished
                or state.round_revealed
                or isinstance(choice, bool)
                or not isinstance(choice, int)
                or not 0 <= choice < 4
                or ws in state.answers
            ):
                return False
            question_id = payload.get("question_id")
            if question_id is not None and question_id != state.current_question.question_id:
                return False

            state.answers[ws] = choice
            partner = room.partner_of(ws)
            if partner is None:
                return False

            if partner not in state.answers:
                await self._send(
                    ws,
                    _activity_frame(
                        "trivia",
                        "answered",
                        {
                            "question_id": state.current_question.question_id,
                            "your_choice": choice,
                        },
                    ),
                )
                await self._send(
                    partner,
                    _activity_frame(
                        "trivia",
                        "partner_answered",
                        {"question_id": state.current_question.question_id},
                    ),
                )
                return True

            await self._finish_trivia_round(room, state)
            return True

        return False

    async def _start_trivia_round(self, room: Any, state: TriviaState) -> None:
        if not self._is_room_active(room) or room.activity is not state:
            return
        state.cancel_timer()
        state.answers.clear()
        state.round_revealed = False
        question = state.current_question
        timeout_sec = max(1, round(self._config.trivia_question_seconds))
        frame = _activity_frame(
            "trivia",
            "question",
            {
                "round": state.round_index + 1,
                "total_rounds": len(state.questions),
                "question_id": question.question_id,
                "category": question.category,
                "question": question.question,
                "options": list(question.options),
                "timeout_sec": timeout_sec,
            },
        )
        await self._send(room.ws_a, frame)
        await self._send(room.ws_b, frame)
        round_index = state.round_index
        task = asyncio.create_task(self._trivia_round_timeout(room, state, round_index))
        state.timer_task = task
        room.timers[:] = [t for t in room.timers if not t.done()]
        room.timers.append(task)

    async def _trivia_round_timeout(self, room: Any, state: TriviaState, round_index: int) -> None:
        try:
            await asyncio.sleep(self._config.trivia_question_seconds)
        except asyncio.CancelledError:
            return
        if (
            not self._is_room_active(room)
            or room.activity is not state
            or state.finished
            or state.round_revealed
            or state.round_index != round_index
        ):
            return
        await self._finish_trivia_round(room, state)

    async def _finish_trivia_round(self, room: Any, state: TriviaState) -> None:
        if state.round_revealed:
            return
        state.round_revealed = True
        state.cancel_timer()

        question = state.current_question
        for participant in (room.ws_a, room.ws_b):
            if state.answers.get(participant) == question.correct_index:
                state.scores[participant] = state.scores.get(participant, 0) + 1

        is_last = state.round_index + 1 >= len(state.questions)
        if is_last:
            state.finished = True

        score_a = state.scores.get(room.ws_a, 0)
        score_b = state.scores.get(room.ws_b, 0)
        for target, partner, my_score, their_score in (
            (room.ws_a, room.ws_b, score_a, score_b),
            (room.ws_b, room.ws_a, score_b, score_a),
        ):
            result_payload: dict[str, Any] = {
                "round": state.round_index + 1,
                "total_rounds": len(state.questions),
                "question_id": question.question_id,
                "correct_index": question.correct_index,
                "your_choice": state.answers.get(target),
                "partner_choice": state.answers.get(partner),
                "your_score": my_score,
                "partner_score": their_score,
                "finished": is_last,
            }
            if is_last:
                if my_score > their_score:
                    result_payload["winner"] = "you"
                elif their_score > my_score:
                    result_payload["winner"] = "stranger"
                else:
                    result_payload["winner"] = "tie"
            await self._send(target, _activity_frame("trivia", "round_result", result_payload))

        if not is_last:
            task = asyncio.create_task(self._advance_trivia_after_pause(room, state))
            state.timer_task = task
            room.timers[:] = [t for t in room.timers if not t.done()]
            room.timers.append(task)

    async def _advance_trivia_after_pause(self, room: Any, state: TriviaState) -> None:
        try:
            await asyncio.sleep(self._config.trivia_between_rounds_seconds)
        except asyncio.CancelledError:
            return
        if not self._is_room_active(room) or room.activity is not state or state.finished:
            return
        state.round_index += 1
        await self._start_trivia_round(room, state)

    # ---- Speed Chat ----------------------------------------------------

    async def start_speed_chat(self, room: Any) -> bool:
        if room.speed_chat is not None and room.speed_chat.phase in {"running", "voting"}:
            return False
        now = self._clock()
        duration = self._config.speed_chat_duration_seconds
        state = SpeedChatState(
            phase="running",
            started_at=now,
            ends_at=now + duration,
        )
        room.speed_chat = state
        frame = _activity_frame(
            "speed_chat",
            "started",
            {
                "duration_sec": max(1, round(duration)),
                "remaining_sec": max(1, round(duration)),
            },
        )
        await self._send(room.ws_a, frame)
        await self._send(room.ws_b, frame)
        task = asyncio.create_task(self._run_speed_chat_timer(room, state))
        state.timer_task = task
        room.timers[:] = [t for t in room.timers if not t.done()]
        room.timers.append(task)
        return True

    async def _handle_speed_chat(
        self,
        room: Any,
        ws: Any,
        action: str,
        payload: Mapping[str, Any],
    ) -> bool:
        if action == "start":
            return await self.start_speed_chat(room)

        if action == "vote":
            state = room.speed_chat
            choice = payload.get("choice")
            if (
                state is None
                or state.phase != "voting"
                or choice not in {"keep", "next"}
                or ws in state.votes
            ):
                return False

            state.votes[ws] = choice
            partner = room.partner_of(ws)
            if partner is None:
                return False

            if choice == "next":
                state.phase = "ended"
                state.cancel_timer()
                await self._end_speed_chat(room, next_requester=ws)
                return True

            if partner not in state.votes:
                await self._send(
                    ws,
                    _activity_frame(
                        "speed_chat",
                        "vote_recorded",
                        {"choice": "keep"},
                    ),
                )
                await self._send(
                    partner,
                    _activity_frame(
                        "speed_chat",
                        "partner_voted",
                        {},
                    ),
                )
                return True

            # Both participants voted "keep".
            state.phase = "extended"
            state.cancel_timer()
            extended = _activity_frame(
                "speed_chat",
                "extended",
                {"text": "You both chose to keep chatting! The timer has been removed."},
            )
            await self._send(room.ws_a, extended)
            await self._send(room.ws_b, extended)
            return True

        return False

    async def _run_speed_chat_timer(self, room: Any, state: SpeedChatState) -> None:
        duration = self._config.speed_chat_duration_seconds
        warning = self._config.speed_chat_warning_seconds
        try:
            if 0 < warning < duration:
                await asyncio.sleep(duration - warning)
                if (
                    not self._is_room_active(room)
                    or room.speed_chat is not state
                    or state.phase != "running"
                ):
                    return
                warn_frame = _activity_frame(
                    "speed_chat",
                    "warning",
                    {"remaining_sec": max(1, round(warning))},
                )
                await self._send(room.ws_a, warn_frame)
                await self._send(room.ws_b, warn_frame)
                await asyncio.sleep(warning)
            else:
                await asyncio.sleep(duration)

            if (
                not self._is_room_active(room)
                or room.speed_chat is not state
                or state.phase != "running"
            ):
                return

            state.phase = "voting"
            timeout_sec = max(1, round(self._config.speed_chat_vote_timeout_seconds))
            vote_frame = _activity_frame(
                "speed_chat",
                "vote_open",
                {"timeout_sec": timeout_sec},
            )
            await self._send(room.ws_a, vote_frame)
            await self._send(room.ws_b, vote_frame)

            await asyncio.sleep(self._config.speed_chat_vote_timeout_seconds)
        except asyncio.CancelledError:
            return

        if (
            not self._is_room_active(room)
            or room.speed_chat is not state
            or state.phase != "voting"
        ):
            return
        state.phase = "ended"
        state.timer_task = None
        await self._end_speed_chat(room, next_requester=None)

    async def _end_speed_chat(self, room: Any, *, next_requester: Any | None) -> None:
        ended = _activity_frame(
            "speed_chat",
            "ended",
            {"text": "Speed Chat ended. Press Next to meet someone new."},
        )
        for target in (room.ws_a, room.ws_b):
            if target is not next_requester:
                await self._send(target, ended)
        await self._on_speed_chat_split(room, next_requester)
