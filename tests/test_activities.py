import asyncio

import pytest

from app.activities import TRIVIA_QUESTIONS, WYR_PROMPTS, ActivityConfig
from app.matching import MatchingPreferences
from app.matchmaker import Matchmaker


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, frame: dict) -> None:
        self.sent.append(frame)

    def activity_frames(self, mode: str | None = None) -> list[dict]:
        return [
            frame
            for frame in self.sent
            if frame.get("type") == "activity" and (mode is None or frame.get("mode") == mode)
        ]


def run(coro):
    return asyncio.run(coro)


async def pair_sockets(
    mm: Matchmaker,
    mood: str = "casual",
) -> tuple[FakeSocket, FakeSocket]:
    a, b = FakeSocket(), FakeSocket()
    prefs = MatchingPreferences(interests=("gaming",), mood=mood, language="english")
    await mm.connect(a, preferences=prefs, network_hash="net-a", device_hash="dev-a")
    await mm.connect(b, preferences=prefs, network_hash="net-b", device_hash="dev-b")
    assert mm.partner_of(a) is b
    return a, b


def test_curated_activity_decks_are_valid():
    wyr_ids = [p.prompt_id for p in WYR_PROMPTS]
    assert len(wyr_ids) == len(set(wyr_ids)) >= 20
    assert all(p.option_a and p.option_b for p in WYR_PROMPTS)

    trivia_ids = [q.question_id for q in TRIVIA_QUESTIONS]
    assert len(trivia_ids) == len(set(trivia_ids)) >= 20
    for q in TRIVIA_QUESTIONS:
        assert q.category and q.question
        assert len(q.options) == 4
        assert 0 <= q.correct_index < 4

    with pytest.raises(ValueError):
        ActivityConfig(speed_chat_duration_seconds=0)
    with pytest.raises(ValueError):
        ActivityConfig(trivia_rounds=0)


def test_wyr_blind_voting_reveal_and_non_repeating_next():
    async def scenario():
        mm = Matchmaker()
        a, b = await pair_sockets(mm, mood="play_a_game")

        assert await mm.handle_activity(a, "wyr", "start", {})
        prompt_a = a.activity_frames("wyr")[-1]
        prompt_b = b.activity_frames("wyr")[-1]
        assert prompt_a == prompt_b
        assert prompt_a["event"] == "prompt"
        prompt_id = prompt_a["payload"]["prompt_id"]

        # First vote stays hidden from partner.
        assert await mm.handle_activity(a, "wyr", "vote", {"choice": "a", "prompt_id": prompt_id})
        assert a.activity_frames("wyr")[-1]["event"] == "voted"
        partner_notice = b.activity_frames("wyr")[-1]
        assert partner_notice["event"] == "partner_voted"
        assert "choice" not in partner_notice["payload"]

        # Duplicate vote from same user is rejected.
        assert not await mm.handle_activity(
            a, "wyr", "vote", {"choice": "b", "prompt_id": prompt_id}
        )

        # Partner votes -> both receive personalized reveal.
        assert await mm.handle_activity(b, "wyr", "vote", {"choice": "b", "prompt_id": prompt_id})
        reveal_a = a.activity_frames("wyr")[-1]
        reveal_b = b.activity_frames("wyr")[-1]
        assert reveal_a["event"] == reveal_b["event"] == "reveal"
        assert reveal_a["payload"]["your_choice"] == "a"
        assert reveal_a["payload"]["partner_choice"] == "b"
        assert reveal_a["payload"]["matched"] is False
        assert reveal_b["payload"]["your_choice"] == "b"
        assert reveal_b["payload"]["partner_choice"] == "a"

        # Next prompt advances round and does not immediately repeat.
        assert await mm.handle_activity(b, "wyr", "next", {})
        next_prompt = a.activity_frames("wyr")[-1]
        assert next_prompt["payload"]["round"] == 2
        assert next_prompt["payload"]["prompt_id"] != prompt_id

    run(scenario())


def test_trivia_scoring_auto_advance_and_winner():
    async def scenario():
        config = ActivityConfig(
            trivia_rounds=2,
            trivia_question_seconds=1.0,
            trivia_between_rounds_seconds=0.01,
        )
        mm = Matchmaker(activity_config=config)
        a, b = await pair_sockets(mm, mood="play_a_game")

        assert await mm.handle_activity(a, "trivia", "start", {})
        room = mm.room_of(a)
        assert room is not None

        q1_frame = a.activity_frames("trivia")[-1]
        assert q1_frame["event"] == "question"
        assert "correct_index" not in q1_frame["payload"]
        correct_1 = room.activity.current_question.correct_index
        wrong_1 = (correct_1 + 1) % 4

        assert await mm.handle_activity(a, "trivia", "answer", {"choice": correct_1})
        assert a.activity_frames("trivia")[-1]["event"] == "answered"
        assert b.activity_frames("trivia")[-1]["event"] == "partner_answered"
        assert await mm.handle_activity(b, "trivia", "answer", {"choice": wrong_1})

        res1_a = a.activity_frames("trivia")[-1]
        assert res1_a["event"] == "round_result"
        assert res1_a["payload"]["your_score"] == 1
        assert res1_a["payload"]["partner_score"] == 0
        assert res1_a["payload"]["finished"] is False

        # Wait for Round 2 auto-advance.
        await asyncio.sleep(0.04)
        q2_frame = a.activity_frames("trivia")[-1]
        assert q2_frame["event"] == "question"
        assert q2_frame["payload"]["round"] == 2
        correct_2 = room.activity.current_question.correct_index

        assert await mm.handle_activity(a, "trivia", "answer", {"choice": correct_2})
        assert await mm.handle_activity(b, "trivia", "answer", {"choice": correct_2})

        final_a = a.activity_frames("trivia")[-1]
        final_b = b.activity_frames("trivia")[-1]
        assert final_a["payload"]["finished"] is True
        assert final_a["payload"]["your_score"] == 2
        assert final_a["payload"]["partner_score"] == 1
        assert final_a["payload"]["winner"] == "you"
        assert final_b["payload"]["winner"] == "stranger"

    run(scenario())


def test_trivia_timeout_resolves_round_and_disconnect_cancels_timer():
    async def scenario():
        config = ActivityConfig(
            trivia_rounds=2,
            trivia_question_seconds=0.02,
            trivia_between_rounds_seconds=5.0,
        )
        mm = Matchmaker(activity_config=config)
        a, b = await pair_sockets(mm)

        assert await mm.handle_activity(a, "trivia", "start", {})
        room = mm.room_of(a)
        correct = room.activity.current_question.correct_index
        assert await mm.handle_activity(a, "trivia", "answer", {"choice": correct})

        await asyncio.sleep(0.05)
        result_b = b.activity_frames("trivia")[-1]
        assert result_b["event"] == "round_result"
        assert result_b["payload"]["your_choice"] is None
        assert result_b["payload"]["partner_score"] == 1

        pending_timer = room.activity.timer_task
        assert pending_timer is not None and not pending_timer.done()
        await mm.disconnect(a)
        await asyncio.sleep(0)
        assert pending_timer.done()

    run(scenario())


def test_speed_chat_auto_starts_warns_and_extends_on_mutual_keep():
    async def scenario():
        config = ActivityConfig(
            speed_chat_duration_seconds=0.04,
            speed_chat_warning_seconds=0.02,
            speed_chat_vote_timeout_seconds=0.5,
        )
        mm = Matchmaker(activity_config=config)
        a, b = await pair_sockets(mm, mood="speed_chat")

        assert a.activity_frames("speed_chat")[0]["event"] == "started"
        await asyncio.sleep(0.07)

        events_a = [f["event"] for f in a.activity_frames("speed_chat")]
        assert events_a == ["started", "warning", "vote_open"]

        assert await mm.handle_activity(a, "speed_chat", "vote", {"choice": "keep"})
        assert a.activity_frames("speed_chat")[-1]["event"] == "vote_recorded"
        assert b.activity_frames("speed_chat")[-1]["event"] == "partner_voted"

        assert await mm.handle_activity(b, "speed_chat", "vote", {"choice": "keep"})
        assert a.activity_frames("speed_chat")[-1]["event"] == "extended"
        assert b.activity_frames("speed_chat")[-1]["event"] == "extended"
        assert mm.partner_of(a) is b

    run(scenario())


def test_speed_chat_next_vote_requeues_voter_and_ends_for_partner():
    async def scenario():
        config = ActivityConfig(
            speed_chat_duration_seconds=0.02,
            speed_chat_warning_seconds=0.0,
            speed_chat_vote_timeout_seconds=0.5,
        )
        mm = Matchmaker(activity_config=config)
        a, b = await pair_sockets(mm, mood="speed_chat")

        await asyncio.sleep(0.05)
        assert a.activity_frames("speed_chat")[-1]["event"] == "vote_open"

        assert await mm.handle_activity(a, "speed_chat", "vote", {"choice": "next"})
        assert mm.partner_of(a) is None
        assert mm.partner_of(b) is None
        assert mm.is_waiting(a)
        assert not mm.is_waiting(b)
        assert b.activity_frames("speed_chat")[-1]["event"] == "ended"

    run(scenario())


def test_speed_chat_vote_timeout_ends_room_cleanly():
    async def scenario():
        config = ActivityConfig(
            speed_chat_duration_seconds=0.02,
            speed_chat_warning_seconds=0.0,
            speed_chat_vote_timeout_seconds=0.02,
        )
        mm = Matchmaker(activity_config=config)
        a, b = await pair_sockets(mm, mood="speed_chat")

        await asyncio.sleep(0.07)
        assert mm.partner_of(a) is None
        assert mm.partner_of(b) is None
        assert a.activity_frames("speed_chat")[-1]["event"] == "ended"
        assert b.activity_frames("speed_chat")[-1]["event"] == "ended"

    run(scenario())
