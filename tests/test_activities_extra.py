import asyncio

from app.activities import LANGUAGE_CARDS, LANGUAGE_TOPICS, ActivityConfig
from app.matching import MatchingPreferences
from app.matchmaker import Matchmaker


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, frame: dict) -> None:
        self.sent.append(frame)

    def activity_frames(self, mode: str) -> list[dict]:
        return [
            frame
            for frame in self.sent
            if frame.get("type") == "activity" and frame.get("mode") == mode
        ]


def run(coro):
    return asyncio.run(coro)


async def pair_mode(mm: Matchmaker, mood: str) -> tuple[FakeSocket, FakeSocket]:
    a, b = FakeSocket(), FakeSocket()
    prefs = MatchingPreferences(interests=("study",), mood=mood, language="english")
    await mm.connect(a, preferences=prefs, network_hash="net-a", device_hash="dev-a")
    await mm.connect(b, preferences=prefs, network_hash="net-b", device_hash="dev-b")
    assert mm.partner_of(a) is b
    return a, b


def test_language_cards_deck_integrity():
    ids = [c.card_id for c in LANGUAGE_CARDS]
    assert len(ids) == len(set(ids)) >= 15
    for card in LANGUAGE_CARDS:
        assert card.topic in LANGUAGE_TOPICS and card.topic != "all"
        assert card.scenario and card.en and card.ne_roman and card.ne_devanagari


def test_twenty_questions_hides_secret_and_swaps_roles():
    async def scenario():
        mm = Matchmaker()
        a, b = await pair_mode(mm, "play_a_game")

        assert await mm.handle_activity(a, "twenty_q", "start", {})
        assert a.activity_frames("twenty_q")[-1]["payload"]["role"] == "thinker"
        assert b.activity_frames("twenty_q")[-1]["payload"]["role"] == "guesser"

        assert await mm.handle_activity(
            a, "twenty_q", "set_secret", {"secret": "Momo", "category": "food"}
        )
        thinker_play = a.activity_frames("twenty_q")[-1]
        guesser_play = b.activity_frames("twenty_q")[-1]
        assert thinker_play["payload"]["secret"] == "Momo"
        assert "secret" not in guesser_play["payload"]
        assert guesser_play["payload"]["category"] == "food"

        assert await mm.handle_activity(a, "twenty_q", "reply", {"answer": "yes"})
        assert b.activity_frames("twenty_q")[-1]["payload"]["questions_left"] == 19

        assert await mm.handle_activity(a, "twenty_q", "reply", {"answer": "correct"})
        fin_a = a.activity_frames("twenty_q")[-1]
        fin_b = b.activity_frames("twenty_q")[-1]
        assert fin_a["event"] == fin_b["event"] == "finished"
        assert fin_b["payload"]["won"] is True
        assert fin_a["payload"]["won"] is False
        assert fin_b["payload"]["secret"] == "Momo"

        # Swap roles on next round.
        assert await mm.handle_activity(b, "twenty_q", "next_round", {})
        assert b.activity_frames("twenty_q")[-1]["payload"]["role"] == "thinker"
        assert a.activity_frames("twenty_q")[-1]["payload"]["role"] == "guesser"

    run(scenario())


def test_two_truths_hides_lie_index_and_scores_guess():
    async def scenario():
        mm = Matchmaker()
        a, b = await pair_mode(mm, "play_a_game")

        assert await mm.handle_activity(a, "two_truths", "start", {})
        assert await mm.handle_activity(
            a,
            "two_truths",
            "submit",
            {
                "statements": ["I love tea", "I visited Mars", "I play guitar"],
                "lie_index": 1,
            },
        )
        author_frame = a.activity_frames("two_truths")[-1]
        guesser_frame = b.activity_frames("two_truths")[-1]
        assert "lie_index" in author_frame["payload"]
        assert "lie_index" not in guesser_frame["payload"]
        actual_lie = author_frame["payload"]["lie_index"]
        assert author_frame["payload"]["statements"][actual_lie] == "I visited Mars"

        assert await mm.handle_activity(b, "two_truths", "guess", {"index": actual_lie})
        rev_a = a.activity_frames("two_truths")[-1]
        rev_b = b.activity_frames("two_truths")[-1]
        assert rev_b["payload"]["guesser_correct"] is True
        assert rev_b["payload"]["won"] is True
        assert rev_a["payload"]["won"] is False

        assert await mm.handle_activity(b, "two_truths", "next_round", {})
        assert b.activity_frames("two_truths")[-1]["payload"]["role"] == "author"
        assert a.activity_frames("two_truths")[-1]["payload"]["role"] == "guesser"

    run(scenario())


def test_study_buddy_pomodoro_auto_opens_and_transitions_focus_to_break():
    async def scenario():
        config = ActivityConfig(
            pomodoro_focus_seconds=0.02,
            pomodoro_break_seconds=0.02,
        )
        mm = Matchmaker(activity_config=config)
        a, b = await pair_mode(mm, "study_buddy")

        assert a.activity_frames("pomodoro")[-1]["payload"]["phase"] == "idle"
        assert await mm.handle_activity(a, "pomodoro", "set_goal", {"goal": "Finish chapter 3"})
        assert b.activity_frames("pomodoro")[-1]["payload"]["goal"] == "Finish chapter 3"

        assert await mm.handle_activity(a, "pomodoro", "start", {})
        assert a.activity_frames("pomodoro")[-1]["payload"]["phase"] == "focus"

        await asyncio.sleep(0.06)
        phases = [f["payload"]["phase"] for f in a.activity_frames("pomodoro")]
        assert "break" in phases
        assert a.activity_frames("pomodoro")[-1]["payload"]["cycle"] == 2
        assert a.activity_frames("pomodoro")[-1]["payload"]["phase"] == "idle"

    run(scenario())


def test_language_practice_auto_draws_and_filters_by_topic():
    async def scenario():
        mm = Matchmaker()
        a, b = await pair_mode(mm, "language_practice")

        initial = a.activity_frames("language_practice")[-1]
        assert initial["event"] == "card"
        assert initial["payload"]["en"]
        assert initial["payload"]["ne_roman"]
        assert initial["payload"]["ne_devanagari"]

        assert await mm.handle_activity(
            b, "language_practice", "set_topic", {"topic": "food"}
        )
        food_card = a.activity_frames("language_practice")[-1]
        assert food_card["payload"]["topic"] == "food"
        assert food_card["payload"]["selected_topic"] == "food"

    run(scenario())
