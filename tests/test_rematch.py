import asyncio

import pytest

from app.matching import MatchingPreferences
from app.matchmaker import Matchmaker
from app.rematch import RematchStore, normalize_rematch_code


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, frame: dict) -> None:
        self.sent.append(frame)


def run(coro):
    return asyncio.run(coro)


def test_rematch_code_normalization_and_store_ttl_capacity():
    assert normalize_rematch_code("k7m9 p4x2") == "K7M9-P4X2"
    assert normalize_rematch_code("k7m9-p4x2") == "K7M9-P4X2"
    assert normalize_rematch_code("SHORT") is None
    assert normalize_rematch_code("IIII-OOOO") is None  # ambiguous chars excluded

    now = [100.0]
    store = RematchStore(clock=lambda: now[0], ttl_seconds=60.0, max_codes=2)
    inv1 = store.create("conv-1")
    inv2 = store.create("conv-2")
    assert store.active_count() == 2
    assert store.create("conv-1").code == inv1.code  # idempotent per conversation

    # Capacity eviction drops oldest.
    inv3 = store.create("conv-3")
    assert store.get(inv1.code) is None
    assert store.get(inv2.code) is not None
    assert store.get(inv3.code) is not None

    # TTL expiry prunes remaining codes.
    now[0] = 161.0
    assert store.get(inv2.code) is None
    assert store.active_count() == 0

    with pytest.raises(ValueError):
        RematchStore(ttl_seconds=0)


def test_rematch_handshake_private_reconnect_and_single_use():
    async def scenario():
        mm = Matchmaker()
        prefs = MatchingPreferences(interests=("music",), mood="casual", language="english")
        a1, b1 = FakeSocket(), FakeSocket()
        await mm.connect(a1, preferences=prefs, network_hash="net-a", device_hash="dev-a")
        await mm.connect(b1, preferences=prefs, network_hash="net-b", device_hash="dev-b")

        assert await mm.handle_rematch(a1, "request")
        assert a1.sent[-1] == {"type": "rematch", "event": "requested"}
        assert b1.sent[-1] == {"type": "rematch", "event": "offered"}

        assert await mm.handle_rematch(b1, "accept")
        created_a = a1.sent[-1]
        created_b = b1.sent[-1]
        assert created_a["event"] == created_b["event"] == "created"
        code = created_a["code"]
        assert normalize_rematch_code(code) == code

        await mm.disconnect(a1)
        await mm.disconnect(b1)

        # First friend reconnects with code -> private lobby, NOT in public waiting queue.
        a2 = FakeSocket()
        await mm.connect(a2, network_hash="net-a2", device_hash="dev-a", room_code=code)
        assert not mm.is_waiting(a2)
        assert mm.stats()["waiting"] == 0
        assert a2.sent[-1]["event"] == "waiting"
        assert a2.sent[-1]["rematch"] is True

        # Same device cannot self-pair.
        self_clone = FakeSocket()
        await mm.connect(self_clone, network_hash="net-a2", device_hash="dev-a", room_code=code)
        assert self_clone.sent[-1]["event"] == "error"
        assert mm.partner_of(a2) is None

        # Second friend joins -> paired immediately, code consumed (single use).
        b2 = FakeSocket()
        await mm.connect(b2, network_hash="net-b2", device_hash="dev-b", room_code=code)
        assert mm.partner_of(a2) is b2
        assert b2.sent[-1]["rematch"] is True
        assert a2.sent[-1]["rematch"] is True

        # Reusing consumed code fails cleanly.
        c = FakeSocket()
        await mm.connect(c, network_hash="net-c", device_hash="dev-c", room_code=code)
        assert c.sent[-1]["event"] == "error"

    run(scenario())


def test_reporting_partner_revokes_active_rematch_code():
    async def scenario():
        mm = Matchmaker()
        prefs = MatchingPreferences(interests=("music",), mood="casual", language="english")
        a, b = FakeSocket(), FakeSocket()
        await mm.connect(a, preferences=prefs, network_hash="net-a", device_hash="dev-a")
        await mm.connect(b, preferences=prefs, network_hash="net-b", device_hash="dev-b")

        assert await mm.handle_rematch(a, "request")
        assert await mm.handle_rematch(b, "accept")
        code = a.sent[-1]["code"]

        mm.mark_reported_pair(a, b)
        await mm.disconnect(a)
        await mm.disconnect(b)

        c = FakeSocket()
        await mm.connect(c, network_hash="net-c", device_hash="dev-c", room_code=code)
        assert c.sent[-1]["event"] == "error"

    run(scenario())
