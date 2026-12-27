import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import main
from app.matching import DEFAULT_PREFERENCES, INTERESTS, LANGUAGES, MOODS
from app.matchmaker import Matchmaker
from app.moderation import ModerationConfig, ModerationStorageError, ModerationStore


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "matchmaker", Matchmaker())
    monkeypatch.setattr(
        main,
        "moderation_store",
        ModerationStore(tmp_path / "moderation.sqlite3"),
    )
    monkeypatch.setattr(main, "connections_by_ip", {})
    monkeypatch.setattr(main, "identities_by_ws", {})
    network_counter = iter(range(1, 1000))
    monkeypatch.setattr(main, "ip_key", lambda _ip: f"{next(network_counter):064x}")
    # Context manager form keeps every connection on one event loop.
    # A real socket peer is always an IP address. The default TestClient peer
    # name is deliberately rejected by the production IP validator.
    with TestClient(main.app, client=("127.0.0.1", 50000)) as c:
        yield c


def test_app_startup_requires_ban_secret(monkeypatch):
    monkeypatch.delenv("BAN_SECRET", raising=False)

    with pytest.raises(RuntimeError, match="Set the BAN_SECRET"), TestClient(main.app):
        pass


def pair(client, stack):
    """Open two sockets and return them paired, with the greetings consumed."""
    a = stack.enter_context(client.websocket_connect("/ws"))
    a.send_json(
        {
            "type": "prefs",
            "interests": ["cricket"],
            "mood": "casual",
            "language": "english",
        }
    )
    assert a.receive_json()["event"] == "waiting"
    b = stack.enter_context(client.websocket_connect("/ws"))
    b.send_json(
        {
            "type": "prefs",
            "interests": ["cricket"],
            "mood": "casual",
            "language": "english",
        }
    )
    b_connected = b.receive_json()
    a_connected = a.receive_json()
    assert b_connected["event"] == a_connected["event"] == "connected"
    assert b_connected["shared_interests"] == ["cricket"]
    assert b_connected["match_quality"] == "great"
    return a, b


@pytest.fixture
def stack():
    import contextlib

    with contextlib.ExitStack() as s:
        yield s


def test_index_served(client, monkeypatch, tmp_path):
    page = tmp_path / "index.html"
    page.write_text("<h1>hi</h1>")
    monkeypatch.setattr(main, "INDEX_FILE", page)
    r = client.get("/")
    assert r.status_code == 200 and "<h1>hi</h1>" in r.text


def test_matching_options_are_served_from_server_constants(client):
    response = client.get("/api/matching-options")

    assert response.status_code == 200
    assert response.json() == {
        "interests": list(INTERESTS),
        "moods": list(MOODS),
        "languages": list(LANGUAGES),
    }
    assert response.headers["cache-control"] == "no-store"


def test_pair_and_relay(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "msg", "text": "hi"})
    assert b.receive_json() == {"type": "msg", "text": "hi"}
    b.send_json({"type": "msg", "text": "hello"})
    assert a.receive_json() == {"type": "msg", "text": "hello"}


def test_sensitive_message_is_not_relayed_and_connection_remains_usable(client, stack):
    a, b = pair(client, stack)

    a.send_json({"type": "msg", "text": "Visit hxxps://example[dot]com", "id": 17})
    warning = a.receive_json()
    assert warning["event"] == "moderation_warning"
    assert warning["id"] == 17
    assert warning["delivered"] is False
    assert "does not count as a violation or ban" in warning["text"]

    a.send_json({"type": "msg", "text": "Hello again"})
    assert b.receive_json() == {"type": "msg", "text": "Hello again"}


def test_replies_and_reactions_relay_within_the_chat(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "msg", "text": "original", "message_id": "a-1"})
    assert b.receive_json() == {
        "type": "msg",
        "text": "original",
        "message_id": "a-1",
    }

    b.send_json(
        {
            "type": "msg",
            "text": "a reply",
            "message_id": "b-1",
            "reply_to": "a-1",
        }
    )
    assert a.receive_json() == {
        "type": "msg",
        "text": "a reply",
        "message_id": "b-1",
        "reply_to": "a-1",
    }

    b.send_json(
        {
            "type": "reaction",
            "message_id": "a-1",
            "emoji": "❤️",
            "active": True,
        }
    )
    assert b.receive_json() == {
        "type": "reaction",
        "message_id": "a-1",
        "emoji": "❤️",
        "active": True,
        "actor": "mine",
    }
    assert a.receive_json() == {
        "type": "reaction",
        "message_id": "a-1",
        "emoji": "❤️",
        "active": True,
        "actor": "theirs",
    }


def test_replies_cannot_target_another_chat_message_id(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "msg", "text": "hello", "message_id": "a-1"})
    b.receive_json()

    b.send_json(
        {
            "type": "msg",
            "text": "invalid reply",
            "message_id": "b-1",
            "reply_to": "not-in-this-chat",
            "id": 8,
        }
    )
    response = b.receive_json()
    assert response["event"] == "error"
    assert response["id"] == 8
    a.send_json({"type": "msg", "text": "still connected"})
    assert b.receive_json()["text"] == "still connected"


def test_message_without_partner(client, stack):
    a = stack.enter_context(
        client.websocket_connect("/ws?interests=cricket&mood=casual&language=english")
    )
    assert a.receive_json()["event"] == "waiting"
    assert next(iter(main.matchmaker.preferences.values())) == DEFAULT_PREFERENCES
    a.send_json({"type": "msg", "text": "anyone?"})
    assert a.receive_json()["event"] == "no_partner"


def test_typing_reaches_partner_not_sender(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "typing"})
    assert b.receive_json() == {"type": "typing"}
    # If a had received an echo, it would arrive before this message.
    b.send_json({"type": "msg", "text": "yo"})
    assert a.receive_json() == {"type": "msg", "text": "yo"}


def test_next_frame_rematches(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "next"})
    assert b.receive_json()["event"] == "partner_left"
    assert a.receive_json()["event"] == "waiting"


def test_typed_slash_next_works_like_next_frame(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "msg", "text": "/next"})
    assert b.receive_json()["event"] == "partner_left"
    assert a.receive_json()["event"] == "waiting"


def test_exit_closes_socket_and_notifies_partner(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "exit"})
    assert b.receive_json()["event"] == "partner_left"
    with pytest.raises(WebSocketDisconnect):
        a.receive_json()


def test_bad_frame_gets_error_and_connection_survives(client, stack):
    a = stack.enter_context(client.websocket_connect("/ws"))
    a.receive_json()
    a.send_text("not json")
    assert a.receive_json()["event"] == "error"
    a.send_json({"type": "msg", "text": "still here"})
    assert a.receive_json()["event"] == "no_partner"


def test_invalid_initial_preferences_use_defaults(client, stack):
    a = stack.enter_context(client.websocket_connect("/ws"))
    a.send_json(
        {
            "type": "prefs",
            "interests": ["music", 7],
            "mood": "flirting",
            "language": "english",
        }
    )
    assert a.receive_json()["event"] == "waiting"
    assert next(iter(main.matchmaker.preferences.values())) == DEFAULT_PREFERENCES


def test_dropped_socket_is_cleaned_up(client):
    with client.websocket_connect("/ws") as a:
        a.receive_json()
    assert not main.matchmaker.sockets
    assert not main.matchmaker.waiting


def test_message_rate_limit_drops_and_reports_with_id(client, stack):
    a, b = pair(client, stack)
    for i in range(1, 6):
        a.send_json({"type": "msg", "text": f"m{i}", "id": i})
    for i in range(1, 6):
        assert b.receive_json()["text"] == f"m{i}"
    a.send_json({"type": "msg", "text": "m6", "id": 6})
    r = a.receive_json()
    assert r["event"] == "rate_limited" and r["id"] == 6 and r["retry_after"] > 0
    # Typing is not limited; if m6 had been delivered it would arrive first.
    a.send_json({"type": "typing"})
    assert b.receive_json() == {"type": "typing"}


def test_message_rate_limit_is_shared_by_ip(client, stack):
    a, b = pair(client, stack)
    c, _ = pair(client, stack)

    for i in range(5):
        a.send_json({"type": "msg", "text": f"m{i}"})
    for i in range(5):
        assert b.receive_json()["text"] == f"m{i}"

    c.send_json({"type": "msg", "text": "over the shared limit"})
    assert c.receive_json()["event"] == "rate_limited"


def test_moderation_warns_then_bans_ip_and_closes_its_sockets(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "msg", "text": "You are an asshole", "id": 1})
    warning = a.receive_json()
    assert warning["event"] == "moderation_warning"
    assert warning["id"] == 1
    b.send_json({"type": "msg", "text": "message still gets through"})
    assert a.receive_json()["text"] == "message still gets through"

    a.send_json({"type": "msg", "text": "another asshole", "id": 2})
    restricted = a.receive_json()
    assert restricted["event"] == "restricted"
    assert restricted["id"] == 2
    assert restricted["retry_after"] == 600
    with pytest.raises(WebSocketDisconnect) as exc:
        a.receive_json()
    assert exc.value.code == 1008

    # Other sessions from the same IP are also removed from chat.
    assert b.receive_json()["event"] == "partner_left"
    assert b.receive_json()["event"] == "restricted"
    with pytest.raises(WebSocketDisconnect) as exc:
        b.receive_json()
    assert exc.value.code == 1008

    banned = stack.enter_context(client.websocket_connect("/ws"))
    assert banned.receive_json()["event"] == "restricted"
    with pytest.raises(WebSocketDisconnect) as exc:
        banned.receive_json()
    assert exc.value.code == 1008


def test_mild_profanity_is_delivered_but_still_escalates(client, stack):
    a, b = pair(client, stack)

    a.send_json({"type": "msg", "text": "Damn!", "id": 1})
    assert b.receive_json() == {"type": "msg", "text": "Damn!"}
    warning = a.receive_json()
    assert warning["event"] == "moderation_warning"
    assert warning["id"] == 1
    assert warning["delivered"] is True

    a.send_json({"type": "msg", "text": "Shit!", "id": 2})
    assert b.receive_json() == {"type": "msg", "text": "Shit!"}
    restricted = a.receive_json()
    assert restricted["event"] == "restricted"
    assert restricted["id"] == 2
    assert restricted["delivered"] is True

    with pytest.raises(WebSocketDisconnect) as exc:
        a.receive_json()
    assert exc.value.code == 1008
    assert b.receive_json()["event"] == "partner_left"
    assert b.receive_json()["event"] == "restricted"


def test_persistent_spammer_is_disconnected_with_1008(client, stack):
    a, b = pair(client, stack)
    for i in range(5):
        a.send_json({"type": "msg", "text": "x"})
    for i in range(5):
        a.send_json({"type": "msg", "text": "x"})
        assert a.receive_json()["event"] == "rate_limited"
    a.send_json({"type": "msg", "text": "x"})
    with pytest.raises(WebSocketDisconnect) as exc:
        a.receive_json()
    assert exc.value.code == 1008
    for _ in range(5):
        assert b.receive_json()["type"] == "msg"
    assert b.receive_json()["event"] == "partner_left"


def test_typed_commands_are_not_counted_as_messages(client, stack):
    a, b = pair(client, stack)
    for i in range(5):
        a.send_json({"type": "msg", "text": f"m{i}"})
    a.send_json({"type": "msg", "text": "/next"})  # budget is used up, command still works
    assert a.receive_json()["event"] == "waiting"
    for _ in range(5):
        assert b.receive_json()["type"] == "msg"
    assert b.receive_json()["event"] == "partner_left"


def test_stats_endpoint_reports_live_numbers(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "msg", "text": "hi"})
    assert b.receive_json()["text"] == "hi"
    r = client.get("/api/stats")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert r.json() == {
        "online": 2,
        "people_online": 2,
        "chatting": 2,
        "waiting": 0,
        "interest_counts": {},
        "messages_total": 1,
        "messages_per_minute": 1,
    }


def test_stats_drop_when_people_leave(client):
    with client.websocket_connect("/ws") as a:
        a.receive_json()
        assert client.get("/api/stats").json()["waiting"] == 1
    s = client.get("/api/stats").json()
    assert s["online"] == 0 and s["waiting"] == 0


def test_moderation_storage_failure_fails_closed(client, monkeypatch):
    class UnavailableStore:
        config = ModerationConfig()

        @staticmethod
        def active_ban_until(_ip):
            raise ModerationStorageError("database unavailable")

    monkeypatch.setattr(main, "moderation_store", UnavailableStore())
    with client.websocket_connect("/ws") as socket:
        response = socket.receive_json()
        assert response["event"] == "temporary_unavailable"
        with pytest.raises(WebSocketDisconnect) as exc:
            socket.receive_json()
    assert exc.value.code == 1013


def test_security_headers_and_legal_page(client):
    for path in ("/", "/chat", "/legal", "/api/stats"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert "default-src 'self'" in response.headers["content-security-policy"]
    legal = client.get("/legal")
    assert "18+" in legal.text
    assert "14 days" in legal.text
    assert "30 days" in legal.text
    assert "60 days" in legal.text


def test_websocket_origin_validation(client, monkeypatch):
    monkeypatch.delenv("ONLINEWSTRANGERS_ALLOWED_ORIGINS", raising=False)
    with client.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as rejected:
        frame = rejected.receive_json()
        assert frame["event"] == "error"
        with pytest.raises(WebSocketDisconnect) as exc:
            rejected.receive_json()
    assert exc.value.code == 1008

    with client.websocket_connect("/ws", headers={"origin": "http://testserver"}) as allowed:
        assert allowed.receive_json()["event"] == "waiting"


def test_invalid_device_id_is_sanitized_before_matching_and_reporting(client, stack):
    a = stack.enter_context(client.websocket_connect("/ws?device=short"))
    a.send_json({"type": "prefs", "interests": ["cricket"], "mood": "casual"})
    assert a.receive_json()["event"] == "waiting"
    b = stack.enter_context(client.websocket_connect("/ws?device=valid-device-identifier-01"))
    b.send_json({"type": "prefs", "interests": ["cricket"], "mood": "casual"})
    assert b.receive_json()["event"] == "connected"
    assert a.receive_json()["event"] == "connected"

    a.send_json({"type": "report", "category": "spam"})
    assert a.receive_json()["event"] == "report_error"


def test_report_rate_limit_applies_per_connection(client, stack):
    a = stack.enter_context(client.websocket_connect("/ws?device=reporter-device-identifier-99"))
    a.send_json({"type": "prefs", "interests": ["cricket"], "mood": "casual"})
    assert a.receive_json()["event"] == "waiting"
    b = stack.enter_context(client.websocket_connect("/ws?device=reported-device-identifier-99"))
    b.send_json({"type": "prefs", "interests": ["cricket"], "mood": "casual"})
    assert b.receive_json()["event"] == "connected"
    assert a.receive_json()["event"] == "connected"

    for _ in range(3):
        a.send_json({"type": "report", "category": "spam"})
        assert a.receive_json()["event"] == "report_received"

    a.send_json({"type": "report", "category": "spam"})
    limited = a.receive_json()
    assert limited["event"] == "report_error"
    assert "wait" in limited["text"].lower()


def test_moderation_engine_is_cached_per_store(client, monkeypatch, tmp_path):
    first = main._moderation_engine()
    second = main._moderation_engine()
    assert first is second

    replacement = ModerationStore(tmp_path / "other.sqlite3")
    monkeypatch.setattr(main, "moderation_store", replacement)
    assert main._moderation_engine() is not first
    assert main._moderation_engine().store is replacement
    replacement.close()


def test_ws_heartbeat_pings_idle_socket_and_pong_skips_ban_lookup(client, stack, monkeypatch):
    monkeypatch.setattr(main, "WS_HEARTBEAT_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(main, "WS_HEARTBEAT_TIMEOUT_SECONDS", 0.5)

    a, b = pair(client, stack)
    ban_checks = 0
    engine = main._moderation_engine()
    original_check_ban = engine.check_ban

    def counting_check_ban(*args, **kwargs):
        nonlocal ban_checks
        ban_checks += 1
        return original_check_ban(*args, **kwargs)

    monkeypatch.setattr(engine, "check_ban", counting_check_ban)

    ping = a.receive_json()
    assert ping["type"] == "ping"
    assert isinstance(ping["ts"], int)

    a.send_json({"type": "pong", "ts": ping["ts"]})
    # Client-initiated ping also gets a pong without querying check_ban.
    a.send_json({"type": "ping", "ts": 12345})
    assert a.receive_json() == {"type": "pong", "ts": 12345}
    assert ban_checks == 0

    # Chat remains fully usable afterward.
    a.send_json({"type": "msg", "text": "still alive"})
    received = b.receive_json()
    while received.get("type") == "ping":
        b.send_json({"type": "pong", "ts": received["ts"]})
        received = b.receive_json()
    assert received["text"] == "still alive"


def test_ws_heartbeat_disconnects_unresponsive_socket_and_notifies_partner(
    client, stack, monkeypatch
):
    monkeypatch.setattr(main, "WS_HEARTBEAT_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(main, "WS_HEARTBEAT_TIMEOUT_SECONDS", 0.05)

    a, b = pair(client, stack)
    # Socket a ignores ping and gets closed with 1001; b stays alive by ponging.
    ping_a = a.receive_json()
    assert ping_a["type"] == "ping"

    saw_partner_left = False
    for _ in range(5):
        frame = b.receive_json()
        if frame.get("type") == "ping":
            b.send_json({"type": "pong", "ts": frame["ts"]})
            continue
        if frame.get("event") == "partner_left":
            saw_partner_left = True
            break
    assert saw_partner_left

    with pytest.raises(WebSocketDisconnect) as exc:
        a.receive_json()
    assert exc.value.code == 1001
    assert client.get("/api/stats").json()["online"] == 1


def test_reported_pair_does_not_rematch_after_reconnect(client, stack):
    prefs = {"type": "prefs", "interests": ["cricket"], "mood": "casual", "language": "english"}
    a1 = stack.enter_context(client.websocket_connect("/ws?device=victim-device-identifier-01"))
    a1.send_json(prefs)
    assert a1.receive_json()["event"] == "waiting"

    b1 = stack.enter_context(client.websocket_connect("/ws?device=abuser-device-identifier-01"))
    b1.send_json(prefs)
    assert b1.receive_json()["event"] == "connected"
    a1_connected = a1.receive_json()
    assert a1_connected["event"] == "connected"
    assert a1_connected["active_mode"] == "casual"

    a1.send_json({"type": "report", "category": "harassment"})
    assert a1.receive_json()["event"] == "report_received"

    a1.send_json({"type": "exit"})
    assert b1.receive_json()["event"] == "partner_left"
    b1.send_json({"type": "exit"})

    a2 = stack.enter_context(client.websocket_connect("/ws?device=victim-device-identifier-01"))
    a2.send_json(prefs)
    assert a2.receive_json()["event"] == "waiting"

    b2 = stack.enter_context(client.websocket_connect("/ws?device=abuser-device-identifier-01"))
    b2.send_json(prefs)
    assert b2.receive_json()["event"] == "waiting"
    assert client.get("/api/stats").json()["waiting"] == 2


def test_ws_slash_wyr_and_activity_vote_flow(client, stack):
    a, b = pair(client, stack)
    a.send_json({"type": "msg", "text": "/wyr"})

    prompt_a = a.receive_json()
    prompt_b = b.receive_json()
    assert prompt_a["type"] == "activity"
    assert prompt_a["mode"] == "wyr"
    assert prompt_a["event"] == "prompt"
    assert prompt_a == prompt_b

    prompt_id = prompt_a["payload"]["prompt_id"]
    a.send_json(
        {
            "type": "activity",
            "mode": "wyr",
            "action": "vote",
            "payload": {"choice": "a", "prompt_id": prompt_id},
        }
    )
    assert a.receive_json()["event"] == "voted"
    assert b.receive_json()["event"] == "partner_voted"

    b.send_json(
        {
            "type": "activity",
            "mode": "wyr",
            "action": "vote",
            "payload": {"choice": "a", "prompt_id": prompt_id},
        }
    )
    reveal_a = a.receive_json()
    reveal_b = b.receive_json()
    assert reveal_a["event"] == reveal_b["event"] == "reveal"
    assert reveal_a["payload"]["matched"] is True


def test_ws_speed_chat_auto_start_validation_and_rate_limit(client, stack):
    prefs = {
        "type": "prefs",
        "interests": ["music"],
        "mood": "speed_chat",
        "language": "english",
    }
    a = stack.enter_context(client.websocket_connect("/ws"))
    a.send_json(prefs)
    assert a.receive_json()["event"] == "waiting"

    b = stack.enter_context(client.websocket_connect("/ws"))
    b.send_json(prefs)
    b_connected = b.receive_json()
    a_connected = a.receive_json()
    assert b_connected["active_mode"] == a_connected["active_mode"] == "speed_chat"
    assert b.receive_json()["event"] == "started"
    assert a.receive_json()["event"] == "started"

    # Invalid activity frame gets an error without disconnecting.
    a.send_json({"type": "activity", "mode": "bogus", "action": "start"})
    assert a.receive_json()["event"] == "error"

    # Activity rate limit (12 / 10s) triggers rate_limited.
    for _ in range(11):
        a.send_json({"type": "activity", "mode": "wyr", "action": "start"})
        assert a.receive_json()["event"] == "prompt"
        assert b.receive_json()["event"] == "prompt"
    a.send_json({"type": "activity", "mode": "wyr", "action": "start"})
    assert a.receive_json()["event"] == "rate_limited"


def test_activity_static_assets_are_served(client):
    chat_html = client.get("/chat")
    assert chat_html.status_code == 200
    assert "/css/activities.css" in chat_html.text
    assert 'id="activities-dialog"' in chat_html.text
    assert client.get("/css/activities.css").status_code == 200
    assert client.get("/js/activities.js").status_code == 200


def test_events_api_tracks_live_waiting_and_chatting_counts_and_pairs_event_users(client, stack):
    landing = client.get("/")
    assert landing.status_code == 200
    assert "/js/landing.js" in landing.text
    assert 'id="events-grid"' in landing.text
    assert client.get("/js/landing.js").status_code == 200

    a = stack.enter_context(client.websocket_connect("/ws"))
    a.send_json({"type": "prefs", "interests": ["cricket"], "event_id": "cricket-night"})
    assert a.receive_json()["event"] == "waiting"

    events_waiting = client.get("/api/events")
    assert events_waiting.status_code == 200
    assert events_waiting.headers["cache-control"] == "no-store"
    all_events = events_waiting.json()["live"] + events_waiting.json()["upcoming"]
    cricket = next(item for item in all_events if item["id"] == "cricket-night")
    assert cricket["waiting"] == 1
    assert cricket["chatting"] == 0
    assert cricket["active"] == 1

    b = stack.enter_context(client.websocket_connect("/ws"))
    b.send_json({"type": "prefs", "interests": ["cricket"], "event_id": "cricket-night"})
    b_connected = b.receive_json()
    a_connected = a.receive_json()
    assert b_connected["event_id"] == a_connected["event_id"] == "cricket-night"

    events_chatting = client.get("/api/events").json()
    cricket_after = next(
        item
        for item in events_chatting["live"] + events_chatting["upcoming"]
        if item["id"] == "cricket-night"
    )
    assert cricket_after["waiting"] == 0
    assert cricket_after["chatting"] == 2
    assert cricket_after["active"] == 2


def test_ws_rematch_code_end_to_end_and_join_rate_limit(client, stack):
    prefs = {"type": "prefs", "interests": ["music"], "mood": "casual", "language": "english"}
    a1 = stack.enter_context(client.websocket_connect("/ws?device=rematch-user-alpha-01"))
    a1.send_json(prefs)
    assert a1.receive_json()["event"] == "waiting"

    b1 = stack.enter_context(client.websocket_connect("/ws?device=rematch-user-beta-02"))
    b1.send_json(prefs)
    assert b1.receive_json()["event"] == "connected"
    assert a1.receive_json()["event"] == "connected"

    a1.send_json({"type": "rematch", "action": "request"})
    assert a1.receive_json()["event"] == "requested"
    assert b1.receive_json()["event"] == "offered"

    b1.send_json({"type": "rematch", "action": "accept"})
    created_a = a1.receive_json()
    created_b = b1.receive_json()
    assert created_a["event"] == created_b["event"] == "created"
    code = created_a["code"]

    a1.send_json({"type": "exit"})
    assert b1.receive_json()["event"] == "partner_left"
    b1.send_json({"type": "exit"})

    # Reconnect via room_code in prefs frame.
    a2 = stack.enter_context(client.websocket_connect("/ws?device=rematch-user-alpha-01"))
    a2.send_json({"type": "prefs", "room_code": code})
    waiting = a2.receive_json()
    assert waiting["event"] == "waiting"
    assert waiting["rematch"] is True

    b2 = stack.enter_context(client.websocket_connect("/ws?device=rematch-user-beta-02"))
    b2.send_json({"type": "prefs", "room_code": code})
    assert b2.receive_json()["rematch"] is True
    assert a2.receive_json()["rematch"] is True

    # Brute-force rematch join attempts are rate-limited at 5 / 60s.
    prober = stack.enter_context(client.websocket_connect("/ws?device=rematch-prober-03"))
    prober.send_json({"type": "prefs"})
    assert prober.receive_json()["event"] == "waiting"
    for _ in range(5):
        prober.send_json({"type": "rematch", "action": "join", "code": "AAAA-BBBB"})
        assert "invalid or expired" in prober.receive_json()["text"].lower()
    prober.send_json({"type": "rematch", "action": "join", "code": "AAAA-BBBB"})
    assert "too many" in prober.receive_json()["text"].lower()

    assert client.get("/js/rematch.js").status_code == 200
    assert client.get("/js/local_stats.js").status_code == 200


def test_ws_activity_user_text_is_moderated_and_recorded_for_reports(client, stack):
    a, b = pair(client, stack)

    # Start 20Q via slash command.
    a.send_json({"type": "msg", "text": "/20q"})
    assert a.receive_json()["payload"]["role"] == "thinker"
    assert b.receive_json()["payload"]["role"] == "guesser"

    # Sensitive contact info inside 20Q secret is blocked before reaching partner.
    a.send_json(
        {
            "type": "activity",
            "mode": "twenty_q",
            "action": "set_secret",
            "payload": {"secret": "Visit https://evil.example", "category": "thing"},
        }
    )
    warning = a.receive_json()
    assert warning["event"] == "moderation_warning"
    assert warning["delivered"] is False

    # Clean secret succeeds and is stored in the room's report evidence snapshot.
    a.send_json(
        {
            "type": "activity",
            "mode": "twenty_q",
            "action": "set_secret",
            "payload": {"secret": "Mount Everest", "category": "place"},
        }
    )
    assert a.receive_json()["event"] == "playing"
    guesser_play = b.receive_json()
    assert guesser_play["event"] == "playing"
    assert "secret" not in guesser_play["payload"]

    # Blocked term inside Two Truths & a Lie is also rejected before relay.
    a.send_json({"type": "msg", "text": "/2t1l"})
    assert a.receive_json()["event"] == "setup"
    assert b.receive_json()["event"] == "setup"
    a.send_json(
        {
            "type": "activity",
            "mode": "two_truths",
            "action": "submit",
            "payload": {
                "statements": ["I like coffee", "You are an asshole", "I like books"],
                "lie_index": 0,
            },
        }
    )
    blocked_warn = a.receive_json()
    assert blocked_warn["event"] == "moderation_warning"
    assert blocked_warn["delivered"] is False

    # Slash commands /pomo and /prompt work cleanly.
    a.send_json({"type": "msg", "text": "/pomo"})
    assert a.receive_json()["mode"] == "pomodoro"
    assert b.receive_json()["mode"] == "pomodoro"

    a.send_json({"type": "msg", "text": "/prompt"})
    assert a.receive_json()["mode"] == "language_practice"
    assert b.receive_json()["mode"] == "language_practice"
