import asyncio

from app.matching import MatchingConfig, MatchingPreferences
from app.matchmaker import ICEBREAKERS, Matchmaker


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.dead = False

    async def send_json(self, frame: dict) -> None:
        if self.dead:
            raise RuntimeError("socket closed")
        self.sent.append(frame)

    def events(self) -> list[str]:
        return [f.get("event") or f["type"] for f in self.sent]


def run(coro):
    return asyncio.run(coro)


async def connect(mm, ws):
    identity = f"{id(ws):064x}"
    await mm.connect(
        ws,
        preferences=MatchingPreferences(
            interests=("cricket",), mood="casual", language="english"
        ),
        network_hash=identity,
        device_hash=identity,
    )


def test_first_user_waits():
    async def scenario():
        mm, a = Matchmaker(), FakeSocket()
        await connect(mm, a)
        assert mm.is_waiting(a)
        assert a.events() == ["waiting"]

    run(scenario())


def test_second_user_pairs_with_first():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        assert mm.partner_of(a) is b and mm.partner_of(b) is a
        assert not mm.waiting
        assert a.events() == ["waiting", "connected"]
        assert b.events() == ["connected"]

    run(scenario())


def test_relay_reaches_partner_only():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        assert await mm.relay(a, "hi") is True
        assert b.sent[-1] == {"type": "msg", "text": "hi"}
        assert a.sent[-1]["event"] == "connected"  # sender gets no echo

    run(scenario())


def test_report_context_contains_only_last_20_delivered_messages_and_clears_on_unpair():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        for i in range(11):
            assert await mm.relay(a, f"a{i}")
            assert await mm.relay(b, f"b{i}")

        context = mm.report_context(a)
        assert context is not None
        partner, conversation_id, snapshot = context
        assert partner is b
        assert len(snapshot) == 20
        assert snapshot[0] == {"sender": "reporter", "text": "a1"}
        assert snapshot[-1] == {"sender": "reported", "text": "b10"}

        await mm.next_partner(a)
        assert mm.report_context(a) is None
        assert conversation_id not in mm._conversation_messages

    run(scenario())


def test_relay_without_partner_sends_notice():
    async def scenario():
        mm, a = Matchmaker(), FakeSocket()
        await connect(mm, a)
        assert await mm.relay(a, "anyone?") is False
        assert a.events()[-1] == "no_partner"

    run(scenario())


def test_typing_reaches_partner_not_sender():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        await mm.typing(a)
        assert b.sent[-1] == {"type": "typing"}
        assert "typing" not in a.events()

    run(scenario())


def test_typing_without_partner_is_dropped():
    async def scenario():
        mm, a = Matchmaker(), FakeSocket()
        await connect(mm, a)
        before = len(a.sent)
        await mm.typing(a)
        assert len(a.sent) == before

    run(scenario())


def test_next_notifies_old_partner_and_requeues():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        await mm.next_partner(a)
        assert b.events()[-1] == "partner_left"
        assert mm.partner_of(b) is None
        assert mm.is_waiting(a)

    run(scenario())


def test_next_matches_with_someone_already_waiting():
    async def scenario():
        mm, a, b, c = Matchmaker(), FakeSocket(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        await connect(mm, c)  # waits
        await mm.next_partner(a)
        assert mm.partner_of(a) is c and mm.partner_of(c) is a
        assert mm.partner_of(b) is None

    run(scenario())


def test_disconnect_notifies_partner_and_is_idempotent():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        await mm.disconnect(a)
        await mm.disconnect(a)
        assert b.events().count("partner_left") == 1
        assert mm.partner_of(b) is None
        assert a not in mm.sockets

    run(scenario())


def test_disconnect_waiting_user_leaves_queue():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await mm.disconnect(a)
        assert not mm.waiting
        await connect(mm, b)
        assert mm.is_waiting(b) and mm.partner_of(b) is None

    run(scenario())


def test_dead_partner_is_cleaned_up_on_relay():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        b.dead = True
        assert await mm.relay(a, "hello?") is False
        assert b not in mm.sockets
        assert a.events()[-1] == "partner_left"
        assert mm.partner_of(a) is None

    run(scenario())


def test_stats_counts_users_pairs_and_waiting():
    async def scenario():
        mm, a, b, c = Matchmaker(), FakeSocket(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        await connect(mm, c)
        s = mm.stats()
        assert (s["online"], s["chatting"], s["waiting"]) == (3, 2, 1)
        assert s["people_online"] == 3
        assert s["interest_counts"] == {"cricket": 3}

        two_users = Matchmaker()
        await connect(two_users, FakeSocket())
        await connect(two_users, FakeSocket())
        assert two_users.stats()["interest_counts"] == {}

    run(scenario())


def test_interest_counts_exclude_connections_outside_queue_and_chats():
    async def scenario():
        mm, a, b, c = Matchmaker(), FakeSocket(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        await connect(mm, c)
        assert mm.stats()["interest_counts"] == {"cricket": 3}

        for _ in range(7):
            await mm.next_partner(c)

        stats = mm.stats()
        assert stats["people_online"] == 3
        assert stats["interest_counts"] == {}

    run(scenario())


def test_message_counters_and_one_minute_window():
    clock = [0.0]

    async def scenario():
        mm, a, b = Matchmaker(clock=lambda: clock[0]), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        await mm.relay(a, "one")
        clock[0] = 30.0
        await mm.relay(b, "two")
        s = mm.stats()
        assert s["messages_total"] == 2 and s["messages_per_minute"] == 2
        clock[0] = 70.0
        s = mm.stats()
        assert s["messages_total"] == 2 and s["messages_per_minute"] == 1

    run(scenario())


def test_undelivered_messages_are_not_counted():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await mm.relay(a, "into the void")  # no partner
        await connect(mm, b)
        b.dead = True
        await mm.relay(a, "to a dead socket")  # delivery fails
        assert mm.stats()["messages_total"] == 0

    run(scenario())


def test_same_network_or_device_is_never_paired():
    async def scenario():
        preferences = MatchingPreferences(
            interests=("cricket",), mood="casual", language="english"
        )
        for network_hash, device_hash in (
            ("same-network", "device-a"),
            ("network-b", "same-device"),
        ):
            mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
            await mm.connect(
                a,
                preferences=preferences,
                network_hash=network_hash,
                device_hash=device_hash,
            )
            await mm.connect(
                b,
                preferences=preferences,
                network_hash=(
                    network_hash if network_hash == "same-network" else "network-c"
                ),
                device_hash=(
                    device_hash if device_hash == "same-device" else "device-b"
                ),
            )
            assert mm.partner_of(a) is None
            assert mm.partner_of(b) is None
            assert mm.is_waiting(a) and mm.is_waiting(b)

    run(scenario())


def test_queue_does_not_skip_the_oldest_safe_waiter_for_a_younger_better_match():
    async def scenario():
        now = [0.0]
        mm = Matchmaker(clock=lambda: now[0])
        a, b, c = FakeSocket(), FakeSocket(), FakeSocket()
        await mm.connect(
            a,
            preferences=MatchingPreferences(mood="casual"),
            network_hash="network-a",
        )
        await mm.connect(
            b,
            preferences=MatchingPreferences(language="english"),
            network_hash="network-b",
        )
        await mm.connect(
            c,
            preferences=MatchingPreferences(mood="casual", language="english"),
            network_hash="network-c",
        )

        assert mm.partner_of(a) is None
        assert mm.partner_of(b) is None
        assert mm.partner_of(c) is None
        assert list(mm.waiting) == [a, b, c]

    run(scenario())


def test_recent_or_reported_partner_is_not_reused():
    async def scenario():
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)

        await mm.next_partner(a)
        await mm.next_partner(b)
        assert mm.partner_of(a) is None and mm.partner_of(b) is None
        assert mm.is_waiting(a) and mm.is_waiting(b)

        await mm.disconnect(a)
        await mm.disconnect(b)
        mm, a, b = Matchmaker(), FakeSocket(), FakeSocket()
        await connect(mm, a)
        await connect(mm, b)
        mm.mark_reported_pair(a, b)
        await mm.next_partner(a)
        await mm.next_partner(b)
        assert mm.partner_of(a) is None and mm.partner_of(b) is None

    run(scenario())


def test_waiting_users_are_matched_when_the_fallback_window_opens():
    async def scenario():
        config = MatchingConfig(
            strict_window_seconds=0.01,
            relaxed_window_seconds=0.02,
        )
        mm, a, b = Matchmaker(matching_config=config), FakeSocket(), FakeSocket()
        await mm.connect(a)
        await mm.connect(b)
        assert mm.partner_of(a) is None and mm.partner_of(b) is None

        await asyncio.sleep(0.04)

        assert mm.partner_of(a) is b
        connected = next(frame for frame in a.sent if frame.get("event") == "connected")
        icebreaker = next(frame for frame in a.sent if frame.get("event") == "icebreaker")
        assert connected["shared_interests"] == []
        assert connected["match_quality"] == "random"
        assert icebreaker["text"] in ICEBREAKERS

    run(scenario())


def test_next_spam_enforces_a_ten_second_queue_cooldown():
    now = [0.0]

    async def scenario():
        mm, a = Matchmaker(clock=lambda: now[0]), FakeSocket()
        await connect(mm, a)
        for _ in range(7):
            await mm.next_partner(a)

        assert not mm.is_waiting(a)
        assert a.sent[-1]["event"] == "queue_cooldown"
        assert a.sent[-1]["retry_after"] == 10

        now[0] = 9
        await mm.next_partner(a)
        assert not mm.is_waiting(a)
        assert a.sent[-1]["retry_after"] == 1

        now[0] = 10
        await mm.next_partner(a)
        assert mm.is_waiting(a)

    run(scenario())


def test_ineligible_connection_is_not_added_to_queue():
    async def scenario():
        denied = FakeSocket()

        async def eligible(ws):
            return ws is not denied

        mm = Matchmaker(eligibility_check=eligible)
        await connect(mm, denied)

        assert denied not in mm.sockets
        assert not mm.is_waiting(denied)

    run(scenario())
