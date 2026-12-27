import asyncio
import contextlib
import json
import logging
import math
import os
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.events import EventSchedule
from app.matching import (
    DEFAULT_PREFERENCES,
    INTERESTS,
    LANGUAGES,
    MOODS,
    MatchingConfig,
    MatchingPreferences,
    preferences_from_frame,
)
from app.matchmaker import Matchmaker
from app.metrics import MetricsCollector
from app.moderation import (
    ModerationConfig,
    ModerationDecision,
    ModerationEngine,
    ModerationStorageError,
    ModerationStore,
    resolve_client_ip,
)
from app.moderation.engine import clean_device_id
from app.moderation.evidence import EvidenceKeyError, validate_evidence_key
from app.moderation.ip import device_key, ip_key, validate_ban_secret
from app.moderation.reports import REPORT_CATEGORIES
from app.ratelimit import SlidingWindowLimiter

# --------------------------------------------------
# Configuration
# --------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
INDEX_FILE = STATIC_DIR / "landing.html"
CHAT_FILE = STATIC_DIR / "index.html"
LEGAL_FILE = STATIC_DIR / "legal.html"

# Rejected messages tolerated per minute before the socket is closed.
STRIKE_RULES = ((5, 60.0),)
# Report submissions tolerated per minute per connection.
REPORT_RULES = ((3, 60.0),)
# Client-initiated heartbeat pings tolerated per minute per connection.
PING_RULES = ((12, 60.0),)
# In-room activity actions tolerated per 10 seconds per connection.
ACTIVITY_RULES = ((12, 10.0),)
# Rematch code join attempts tolerated per minute per connection.
REMATCH_JOIN_RULES = ((5, 60.0),)
METRICS_FLUSH_INTERVAL_SECONDS = 30.0
ALLOWED_ACTIVITY_MODES = frozenset(
    {
        "wyr",
        "trivia",
        "speed_chat",
        "twenty_q",
        "two_truths",
        "pomodoro",
        "language_practice",
    }
)
SLASH_ACTIVITY_COMMANDS = {
    "/wyr": ("wyr", "start"),
    "/trivia": ("trivia", "start"),
    "/speed": ("speed_chat", "start"),
    "/20q": ("twenty_q", "start"),
    "/2t1l": ("two_truths", "start"),
    "/pomo": ("pomodoro", "open"),
    "/prompt": ("language_practice", "next"),
}
PREFERENCE_FRAME_TIMEOUT_SECONDS = 1.0
WS_HEARTBEAT_INTERVAL_SECONDS = 25.0
WS_HEARTBEAT_TIMEOUT_SECONDS = 15.0

CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_POLICY = 1008
CLOSE_TRY_AGAIN_LATER = 1013

logger = logging.getLogger(__name__)


def _allowed_ws_origins() -> frozenset[str]:
    raw = os.environ.get("ONLINEWSTRANGERS_ALLOWED_ORIGINS", "")
    return frozenset(item.strip().rstrip("/").casefold() for item in raw.split(",") if item.strip())


def _is_allowed_ws_origin(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    if origin is None:
        return True
    parsed = urlsplit(origin.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    normalized = f"{parsed.scheme.casefold()}://{parsed.netloc.casefold()}"
    allowed = _allowed_ws_origins()
    if allowed:
        return normalized in allowed
    host = ws.headers.get("host", "").strip().casefold()
    return bool(host) and parsed.netloc.casefold() == host


async def _receive_initial_preferences(
    ws: WebSocket,
) -> tuple[MatchingPreferences, str | None, str | None, asyncio.Task[str] | None]:
    """Wait briefly for the prefs-first protocol while retaining legacy clients."""

    pending_receive = asyncio.create_task(ws.receive_text())
    completed, _ = await asyncio.wait((pending_receive,), timeout=PREFERENCE_FRAME_TIMEOUT_SECONDS)
    if not completed:
        return DEFAULT_PREFERENCES, None, None, pending_receive
    raw = pending_receive.result()

    try:
        frame = json.loads(raw)
    except (ValueError, TypeError):
        return DEFAULT_PREFERENCES, None, raw, None
    if isinstance(frame, dict) and frame.get("type") == "prefs":
        raw_room_code = frame.get("room_code")
        room_code = (
            raw_room_code if isinstance(raw_room_code, str) and raw_room_code.strip() else None
        )
        return (
            preferences_from_frame(frame, valid_event_ids=event_schedule.event_ids()),
            room_code,
            None,
            None,
        )
    return DEFAULT_PREFERENCES, None, raw, None


# --------------------------------------------------
# Application
# --------------------------------------------------


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    validate_ban_secret()
    validate_evidence_key()
    try:
        await asyncio.to_thread(moderation_store.cleanup_expired_data)
    except ModerationStorageError:
        logger.exception("Moderation retention cleanup failed during startup")
        raise

    cleanup_task = asyncio.create_task(_periodic_retention_cleanup())
    metrics_task = asyncio.create_task(_periodic_metrics_flush())
    try:
        yield
    finally:
        cleanup_task.cancel()
        metrics_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cleanup_task
        with contextlib.suppress(asyncio.CancelledError):
            await metrics_task
        try:
            await asyncio.to_thread(metrics_collector.flush_to_store, moderation_store)
        except ModerationStorageError:
            logger.exception("Metrics flush failed during shutdown")
        if hasattr(moderation_store, "close"):
            await asyncio.to_thread(moderation_store.close)


async def _periodic_retention_cleanup() -> None:
    while True:
        await asyncio.sleep(60)
        matchmaker.prune_rematch_codes()
        try:
            await asyncio.to_thread(moderation_store.cleanup_expired_data)
        except ModerationStorageError:
            logger.exception("Periodic moderation retention cleanup failed")


async def _periodic_metrics_flush() -> None:
    while True:
        await asyncio.sleep(METRICS_FLUSH_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(metrics_collector.flush_to_store, moderation_store)
        except ModerationStorageError:
            logger.exception("Periodic metrics flush failed")


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; connect-src 'self' ws: wss:; img-src 'self' data:; "
        "style-src 'self'; script-src 'self'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'",
    )
    return response


metrics_collector = MetricsCollector()
matching_config = MatchingConfig.from_environment(os.environ)
matchmaker = Matchmaker(matching_config=matching_config, metrics=metrics_collector)
event_schedule = EventSchedule.from_environment(os.environ)
moderation_config = ModerationConfig.from_environment(os.environ)
moderation_store = ModerationStore(
    os.environ.get("ONLINEWSTRANGERS_MODERATION_DB", "onlinewstrangers.sqlite3"),
    config=moderation_config,
)
connections_by_ip: dict[str, set[WebSocket]] = {}
identities_by_ws: dict[WebSocket, tuple[str, str | None]] = {}
_engine_cache: tuple[object, ModerationEngine] | None = None


def _moderation_engine() -> ModerationEngine:
    """Return a cached engine bound to the current store instance.

    Keying on the store object avoids recompiling filter regexes on every frame
    while still honoring test or startup replacements of `moderation_store`.
    """

    global _engine_cache
    store = moderation_store
    if _engine_cache is None or _engine_cache[0] is not store:
        _engine_cache = (store, ModerationEngine(store))
    return _engine_cache[1]


# --------------------------------------------------
# HTTP Routes
# --------------------------------------------------


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(INDEX_FILE)


@app.get("/chat", include_in_schema=False)
async def chat() -> FileResponse:
    return FileResponse(CHAT_FILE)


@app.get("/legal", include_in_schema=False)
async def legal() -> FileResponse:
    return FileResponse(LEGAL_FILE)


@app.get("/api/stats")
async def stats() -> JSONResponse:
    return JSONResponse(
        matchmaker.stats(),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/matching-options")
async def matching_options() -> JSONResponse:
    return JSONResponse(
        {
            "interests": INTERESTS,
            "moods": MOODS,
            "languages": LANGUAGES,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/events")
async def events() -> JSONResponse:
    return JSONResponse(
        event_schedule.list_events(matchmaker.event_counts()),
        headers={"Cache-Control": "no-store"},
    )


# --------------------------------------------------
# WebSocket Rate Limiting
# --------------------------------------------------


class ConnLimits:
    """Rate-limit state for one connection."""

    def __init__(self) -> None:
        self.strikes = SlidingWindowLimiter(STRIKE_RULES)
        self.reports = SlidingWindowLimiter(REPORT_RULES)
        self.pings = SlidingWindowLimiter(PING_RULES)
        self.activity = SlidingWindowLimiter(ACTIVITY_RULES)
        self.rematch_joins = SlidingWindowLimiter(REMATCH_JOIN_RULES)


async def _handle_heartbeat_frame(
    ws: WebSocket,
    raw: str,
    limits: ConnLimits,
) -> bool:
    """Handle ping/pong frames before moderation checks to avoid DB overhead."""

    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return False
    if not isinstance(parsed, dict):
        return False
    kind = parsed.get("type")
    if kind == "pong":
        return True
    if kind == "ping":
        if limits.pings.check() > 0:
            return True
        ts = parsed.get("ts")
        reply: dict[str, object] = {"type": "pong"}
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            reply["ts"] = ts
        await ws.send_json(reply)
        return True
    return False


async def _receive_text_with_heartbeat(
    ws: WebSocket,
    pending_receive: asyncio.Task[str] | None,
) -> tuple[str | None, asyncio.Task[str] | None]:
    """Wait for the next text frame, probing idle sockets with a JSON ping."""

    receive_task = (
        pending_receive if pending_receive is not None else asyncio.create_task(ws.receive_text())
    )
    try:
        if WS_HEARTBEAT_INTERVAL_SECONDS <= 0:
            return await receive_task, None

        completed, _ = await asyncio.wait((receive_task,), timeout=WS_HEARTBEAT_INTERVAL_SECONDS)
        if completed:
            return receive_task.result(), None

        try:
            await ws.send_json({"type": "ping", "ts": int(time.time())})
        except (RuntimeError, WebSocketDisconnect):
            return None, receive_task

        completed, _ = await asyncio.wait((receive_task,), timeout=WS_HEARTBEAT_TIMEOUT_SECONDS)
        if completed:
            return receive_task.result(), None

        return None, receive_task
    except BaseException:
        if not receive_task.done():
            receive_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, RuntimeError, WebSocketDisconnect):
            await receive_task
        raise


def _restriction_text(retry_after: int) -> str:
    if retry_after <= 0:
        return "This connection is restricted from chatting."
    if retry_after >= 24 * 60 * 60:
        duration = f"{math.ceil(retry_after / (24 * 60 * 60))} days"
    elif retry_after >= 60 * 60:
        duration = f"{math.ceil(retry_after / (60 * 60))} hours"
    elif retry_after >= 60:
        duration = f"{math.ceil(retry_after / 60)} minutes"
    else:
        duration = f"{retry_after} seconds"
    return f"You are temporarily blocked from chatting. Try again in about {duration}."


async def _send_restriction(
    ws: WebSocket,
    retry_after: int,
    frame: dict | None = None,
    delivered: bool = False,
) -> None:
    msg_id = frame.get("id") if frame else None
    await ws.send_json(
        {
            "type": "system",
            "event": "restricted",
            "text": _restriction_text(retry_after),
            "retry_after": retry_after,
            "id": msg_id if isinstance(msg_id, int) else None,
            "delivered": delivered,
        }
    )


async def _send_temporary_failure(ws: WebSocket, frame: dict | None = None) -> None:
    """Fail closed without exposing database implementation details."""

    msg_id = frame.get("id") if frame else None
    await ws.send_json(
        {
            "type": "system",
            "event": "temporary_unavailable",
            "text": "Chat is temporarily unavailable. Please try again later.",
            "id": msg_id if isinstance(msg_id, int) else None,
        }
    )


async def _matchmaking_eligibility(ws: WebSocket) -> bool:
    identity = identities_by_ws.get(ws)
    if identity is None:
        return False
    try:
        existing_ban = await asyncio.to_thread(_moderation_engine().check_ban, *identity)
    except ModerationStorageError:
        logger.exception("Moderation storage failed while checking queue eligibility")
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await _send_temporary_failure(ws)
            await ws.close(code=CLOSE_TRY_AGAIN_LATER)
        return False
    if existing_ban is not None:
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await _send_restriction(ws, math.ceil(existing_ban.retry_after))
            await ws.close(code=CLOSE_POLICY)
        return False
    return True


matchmaker.set_eligibility_check(_matchmaking_eligibility)


async def _restrict_other_connections(
    ip: str,
    current: WebSocket,
    retry_after: int,
) -> None:
    for ws in tuple(connections_by_ip.get(ip, ())):
        if ws is current:
            continue
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await _send_restriction(ws, retry_after)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await matchmaker.disconnect(ws)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await ws.close(code=CLOSE_POLICY)


def _extract_activity_user_texts(
    mode: str,
    action: str,
    payload: dict,
) -> list[str]:
    """Return all user-authored text fields that must pass moderation."""
    if mode == "twenty_q" and action == "set_secret":
        secret = payload.get("secret")
        return [secret] if isinstance(secret, str) and secret.strip() else []
    if mode == "two_truths" and action == "submit":
        statements = payload.get("statements")
        if isinstance(statements, list):
            return [s for s in statements if isinstance(s, str) and s.strip()]
    if mode == "pomodoro" and action == "set_goal":
        goal = payload.get("goal")
        return [goal] if isinstance(goal, str) and goal.strip() else []
    return []


async def _moderate_activity_texts(
    ws: WebSocket,
    texts: list[str],
    limits: ConnLimits,
    ip: str,
    device_id: str | None,
) -> tuple[bool, int | None]:
    """Run user-authored activity text through ModerationEngine before relay."""
    for text in texts:
        try:
            decision = await asyncio.to_thread(
                _moderation_engine().evaluate_message, ip, text, device_id
            )
        except ModerationStorageError:
            logger.exception("Moderation storage failed while evaluating activity text")
            await _send_temporary_failure(ws)
            return False, CLOSE_TRY_AGAIN_LATER

        if decision.rate_limited:
            close_code = await reject_message(ws, {}, decision.retry_after, limits)
            return False, close_code

        if decision.reason == "sensitive_info":
            await _send_moderation_warning(ws, {}, decision, delivered=False)
            return False, None

        if decision.blocked and decision.reason == "blocked_term" and not decision.banned:
            await _send_moderation_warning(ws, {}, decision, delivered=False)
            return False, None

        if decision.banned:
            retry_after = math.ceil(decision.retry_after)
            await _send_restriction(ws, retry_after, {}, delivered=False)
            await matchmaker.disconnect(ws)
            await _restrict_other_connections(ip, ws, retry_after)
            return False, CLOSE_POLICY

        if decision.warning:
            await _send_moderation_warning(ws, {}, decision, delivered=True)

        if not decision.allowed or decision.blocked:
            await ws.send_json(
                {
                    "type": "system",
                    "event": "error",
                    "text": "That text could not be submitted.",
                }
            )
            return False, None

    return True, None


async def reject_message(
    ws: WebSocket,
    frame: dict,
    wait: float,
    limits: ConnLimits,
) -> int | None:
    """Tell the sender their message was dropped."""

    if limits.strikes.check() > 0:
        return CLOSE_POLICY

    msg_id = frame.get("id")

    await ws.send_json(
        {
            "type": "system",
            "event": "rate_limited",
            "text": "Slow down. That message was not delivered.",
            "retry_after": round(wait, 1),
            "id": msg_id if isinstance(msg_id, int) else None,
        }
    )

    return None


# --------------------------------------------------
# WebSocket Message Handling
# --------------------------------------------------


async def handle_frame(
    ws: WebSocket,
    raw: str,
    limits: ConnLimits,
    ip: str,
    device_id: str | None = None,
) -> int | None:
    """Process one client frame. Returns a close code when needed."""

    frame = None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            frame = parsed
    except (ValueError, TypeError):
        pass

    kind = frame.get("type") if frame is not None else None
    if kind != "report":
        try:
            existing_ban = await asyncio.to_thread(_moderation_engine().check_ban, ip, device_id)
        except ModerationStorageError:
            logger.exception("Moderation storage failed while checking an active ban")
            await _send_temporary_failure(ws)
            return CLOSE_TRY_AGAIN_LATER
        if existing_ban is not None:
            await _send_restriction(ws, math.ceil(existing_ban.retry_after))
            return CLOSE_POLICY

    if frame is None or not isinstance(kind, str):
        await ws.send_json(
            {
                "type": "system",
                "event": "error",
                "text": "Bad frame.",
            }
        )
        return None

    if kind == "report":
        if limits.reports.check() > 0:
            await ws.send_json(
                {
                    "type": "system",
                    "event": "report_error",
                    "text": "Please wait before submitting another report.",
                }
            )
            return None
        category = frame.get("category")
        message_id = frame.get("message_id")
        if (
            not isinstance(category, str)
            or category not in REPORT_CATEGORIES
            or (
                message_id is not None
                and (
                    not isinstance(message_id, str)
                    or not 1 <= len(message_id) <= 100
                    or not matchmaker.has_message(ws, message_id)
                )
            )
        ):
            await ws.send_json(
                {
                    "type": "system",
                    "event": "report_error",
                    "text": "That report could not be submitted.",
                }
            )
            return None

        report_context = matchmaker.report_context(ws)
        reporter_identity = identities_by_ws.get(ws)
        if report_context is None or reporter_identity is None:
            await ws.send_json(
                {
                    "type": "system",
                    "event": "report_error",
                    "text": "You can only report someone while chatting with them.",
                }
            )
            return None

        partner, conversation_id, snapshot = report_context
        reported_identity = identities_by_ws.get(partner)
        if reported_identity is None or not reporter_identity[1] or not reported_identity[1]:
            await ws.send_json(
                {
                    "type": "system",
                    "event": "report_error",
                    "text": "That report could not be submitted.",
                }
            )
            return None

        try:
            await asyncio.to_thread(
                moderation_store.record_report,
                conversation_id,
                category,
                reporter_identity[0],
                reporter_identity[1],
                reported_identity[0],
                reported_identity[1],
                snapshot,
                reported_raw_ip=reported_identity[0],
            )
        except ModerationStorageError:
            logger.exception("Moderation storage failed while recording a report")
            await _send_temporary_failure(ws)
            return CLOSE_TRY_AGAIN_LATER
        except EvidenceKeyError:
            logger.exception("Evidence encryption failed while recording a report")
            await _send_temporary_failure(ws)
            return CLOSE_TRY_AGAIN_LATER
        except ValueError:
            await ws.send_json(
                {
                    "type": "system",
                    "event": "report_error",
                    "text": "That report could not be submitted.",
                }
            )
            return None

        matchmaker.mark_reported_pair(ws, partner)
        metrics_collector.record_report()
        await ws.send_json(
            {
                "type": "system",
                "event": "report_received",
                "text": "Thanks. We received your report.",
            }
        )

    elif kind == "prefs":
        await matchmaker.set_preferences(
            ws,
            preferences_from_frame(frame, valid_event_ids=event_schedule.event_ids()),
        )

    elif kind == "msg":
        text = frame.get("text", "")
        if not isinstance(text, str):
            await ws.send_json(
                {
                    "type": "system",
                    "event": "error",
                    "text": "Bad message.",
                    "id": frame.get("id") if isinstance(frame.get("id"), int) else None,
                }
            )
            return None
        message_id = frame.get("message_id")
        reply_to = frame.get("reply_to")
        if (
            message_id is not None
            and (not isinstance(message_id, str) or not 1 <= len(message_id) <= 100)
        ) or (
            reply_to is not None
            and (not isinstance(reply_to, str) or not matchmaker.has_message(ws, reply_to))
        ):
            await ws.send_json(
                {
                    "type": "system",
                    "event": "error",
                    "text": "That message could not be sent.",
                    "id": frame.get("id") if isinstance(frame.get("id"), int) else None,
                }
            )
            return None
        command = text.strip()

        if command == "/exit":
            return CLOSE_NORMAL

        if command == "/next":
            await matchmaker.next_partner(ws)

        elif command in SLASH_ACTIVITY_COMMANDS:
            if limits.activity.check() > 0:
                await ws.send_json(
                    {
                        "type": "system",
                        "event": "rate_limited",
                        "text": "Slow down before starting another activity.",
                    }
                )
                return None
            mode, action = SLASH_ACTIVITY_COMMANDS[command]
            await matchmaker.handle_activity(ws, mode, action, {})

        elif command:
            try:
                decision = await asyncio.to_thread(
                    _moderation_engine().evaluate_message, ip, text, device_id
                )
            except ModerationStorageError:
                logger.exception("Moderation storage failed while evaluating a message")
                await _send_temporary_failure(ws, frame)
                return CLOSE_TRY_AGAIN_LATER

            if decision.rate_limited:
                return await reject_message(ws, frame, decision.retry_after, limits)

            if decision.reason == "sensitive_info":
                await _send_moderation_warning(ws, frame, decision, delivered=False)
                return None

            if decision.blocked and decision.reason == "blocked_term" and not decision.banned:
                await _send_moderation_warning(ws, frame, decision, delivered=False)
                return None

            delivered = False
            if decision.allowed:
                # The original, unnormalized message is the only text relayed.
                delivered = await matchmaker.relay(
                    ws,
                    text,
                    message_id=message_id,
                    reply_to=reply_to,
                )

            if decision.banned:
                retry_after = math.ceil(decision.retry_after)
                await _send_restriction(ws, retry_after, frame, delivered=delivered)
                await matchmaker.disconnect(ws)
                await _restrict_other_connections(ip, ws, retry_after)
                return CLOSE_POLICY

            if decision.warning:
                await _send_moderation_warning(ws, frame, decision, delivered=delivered)

            if decision.blocked:
                # Covers validation failures without exposing implementation
                # details or accidentally delivering the rejected text.
                await ws.send_json(
                    {
                        "type": "system",
                        "event": "error",
                        "text": "That message could not be sent.",
                        "id": frame.get("id") if isinstance(frame.get("id"), int) else None,
                    }
                )

    elif kind == "activity":
        if limits.activity.check() > 0:
            await ws.send_json(
                {
                    "type": "system",
                    "event": "rate_limited",
                    "text": "Slow down before making another move.",
                }
            )
            return None
        mode = frame.get("mode")
        action = frame.get("action")
        payload = frame.get("payload")
        if payload is None:
            payload = {}
        if (
            not isinstance(mode, str)
            or mode not in ALLOWED_ACTIVITY_MODES
            or not isinstance(action, str)
            or not isinstance(payload, dict)
        ):
            await ws.send_json(
                {
                    "type": "system",
                    "event": "error",
                    "text": "That activity action could not be processed.",
                }
            )
            return None
        user_texts = _extract_activity_user_texts(mode, action, payload)
        if user_texts:
            ok, close_code = await _moderate_activity_texts(ws, user_texts, limits, ip, device_id)
            if close_code is not None:
                return close_code
            if not ok:
                return None

        accepted = await matchmaker.handle_activity(ws, mode, action, payload)
        if accepted and user_texts:
            for item in user_texts:
                matchmaker.record_activity_text(ws, f"[{mode}] {item.strip()}")

    elif kind == "rematch":
        action = frame.get("action")
        code = frame.get("code")
        if action == "join":
            if limits.rematch_joins.check() > 0:
                await ws.send_json(
                    {
                        "type": "rematch",
                        "event": "error",
                        "text": "Too many rematch attempts. Please wait a minute.",
                    }
                )
                return None
            if not isinstance(code, str):
                await ws.send_json(
                    {
                        "type": "rematch",
                        "event": "error",
                        "text": "Enter a valid rematch code.",
                    }
                )
                return None
            await matchmaker.handle_rematch(ws, "join", code=code)
        elif action in {"request", "accept", "decline"}:
            if limits.activity.check() > 0:
                await ws.send_json(
                    {
                        "type": "system",
                        "event": "rate_limited",
                        "text": "Slow down before trying that again.",
                    }
                )
                return None
            await matchmaker.handle_rematch(ws, action)
        else:
            await ws.send_json(
                {
                    "type": "system",
                    "event": "error",
                    "text": "That rematch action could not be processed.",
                }
            )

    elif kind == "typing":
        await matchmaker.typing(ws)

    elif kind == "reaction":
        message_id = frame.get("message_id")
        emoji = frame.get("emoji")
        active = frame.get("active")
        if (
            not isinstance(message_id, str)
            or not isinstance(emoji, str)
            or not isinstance(active, bool)
            or not await matchmaker.react(ws, message_id, emoji, active)
        ):
            await ws.send_json(
                {
                    "type": "system",
                    "event": "error",
                    "text": "That reaction could not be sent.",
                }
            )

    elif kind == "next":
        await matchmaker.next_partner(ws)

    elif kind == "exit":
        return CLOSE_NORMAL

    return None


async def _send_moderation_warning(
    ws: WebSocket,
    frame: dict,
    decision: ModerationDecision,
    *,
    delivered: bool,
) -> None:
    """Use the established public WebSocket response without leaking rule data."""

    msg_id = frame.get("id")
    if decision.reason == "sensitive_info":
        text = (
            "This message was not sent because it may contain a link, phone number, "
            "or personal information. Remove it and try again. This privacy warning "
            "does not count as a violation or ban."
        )
    else:
        text = (
            "Please keep messages respectful. "
            + ("This message was delivered. " if delivered else "This message was not delivered. ")
            + "Further violations may temporarily block you from chatting."
        )
    await ws.send_json(
        {
            "type": "system",
            "event": "moderation_warning",
            "text": text,
            "id": msg_id if isinstance(msg_id, int) else None,
            "violations": decision.violation_count,
            "delivered": delivered,
        }
    )


# --------------------------------------------------
# WebSocket Endpoint
# --------------------------------------------------


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:

    await ws.accept()
    if not _is_allowed_ws_origin(ws):
        await ws.send_json(
            {
                "type": "system",
                "event": "error",
                "text": "Connection origin is not allowed.",
            }
        )
        await ws.close(code=CLOSE_POLICY)
        return

    client = ws.client
    if client is None:
        await ws.send_json(
            {
                "type": "system",
                "event": "error",
                "text": "Could not identify your connection address.",
            }
        )
        await ws.close(code=1011)
        return

    try:
        ip = resolve_client_ip(
            client.host,
            ws.headers,
            moderation_config.trusted_proxy_networks,
        )
    except ValueError:
        # Invalid direct or trusted-forwarded addresses are not assigned an
        # arbitrary identity bucket.
        await ws.send_json(
            {
                "type": "system",
                "event": "error",
                "text": "Could not identify your connection address.",
            }
        )
        await ws.close(code=CLOSE_POLICY)
        return

    # The browser sends its random device id as ?device=... when connecting.
    device_id = clean_device_id(ws.query_params.get("device"))

    try:
        connection_decision = await asyncio.to_thread(
            _moderation_engine().check_connection, ip, device_id
        )
    except ModerationStorageError:
        logger.exception("Moderation storage failed while accepting a connection")
        await _send_temporary_failure(ws)
        await ws.close(code=CLOSE_TRY_AGAIN_LATER)
        return
    if not connection_decision.allowed:
        await _send_restriction(ws, math.ceil(connection_decision.retry_after))
        await ws.close(code=CLOSE_POLICY)
        return

    limits = ConnLimits()
    close_code = CLOSE_NORMAL
    connections_by_ip.setdefault(ip, set()).add(ws)
    identities_by_ws[ws] = (ip, device_id)
    pending_receive: asyncio.Task[str] | None = None

    try:
        preferences, room_code, pending_raw, pending_receive = await _receive_initial_preferences(
            ws
        )
        try:
            existing_ban = await asyncio.to_thread(_moderation_engine().check_ban, ip, device_id)
        except ModerationStorageError:
            logger.exception("Moderation storage failed before queueing a connection")
            await _send_temporary_failure(ws)
            await ws.close(code=CLOSE_TRY_AGAIN_LATER)
            return
        if existing_ban is not None:
            await _send_restriction(ws, math.ceil(existing_ban.retry_after))
            await ws.close(code=CLOSE_POLICY)
            return

        hashed_device = device_key(device_id) if device_id else None
        metrics_collector.record_device_seen(hashed_device)
        if room_code is not None and limits.rematch_joins.check() > 0:
            await ws.send_json(
                {
                    "type": "rematch",
                    "event": "error",
                    "text": "Too many rematch attempts. Please wait a minute.",
                }
            )
            room_code = None

        await matchmaker.connect(
            ws,
            preferences=preferences,
            network_hash=ip_key(ip),
            device_hash=hashed_device,
            room_code=room_code,
        )
        while True:
            if pending_raw is not None:
                raw = pending_raw
                pending_raw = None
            else:
                task = pending_receive
                pending_receive = None
                raw, pending_receive = await _receive_text_with_heartbeat(ws, task)
                if raw is None:
                    close_code = CLOSE_GOING_AWAY
                    break

            if await _handle_heartbeat_frame(ws, raw, limits):
                continue

            code = await handle_frame(
                ws,
                raw,
                limits,
                ip,
                device_id,
            )

            if code is not None:
                close_code = code
                break

    except WebSocketDisconnect:
        return

    finally:
        if pending_receive is not None:
            if not pending_receive.done():
                pending_receive.cancel()
            with contextlib.suppress(asyncio.CancelledError, RuntimeError, WebSocketDisconnect):
                await pending_receive
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await matchmaker.disconnect(ws)
        identities_by_ws.pop(ws, None)
        ip_connections = connections_by_ip.get(ip)
        if ip_connections is not None:
            ip_connections.discard(ws)
            if not ip_connections:
                connections_by_ip.pop(ip, None)

    with contextlib.suppress(RuntimeError, WebSocketDisconnect):
        await ws.close(code=close_code)


# --------------------------------------------------
# Static Files
# --------------------------------------------------
# Keep this LAST because mounting at "/" catches all
# remaining HTTP paths.
#
# /css/base.css -> static/css/base.css
# /js/main.js   -> static/js/main.js
#
# The explicit "/" route above serves landing.html.

app.mount(
    "/",
    StaticFiles(directory=STATIC_DIR),
    name="static",
)
