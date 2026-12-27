"""Server-driven state machines for Speed Chat, Would You Rather, and Quick Trivia."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .data import TRIVIA_QUESTIONS, WYR_PROMPTS, TriviaQuestion, WyrPrompt
from .language_data import LANGUAGE_CARDS, LANGUAGE_TOPICS, LanguageCard

TWENTY_Q_CATEGORIES = frozenset({"person", "place", "thing", "food", "movie"})
POMODORO_PRESETS = frozenset({"25/5", "50/10"})


@dataclass(frozen=True, slots=True)
class ActivityConfig:
    speed_chat_duration_seconds: float = 180.0
    speed_chat_warning_seconds: float = 30.0
    speed_chat_vote_timeout_seconds: float = 20.0
    trivia_rounds: int = 5
    trivia_question_seconds: float = 15.0
    trivia_between_rounds_seconds: float = 2.5
    pomodoro_focus_seconds: float = 25 * 60
    pomodoro_break_seconds: float = 5 * 60
    pomodoro_long_focus_seconds: float = 50 * 60
    pomodoro_long_break_seconds: float = 10 * 60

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
        if (
            self.pomodoro_focus_seconds <= 0
            or self.pomodoro_break_seconds <= 0
            or self.pomodoro_long_focus_seconds <= 0
            or self.pomodoro_long_break_seconds <= 0
        ):
            raise ValueError("pomodoro timing settings must be valid")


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


@dataclass(slots=True)
class TwentyQState:
    thinker: Any
    guesser: Any
    round_num: int = 1
    phase: str = "setup"  # "setup" | "playing" | "finished"
    secret: str = ""
    category: str = "thing"
    questions_left: int = 20
    questions_asked: int = 0


@dataclass(slots=True)
class TwoTruthsState:
    author: Any
    guesser: Any
    round_num: int = 1
    phase: str = "setup"  # "setup" | "guessing" | "revealed"
    statements: tuple[str, str, str] = ("", "", "")
    lie_index: int = -1


@dataclass(slots=True)
class PomodoroState:
    preset: str = "25/5"
    phase: str = "idle"  # "idle" | "focus" | "break"
    running: bool = False
    remaining_seconds: float = 25 * 60
    ends_at: float | None = None
    cycle: int = 1
    goal: str = ""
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
class LanguagePracticeState:
    topic: str = "all"
    used_ids: set[str] = field(default_factory=set)
    current_card: LanguageCard | None = None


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
        elif room.active_mode == "study_buddy":
            await self._open_pomodoro(room)
        elif room.active_mode == "language_practice":
            await self._draw_language_card(room, topic="all")

    def cleanup_room(self, room: Any) -> None:
        if room.speed_chat is not None:
            room.speed_chat.cancel_timer()
            room.speed_chat = None
        if getattr(room, "pomodoro", None) is not None:
            room.pomodoro.cancel_timer()
            room.pomodoro = None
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
        if mode == "twenty_q":
            return await self._handle_twenty_q(room, ws, action, payload)
        if mode == "two_truths":
            return await self._handle_two_truths(room, ws, action, payload)
        if mode == "pomodoro":
            return await self._handle_pomodoro(room, ws, action, payload)
        if mode == "language_practice":
            return await self._handle_language_practice(room, ws, action, payload)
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

    # ---- 20 Questions --------------------------------------------------

    async def _handle_twenty_q(
        self,
        room: Any,
        ws: Any,
        action: str,
        payload: Mapping[str, Any],
    ) -> bool:
        if action in {"start", "next_round"}:
            if isinstance(room.activity, TriviaState):
                room.activity.cancel_timer()
            if isinstance(room.activity, TwentyQState) and action == "next_round":
                thinker = room.activity.guesser
                guesser = room.activity.thinker
                round_num = room.activity.round_num + 1
            else:
                thinker = ws
                guesser = room.partner_of(ws)
                round_num = 1
            if guesser is None:
                return False
            room.activity = TwentyQState(thinker=thinker, guesser=guesser, round_num=round_num)
            await self._send(
                thinker,
                _activity_frame(
                    "twenty_q",
                    "setup",
                    {"role": "thinker", "round": round_num},
                ),
            )
            await self._send(
                guesser,
                _activity_frame(
                    "twenty_q",
                    "setup",
                    {"role": "guesser", "round": round_num},
                ),
            )
            return True

        state = room.activity
        if not isinstance(state, TwentyQState):
            return False

        if action == "set_secret":
            if ws is not state.thinker or state.phase != "setup":
                return False
            raw_secret = payload.get("secret")
            raw_category = payload.get("category", "thing")
            if not isinstance(raw_secret, str):
                return False
            secret = raw_secret.strip()
            if not 1 <= len(secret) <= 60:
                return False
            category = raw_category.strip().lower() if isinstance(raw_category, str) else "thing"
            if category not in TWENTY_Q_CATEGORIES:
                category = "thing"
            state.secret = secret
            state.category = category
            state.phase = "playing"
            state.questions_left = 20
            state.questions_asked = 0
            await self._send(
                state.thinker,
                _activity_frame(
                    "twenty_q",
                    "playing",
                    {
                        "role": "thinker",
                        "round": state.round_num,
                        "category": category,
                        "secret": secret,
                        "questions_left": state.questions_left,
                    },
                ),
            )
            await self._send(
                state.guesser,
                _activity_frame(
                    "twenty_q",
                    "playing",
                    {
                        "role": "guesser",
                        "round": state.round_num,
                        "category": category,
                        "questions_left": state.questions_left,
                    },
                ),
            )
            return True

        if action == "reply":
            if ws is not state.thinker or state.phase != "playing":
                return False
            answer = payload.get("answer")
            if answer not in {"yes", "no", "sometimes", "correct"}:
                return False
            if answer == "correct":
                state.phase = "finished"
                for target in (state.thinker, state.guesser):
                    await self._send(
                        target,
                        _activity_frame(
                            "twenty_q",
                            "finished",
                            {
                                "guessed": True,
                                "won": target is state.guesser,
                                "secret": state.secret,
                                "questions_asked": state.questions_asked,
                            },
                        ),
                    )
                return True

            state.questions_asked += 1
            state.questions_left = max(0, state.questions_left - 1)
            update = _activity_frame(
                "twenty_q",
                "answer",
                {
                    "answer": answer,
                    "questions_asked": state.questions_asked,
                    "questions_left": state.questions_left,
                },
            )
            await self._send(state.thinker, update)
            await self._send(state.guesser, update)

            if state.questions_left == 0:
                state.phase = "finished"
                for target in (state.thinker, state.guesser):
                    await self._send(
                        target,
                        _activity_frame(
                            "twenty_q",
                            "finished",
                            {
                                "guessed": False,
                                "won": target is state.thinker,
                                "secret": state.secret,
                                "questions_asked": state.questions_asked,
                            },
                        ),
                    )
            return True

        if action == "give_up" and state.phase == "playing":
            state.phase = "finished"
            for target in (state.thinker, state.guesser):
                await self._send(
                    target,
                    _activity_frame(
                        "twenty_q",
                        "finished",
                        {
                            "guessed": False,
                            "won": target is state.thinker,
                            "secret": state.secret,
                            "questions_asked": state.questions_asked,
                        },
                    ),
                )
            return True

        return False

    # ---- Two Truths & a Lie --------------------------------------------

    async def _handle_two_truths(
        self,
        room: Any,
        ws: Any,
        action: str,
        payload: Mapping[str, Any],
    ) -> bool:
        if action in {"start", "next_round"}:
            if isinstance(room.activity, TriviaState):
                room.activity.cancel_timer()
            if isinstance(room.activity, TwoTruthsState) and action == "next_round":
                author = room.activity.guesser
                guesser = room.activity.author
                round_num = room.activity.round_num + 1
            else:
                author = ws
                guesser = room.partner_of(ws)
                round_num = 1
            if guesser is None:
                return False
            room.activity = TwoTruthsState(author=author, guesser=guesser, round_num=round_num)
            await self._send(
                author,
                _activity_frame("two_truths", "setup", {"role": "author", "round": round_num}),
            )
            await self._send(
                guesser,
                _activity_frame("two_truths", "setup", {"role": "guesser", "round": round_num}),
            )
            return True

        state = room.activity
        if not isinstance(state, TwoTruthsState):
            return False

        if action == "submit":
            if ws is not state.author or state.phase != "setup":
                return False
            raw_statements = payload.get("statements")
            lie_index = payload.get("lie_index")
            if (
                not isinstance(raw_statements, list)
                or len(raw_statements) != 3
                or isinstance(lie_index, bool)
                or not isinstance(lie_index, int)
                or not 0 <= lie_index < 3
            ):
                return False
            cleaned: list[str] = []
            for item in raw_statements:
                if not isinstance(item, str):
                    return False
                text = item.strip()
                if not 1 <= len(text) <= 140:
                    return False
                cleaned.append(text)

            tagged = [(idx == lie_index, text) for idx, text in enumerate(cleaned)]
            self._rng.shuffle(tagged)
            shuffled_statements = (tagged[0][1], tagged[1][1], tagged[2][1])
            shuffled_lie_index = next(i for i, (is_lie, _) in enumerate(tagged) if is_lie)

            state.statements = shuffled_statements
            state.lie_index = shuffled_lie_index
            state.phase = "guessing"

            await self._send(
                state.author,
                _activity_frame(
                    "two_truths",
                    "guessing",
                    {
                        "role": "author",
                        "round": state.round_num,
                        "statements": list(shuffled_statements),
                        "lie_index": shuffled_lie_index,
                    },
                ),
            )
            await self._send(
                state.guesser,
                _activity_frame(
                    "two_truths",
                    "guessing",
                    {
                        "role": "guesser",
                        "round": state.round_num,
                        "statements": list(shuffled_statements),
                    },
                ),
            )
            return True

        if action == "guess":
            if ws is not state.guesser or state.phase != "guessing":
                return False
            guess_index = payload.get("index")
            if isinstance(guess_index, bool) or not isinstance(guess_index, int):
                return False
            if not 0 <= guess_index < 3:
                return False
            state.phase = "revealed"
            guesser_correct = guess_index == state.lie_index
            for target in (state.author, state.guesser):
                await self._send(
                    target,
                    _activity_frame(
                        "two_truths",
                        "reveal",
                        {
                            "statements": list(state.statements),
                            "lie_index": state.lie_index,
                            "guess_index": guess_index,
                            "guesser_correct": guesser_correct,
                            "won": (
                                guesser_correct if target is state.guesser else not guesser_correct
                            ),
                        },
                    ),
                )
            return True

        return False

    # ---- Study Buddy Pomodoro ------------------------------------------

    def _pomodoro_durations(self, preset: str) -> tuple[float, float]:
        if preset == "50/10":
            return (
                self._config.pomodoro_long_focus_seconds,
                self._config.pomodoro_long_break_seconds,
            )
        return self._config.pomodoro_focus_seconds, self._config.pomodoro_break_seconds

    def _pomodoro_payload(
        self,
        state: PomodoroState,
        *,
        notice: str | None = None,
    ) -> dict[str, Any]:
        remaining = state.remaining_seconds
        if state.running and state.ends_at is not None:
            remaining = max(0.0, state.ends_at - self._clock())
        data: dict[str, Any] = {
            "preset": state.preset,
            "phase": state.phase,
            "running": state.running,
            "remaining_sec": max(0, round(remaining)),
            "cycle": state.cycle,
            "goal": state.goal,
        }
        if notice:
            data["notice"] = notice
        return data

    async def _broadcast_pomodoro(
        self,
        room: Any,
        state: PomodoroState,
        *,
        event: str = "state",
        notice: str | None = None,
    ) -> None:
        frame = _activity_frame("pomodoro", event, self._pomodoro_payload(state, notice=notice))
        await self._send(room.ws_a, frame)
        await self._send(room.ws_b, frame)

    async def _open_pomodoro(self, room: Any) -> None:
        if room.pomodoro is None:
            focus_sec, _ = self._pomodoro_durations("25/5")
            room.pomodoro = PomodoroState(
                preset="25/5",
                phase="idle",
                running=False,
                remaining_seconds=focus_sec,
            )
        await self._broadcast_pomodoro(
            room,
            room.pomodoro,
            notice="Study Buddy ready — set a small goal and start a 25/5 focus timer.",
        )

    async def _handle_pomodoro(
        self,
        room: Any,
        ws: Any,
        action: str,
        payload: Mapping[str, Any],
    ) -> bool:
        del ws
        if room.pomodoro is None:
            focus_sec, _ = self._pomodoro_durations("25/5")
            room.pomodoro = PomodoroState(
                preset="25/5",
                phase="idle",
                running=False,
                remaining_seconds=focus_sec,
            )
        state: PomodoroState = room.pomodoro

        if action == "open":
            await self._broadcast_pomodoro(room, state)
            return True

        if action == "set_preset":
            preset = payload.get("preset")
            if preset not in POMODORO_PRESETS:
                return False
            state.cancel_timer()
            focus_sec, _ = self._pomodoro_durations(preset)
            state.preset = preset
            state.phase = "idle"
            state.running = False
            state.remaining_seconds = focus_sec
            state.ends_at = None
            await self._broadcast_pomodoro(room, state, notice=f"Pomodoro preset set to {preset}.")
            return True

        if action == "set_goal":
            raw_goal = payload.get("goal", "")
            if not isinstance(raw_goal, str):
                return False
            goal = raw_goal.strip()
            if len(goal) > 80:
                return False
            state.goal = goal
            await self._broadcast_pomodoro(
                room,
                state,
                notice=f"Session goal updated: {goal}" if goal else "Session goal cleared.",
            )
            return True

        if action == "start":
            if state.running:
                return True
            focus_sec, _ = self._pomodoro_durations(state.preset)
            if state.phase == "idle":
                state.phase = "focus"
                state.remaining_seconds = focus_sec
            state.running = True
            state.ends_at = self._clock() + max(0.01, state.remaining_seconds)
            state.cancel_timer()
            task = asyncio.create_task(self._run_pomodoro_phase(room, state))
            state.timer_task = task
            room.timers[:] = [t for t in room.timers if not t.done()]
            room.timers.append(task)
            notice = (
                f"Focus block #{state.cycle} started! Stay on one task."
                if state.phase == "focus"
                else "Break timer resumed."
            )
            await self._broadcast_pomodoro(room, state, notice=notice)
            return True

        if action == "pause":
            if not state.running:
                return True
            if state.ends_at is not None:
                state.remaining_seconds = max(1.0, state.ends_at - self._clock())
            state.running = False
            state.ends_at = None
            state.cancel_timer()
            await self._broadcast_pomodoro(room, state, notice="Pomodoro paused.")
            return True

        if action == "reset":
            state.cancel_timer()
            focus_sec, _ = self._pomodoro_durations(state.preset)
            state.phase = "idle"
            state.running = False
            state.remaining_seconds = focus_sec
            state.ends_at = None
            state.cycle = 1
            await self._broadcast_pomodoro(room, state, notice="Pomodoro timer reset.")
            return True

        return False

    async def _run_pomodoro_phase(self, room: Any, state: PomodoroState) -> None:
        try:
            delay = max(0.01, state.remaining_seconds)
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        if not self._is_room_active(room) or room.pomodoro is not state or not state.running:
            return

        focus_sec, break_sec = self._pomodoro_durations(state.preset)
        if state.phase == "focus":
            state.phase = "break"
            state.remaining_seconds = break_sec
            state.ends_at = self._clock() + break_sec
            notice = (
                f"Focus block #{state.cycle} complete! "
                "Take a break — how did that block go?"
            )
            task = asyncio.create_task(self._run_pomodoro_phase(room, state))
            state.timer_task = task
            room.timers[:] = [t for t in room.timers if not t.done()]
            room.timers.append(task)
            await self._broadcast_pomodoro(room, state, event="phase_change", notice=notice)
        else:
            state.phase = "idle"
            state.running = False
            state.ends_at = None
            state.cycle += 1
            state.remaining_seconds = focus_sec
            state.timer_task = None
            notice = f"Break finished! Ready for Focus block #{state.cycle}?"
            await self._broadcast_pomodoro(room, state, event="phase_change", notice=notice)

    # ---- Language Practice (EN <-> NE) ---------------------------------

    async def _draw_language_card(self, room: Any, *, topic: str) -> bool:
        if topic not in LANGUAGE_TOPICS:
            topic = "all"
        if isinstance(room.activity, TriviaState):
            room.activity.cancel_timer()
        if isinstance(room.activity, LanguagePracticeState):
            state = room.activity
            state.topic = topic
        else:
            state = LanguagePracticeState(topic=topic)
            room.activity = state

        pool = [c for c in LANGUAGE_CARDS if topic == "all" or c.topic == topic]
        unseen = [c for c in pool if c.card_id not in state.used_ids]
        if not unseen:
            state.used_ids.clear()
            unseen = pool
        card = self._rng.choice(unseen)
        state.used_ids.add(card.card_id)
        state.current_card = card

        frame = _activity_frame(
            "language_practice",
            "card",
            {
                "card_id": card.card_id,
                "topic": card.topic,
                "selected_topic": topic,
                "topics": list(LANGUAGE_TOPICS),
                "scenario": card.scenario,
                "en": card.en,
                "ne_roman": card.ne_roman,
                "ne_devanagari": card.ne_devanagari,
                "tip": card.tip,
            },
        )
        await self._send(room.ws_a, frame)
        await self._send(room.ws_b, frame)
        return True

    async def _handle_language_practice(
        self,
        room: Any,
        ws: Any,
        action: str,
        payload: Mapping[str, Any],
    ) -> bool:
        del ws
        if action in {"start", "next", "set_topic"}:
            topic = payload.get("topic")
            if not isinstance(topic, str) or topic not in LANGUAGE_TOPICS:
                topic = (
                    room.activity.topic
                    if isinstance(room.activity, LanguagePracticeState)
                    else "all"
                )
            return await self._draw_language_card(room, topic=topic)
        return False
