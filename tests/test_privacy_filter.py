import sqlite3

import pytest

from app.moderation import ModerationStore
from app.moderation.engine import ModerationEngine
from app.moderation.privacy_filter import contains_sensitive_content


@pytest.mark.parametrize(
    "text",
    [
        "Visit https://example.com/path",
        "www.example.com",
        "hxxps://example[dot]com",
        "h t t p s : / / example.com",
        "https colon slash slash example dot com",
        "example dot com",
        "%68%74%74%70%73%3A%2F%2Fexample.com",
        "me at jane dot example dot com",
        "Call +977 984-123-4567",
        "Call me at ९८४१२३४५६७",
        "Call me at nine eight four one two three four five six seven",
        "मेरो नम्बर नौ आठ चार एक दुई तीन चार पाँच छ सात",
        "My Telegram username is example_person",
        "My IP is 192.168.1.25",
        "Coordinates: 27.7172, 85.3240",
        "My address is 221B Baker Street",
        "My passport number is AB1234567",
        "Call me at nine eight four oh one two three",
        "My password is hunter2",
    ],
)
def test_blocks_sensitive_content_and_common_obfuscations(text):
    assert contains_sensitive_content(text)


@pytest.mark.parametrize(
    "text",
    [
        "That match was fun, let's play again.",
        "I am 27 and live in Pokhara.",
        "I read 3 books last month.",
        "Oh, 123456 is just a random score.",
        "oh! 984123 is my high score.",
    ],
)
def test_allows_ordinary_chat_without_sensitive_identifiers(text):
    assert not contains_sensitive_content(text)


def test_sensitive_content_does_not_create_violations_or_bans(tmp_path):
    store = ModerationStore(tmp_path / "moderation.sqlite3")
    engine = ModerationEngine(store)

    for _ in range(6):
        decision = engine.evaluate_message(
            "192.0.2.10",
            "Call me at nine eight four one two three four five six seven",
        )
        assert decision.blocked
        assert decision.warning
        assert not decision.allowed
        assert not decision.banned
        assert decision.reason == "sensitive_info"

    with sqlite3.connect(store.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM moderation_violations").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM message_events").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM moderation_bans").fetchone()[0] == 0
