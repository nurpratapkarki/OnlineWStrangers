"""Read-only private dashboard for moderation review."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.metrics import query_engagement_summary

SESSION_SECONDS = 8 * 60 * 60
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_FAILURE_LIMIT = 5
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
REPORT_ID_RE = re.compile(r"[0-9a-f]{32}")
COOKIE_NAME = "moderation_session"
LOGIN_CSRF_COOKIE = "dashboard_login_csrf"
logger = logging.getLogger(__name__)


def _moderation_path() -> Path:
    return Path(os.environ.get("ONLINEWSTRANGERS_MODERATION_DB", "onlinewstrangers.sqlite3"))


def _auth_path() -> Path:
    return Path(os.environ.get("DASHBOARD_AUTH_DB", "dashboard_auth.sqlite3"))


def _dashboard_secret() -> bytes:
    secret = os.environ.get("DASHBOARD_SECRET")
    if not secret or len(secret.encode("utf-8")) < 32:
        raise RuntimeError("DASHBOARD_SECRET must contain at least 32 characters.")
    return secret.encode("utf-8")


def _validate_database_paths() -> None:
    if _auth_path().resolve() == _moderation_path().resolve():
        raise RuntimeError("DASHBOARD_AUTH_DB must be separate from the moderation database.")


def _auth_connection() -> sqlite3.Connection:
    db = sqlite3.connect(_auth_path(), timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def initialize_auth_db() -> None:
    _validate_database_paths()
    path = _auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path, timeout=5) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS dashboard_admin (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                password_salt BLOB NOT NULL,
                password_hash BLOB NOT NULL,
                created_at REAL NOT NULL
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS dashboard_sessions (
                session_hash TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS dashboard_login_attempts (
                attempt_id INTEGER PRIMARY KEY,
                ip_hash TEXT NOT NULL,
                attempted_at REAL NOT NULL
            )"""
        )
        db.execute(
            """CREATE INDEX IF NOT EXISTS login_attempts_ip_time
            ON dashboard_login_attempts (ip_hash, attempted_at)"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS dashboard_login_lockouts (
                ip_hash TEXT PRIMARY KEY,
                locked_until REAL NOT NULL
            )"""
        )
    os.chmod(path, 0o600)


def hash_admin_password(password: str) -> tuple[bytes, bytes]:
    salt = secrets.token_bytes(16)
    password_hash = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=64,
        maxmem=64 * 1024 * 1024,
    )
    return salt, password_hash


def create_admin_account(password: str) -> None:
    if len(password) < 12 or len(password) > 1024:
        raise ValueError("Password must be between 12 and 1024 characters.")
    initialize_auth_db()
    salt, password_hash = hash_admin_password(password)
    with _auth_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute(
                """INSERT INTO dashboard_admin
                (id, password_salt, password_hash, created_at)
                VALUES (1, ?, ?, ?)""",
                (salt, password_hash, time.time()),
            )
        except sqlite3.IntegrityError as exc:
            db.rollback()
            raise RuntimeError("The dashboard admin account already exists.") from exc
        db.commit()


def _verify_admin_password(password: str, salt: bytes, expected_hash: bytes) -> bool:
    candidate = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=64,
        maxmem=64 * 1024 * 1024,
    )
    return hmac.compare_digest(candidate, expected_hash)


def _moderation_connection() -> sqlite3.Connection:
    database_uri = f"{_moderation_path().resolve().as_uri()}?mode=ro"
    db = sqlite3.connect(database_uri, uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only = ON")
    return db


@contextmanager
def _read_moderation_db() -> Iterator[sqlite3.Connection]:
    try:
        db = _moderation_connection()
    except sqlite3.Error as exc:
        raise RuntimeError("Moderation data is unavailable.") from exc
    try:
        yield db
    except sqlite3.Error as exc:
        raise RuntimeError("Moderation data is unavailable.") from exc
    finally:
        db.close()


def _escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def _utc(value: float | None) -> str:
    if value is None:
        return "—"
    return datetime.fromtimestamp(float(value), UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _short_hash(value: str) -> str:
    return value[:8]


def _logout_csrf_token(token: str) -> str:
    return hmac.new(
        _dashboard_secret(), b"logout-csrf:" + token.encode("ascii"), hashlib.sha256
    ).hexdigest()


def _page(title: str, content: str, *, logout_csrf: str | None = None) -> HTMLResponse:
    logout_control = (
        '<form method="post" action="/logout" class="logout-form">'
        f'<input type="hidden" name="csrf_token" value="{_escape(logout_csrf)}">'
        '<button type="submit" class="link-button">Log out</button></form>'
        if logout_csrf is not None
        else ""
    )
    nav = (
        '<nav><a href="/">Review queue</a><a href="/bans">Bans</a>'
        '<a href="/daily">Daily counts</a><a href="/audit">Audit log</a>'
        f"{logout_control}</nav>"
    )
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_escape(title)} — Moderation dashboard</title>
<style>
body{{font:16px/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#222}}
nav{{display:flex;gap:1rem;flex-wrap:wrap;align-items:center;border-bottom:1px solid #999;padding-bottom:1rem}}
.logout-form{{margin:0}} .link-button{{background:none;border:0;padding:0;color:#0645ad;text-decoration:underline;cursor:pointer;font:inherit}}
a{{color:#0645ad}} table{{border-collapse:collapse;width:100%;margin:1rem 0}}
th,td{{border:1px solid #aaa;text-align:left;padding:.5rem;vertical-align:top}}
pre,.transcript{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f4f4;padding:1rem}}
.warning{{border:2px solid #8a3200;background:#fff2e8;padding:.8rem}}
.group{{border:1px solid #aaa;padding:.5rem 1rem;margin:1rem 0}}
label{{display:block;margin:.75rem 0 .25rem}} input,select,button{{font:inherit;padding:.5rem}}
</style></head><body>{nav}<main>{content}</main></body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


def _login_page(request: Request, message: str = "", status_code: int = 200) -> HTMLResponse:
    nonce = secrets.token_urlsafe(32)
    signature = hmac.new(
        _dashboard_secret(), b"login-csrf:" + nonce.encode("ascii"), hashlib.sha256
    ).hexdigest()
    csrf_token = f"{nonce}.{signature}"
    content = ""
    if message:
        content = f'<p role="alert">{_escape(message)}</p>'
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in — Moderation dashboard</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:30rem;margin:4rem auto;padding:0 1rem}}
label{{display:block;margin:.75rem 0 .25rem}}input,button{{font:inherit;padding:.5rem;width:100%;box-sizing:border-box}}</style>
</head><body><main><h1>Moderation dashboard</h1>{content}
<form method="post" action="/login">
<input type="hidden" name="csrf_token" value="{_escape(csrf_token)}">
<label for="password">Admin password</label>
<input id="password" type="password" name="password" maxlength="1024" required autocomplete="current-password">
<button type="submit">Sign in</button></form></main></body></html>"""
    response = HTMLResponse(page, status_code=status_code, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        LOGIN_CSRF_COOKIE,
        csrf_token,
        max_age=LOGIN_WINDOW_SECONDS,
        httponly=True,
        secure=_secure_cookie(request),
        samesite="strict",
        path="/",
    )
    return response


def _secure_cookie(request: Request) -> bool:
    allow_local = os.environ.get("DASHBOARD_ALLOW_INSECURE_LOCALHOST", "").lower() in {
        "1",
        "true",
        "yes",
    }
    if not allow_local or request.client is None:
        return True
    try:
        return not ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        return True


def _valid_csrf(request: Request, form_token: str | None) -> bool:
    cookie_token = request.cookies.get(LOGIN_CSRF_COOKIE, "")
    if not form_token or not hmac.compare_digest(cookie_token, form_token):
        return False
    try:
        nonce, signature = form_token.split(".", 1)
    except ValueError:
        return False
    if (
        re.fullmatch(r"[A-Za-z0-9_-]{43}", nonce) is None
        or re.fullmatch(r"[0-9a-f]{64}", signature) is None
    ):
        return False
    expected = hmac.new(
        _dashboard_secret(), b"login-csrf:" + nonce.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature, expected)


def _session_cookie_value(token: str) -> str:
    signature = hmac.new(
        _dashboard_secret(), b"session:" + token.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{token}.{signature}"


def _session_token(request: Request) -> str | None:
    value = request.cookies.get(COOKIE_NAME, "")
    try:
        token, signature = value.rsplit(".", 1)
    except ValueError:
        return None
    if (
        re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None
        or re.fullmatch(r"[0-9a-f]{64}", signature) is None
    ):
        return None
    expected = hmac.new(
        _dashboard_secret(), b"session:" + token.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    return token


def _session_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _is_authenticated(request: Request) -> bool:
    token = _session_token(request)
    if token is None:
        return False
    with _auth_connection() as db:
        row = db.execute(
            "SELECT 1 FROM dashboard_sessions WHERE session_hash = ? AND expires_at > ?",
            (_session_hash(token), time.time()),
        ).fetchone()
    return row is not None


def _login_ip_hash(request: Request) -> str:
    host = request.client.host if request.client is not None else "unknown"
    try:
        host = ipaddress.ip_address(host).compressed
    except ValueError:
        pass
    return hmac.new(
        _dashboard_secret(), b"login-ip:" + host.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def _login_failure_count(db: sqlite3.Connection, ip_hash: str, now: float) -> int:
    db.execute(
        "DELETE FROM dashboard_login_attempts WHERE attempted_at <= ?",
        (now - LOGIN_WINDOW_SECONDS,),
    )
    return int(
        db.execute(
            "SELECT COUNT(*) FROM dashboard_login_attempts WHERE ip_hash = ? AND attempted_at > ?",
            (ip_hash, now - LOGIN_WINDOW_SECONDS),
        ).fetchone()[0]
    )


def _add_security_headers(response: Response) -> Response:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    _dashboard_secret()
    _validate_database_paths()
    initialize_auth_db()
    yield


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    return _add_security_headers(response)


def _database_unavailable() -> HTMLResponse:
    logger.exception("Dashboard could not read the moderation database")
    return _page("Unavailable", "<h1>Dashboard temporarily unavailable</h1>")


def _redirect_to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=303)


@app.get("/login", response_class=HTMLResponse)
async def login_form(request: Request) -> Response:
    if await asyncio.to_thread(_is_authenticated, request):
        return RedirectResponse("/", status_code=303)
    return _login_page(request)


def _perform_login(ip_hash: str, password: str, now: float) -> tuple[str, str | None]:
    with _auth_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "DELETE FROM dashboard_login_lockouts WHERE locked_until <= ?",
            (now,),
        )
        locked = db.execute(
            "SELECT locked_until FROM dashboard_login_lockouts WHERE ip_hash = ?",
            (ip_hash,),
        ).fetchone()
        if locked is not None:
            db.rollback()
            return "locked", None

        failure_count = _login_failure_count(db, ip_hash, now)
        admin = db.execute(
            "SELECT password_salt, password_hash FROM dashboard_admin WHERE id = 1"
        ).fetchone()
        salt = admin["password_salt"] if admin is not None else bytes(16)
        expected_hash = admin["password_hash"] if admin is not None else bytes(64)
        password_valid = _verify_admin_password(password[:1024], salt, expected_hash)
        password_valid = password_valid and len(password) <= 1024
        if admin is not None and password_valid:
            db.execute("DELETE FROM dashboard_login_attempts WHERE ip_hash = ?", (ip_hash,))
            db.execute("DELETE FROM dashboard_login_lockouts WHERE ip_hash = ?", (ip_hash,))
            db.execute("DELETE FROM dashboard_sessions WHERE expires_at <= ?", (now,))
            token = secrets.token_urlsafe(32)
            expires_at = now + SESSION_SECONDS
            db.execute(
                "INSERT INTO dashboard_sessions VALUES (?, ?, ?)",
                (_session_hash(token), now, expires_at),
            )
            db.commit()
            return "ok", token

        db.execute(
            "INSERT INTO dashboard_login_attempts (ip_hash, attempted_at) VALUES (?, ?)",
            (ip_hash, now),
        )
        failure_count += 1
        if failure_count >= LOGIN_FAILURE_LIMIT:
            db.execute(
                """INSERT INTO dashboard_login_lockouts (ip_hash, locked_until)
                VALUES (?, ?) ON CONFLICT(ip_hash)
                DO UPDATE SET locked_until = excluded.locked_until""",
                (ip_hash, now + LOGIN_WINDOW_SECONDS),
            )
            db.commit()
            return "locked", None
        db.commit()
    return "failed", None


def _delete_session(token: str) -> None:
    with _auth_connection() as db:
        db.execute(
            "DELETE FROM dashboard_sessions WHERE session_hash = ?",
            (_session_hash(token),),
        )


def _authenticated_session(request: Request) -> str | None:
    token = _session_token(request)
    if token is None:
        return None
    with _auth_connection() as db:
        row = db.execute(
            "SELECT 1 FROM dashboard_sessions WHERE session_hash = ? AND expires_at > ?",
            (_session_hash(token), time.time()),
        ).fetchone()
    return token if row is not None else None


@app.post("/login", response_class=HTMLResponse)
async def login(request: Request) -> Response:
    try:
        body = await request.body()
        if len(body) > 8192:
            return _login_page(request, "Sign-in request is invalid.", status_code=400)
        fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=10)
    except (UnicodeDecodeError, ValueError):
        return _login_page(request, "Sign-in request is invalid.", status_code=400)

    csrf_values = fields.get("csrf_token", [])
    password_values = fields.get("password", [])
    csrf_token = csrf_values[0] if len(csrf_values) == 1 else None
    password = password_values[0] if len(password_values) == 1 else ""
    if not _valid_csrf(request, csrf_token):
        return _login_page(request, "Sign-in request is invalid.", status_code=400)
    outcome, token = await asyncio.to_thread(
        _perform_login, _login_ip_hash(request), password, time.time()
    )
    if outcome == "ok" and token is not None:
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE_NAME,
            _session_cookie_value(token),
            max_age=SESSION_SECONDS,
            httponly=True,
            secure=_secure_cookie(request),
            samesite="strict",
            path="/",
        )
        return response
    if outcome == "locked":
        response = _login_page(
            request, "Too many failed attempts. Try again in 15 minutes.", status_code=429
        )
        response.headers["Retry-After"] = str(LOGIN_WINDOW_SECONDS)
        return response
    return _login_page(request, "Sign-in failed.", status_code=401)


@app.post("/logout")
async def logout(request: Request) -> Response:
    token = await asyncio.to_thread(_authenticated_session, request)
    if token is None:
        return _redirect_to_login()
    try:
        body = await request.body()
        if len(body) > 2048:
            return Response("Invalid logout request.", status_code=400)
        fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=5)
    except (UnicodeDecodeError, ValueError):
        return Response("Invalid logout request.", status_code=400)
    csrf_values = fields.get("csrf_token", [])
    csrf_token = csrf_values[0] if len(csrf_values) == 1 else ""
    expected = _logout_csrf_token(token)
    if not csrf_token or not hmac.compare_digest(csrf_token, expected):
        return Response("Invalid logout request.", status_code=400)
    await asyncio.to_thread(_delete_session, token)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(
        COOKIE_NAME,
        httponly=True,
        secure=_secure_cookie(request),
        samesite="strict",
        path="/",
    )
    return response


def _trusted_reporter_count(db: sqlite3.Connection, reported_device_ip: str, since: float) -> int:
    return int(
        db.execute(
            """SELECT COUNT(DISTINCT reporter.ip)
            FROM moderation_reports AS r
            JOIN moderation_report_identities AS reporter
              ON reporter.report_id = r.report_id
             AND reporter.role = 'reporter'
             AND reporter.identity_kind = 'device'
            JOIN moderation_report_identities AS reported
              ON reported.report_id = r.report_id
             AND reported.role = 'reported'
             AND reported.identity_kind = 'device'
            WHERE reported.ip = ? AND r.low_trust = 0 AND r.created_at > ?""",
            (reported_device_ip, since),
        ).fetchone()[0]
    )


def _device_count_for_network(db: sqlite3.Connection, network_ip: str, since: float) -> int:
    return int(
        db.execute(
            """SELECT COUNT(DISTINCT device_ip) FROM (
                SELECT device.ip AS device_ip
                FROM connection_events AS network
                JOIN connection_events AS device
                  ON device.incident_id = network.incident_id
                 AND device.identity_kind = 'device'
                WHERE network.ip = ? AND network.identity_kind = 'network'
                  AND network.incident_id IS NOT NULL AND network.occurred_at > ?
                UNION
                SELECT device.ip AS device_ip
                FROM moderation_violations AS network
                JOIN moderation_violations AS device
                  ON device.incident_id = network.incident_id
                 AND device.identity_kind = 'device'
                WHERE network.ip = ? AND network.identity_kind = 'network'
                  AND network.incident_id IS NOT NULL AND network.occurred_at > ?
                UNION
                SELECT device.ip AS device_ip
                FROM moderation_report_identities AS network
                JOIN moderation_reports AS r ON r.report_id = network.report_id
                JOIN moderation_report_identities AS device
                  ON device.report_id = network.report_id
                 AND device.role = network.role
                 AND device.identity_kind = 'device'
                WHERE network.ip = ? AND network.role IN ('reporter', 'reported')
                  AND network.identity_kind = 'network' AND r.created_at > ?
            )""",
            (network_ip, since, network_ip, since, network_ip, since),
        ).fetchone()[0]
    )


def _load_review_queue(
    now: float,
) -> tuple[list[sqlite3.Row], dict[str, int], dict[str, object] | None]:
    with _read_moderation_db() as db:
        rows = db.execute(
            """SELECT r.report_id, r.created_at, r.category, r.status, r.priority,
                      r.low_trust,
                      (SELECT ip FROM moderation_report_identities
                       WHERE report_id = r.report_id AND role = 'reported'
                         AND identity_kind = 'device') AS reported_device_ip
            FROM moderation_reports AS r
            WHERE r.status != 'dismissed'
            ORDER BY CASE r.status WHEN 'needs_review' THEN 0 ELSE 1 END,
                     CASE r.priority WHEN 'high' THEN 0 ELSE 1 END,
                     r.created_at ASC"""
        ).fetchall()
        counts = {
            row["report_id"]: _trusted_reporter_count(
                db, row["reported_device_ip"], now - 24 * 60 * 60
            )
            for row in rows
        }
        metrics = query_engagement_summary(db, now=now, days=7)
    return rows, counts, metrics


def _render_metrics_card(metrics: dict[str, object] | None) -> str:
    if metrics is None:
        return ""
    median_msgs = (
        f"{metrics['median_messages_per_chat']:.1f}"
        if metrics["median_messages_per_chat"] is not None
        else "—"
    )
    pct_10 = (
        f"{metrics['pct_chats_10_plus']:.1f}%"
        if metrics["pct_chats_10_plus"] is not None
        else "—"
    )
    wait_p50 = (
        f"{metrics['wait_p50_seconds']:.1f}s"
        if metrics["wait_p50_seconds"] is not None
        else "—"
    )
    wait_p95 = (
        f"{metrics['wait_p95_seconds']:.1f}s"
        if metrics["wait_p95_seconds"] is not None
        else "—"
    )
    report_rate = (
        f"{metrics['report_rate_per_1k']:.2f}"
        if metrics["report_rate_per_1k"] is not None
        else "—"
    )
    returning = (
        f"{metrics['returning_device_pct']:.1f}%"
        if metrics["returning_device_pct"] is not None
        else "—"
    )
    return (
        '<section class="group">'
        "<h2>Engagement &amp; Health (Last 7 Days)</h2>"
        "<ul>"
        f"<li><strong>Chats completed:</strong> {int(metrics['chats_completed'])} "
        f"(10+ msgs: {pct_10}, median msgs/chat: {median_msgs})</li>"
        f"<li><strong>Match wait time:</strong> p50 {wait_p50} · p95 {wait_p95}</li>"
        f"<li><strong>Report rate:</strong> {report_rate} / 1,000 msgs "
        f"({int(metrics['reports_recorded'])} reports / "
        f"{int(metrics['messages_delivered'])} msgs)</li>"
        f"<li><strong>Returning devices today (14d window):</strong> {returning} "
        f"({int(metrics['active_devices_today'])} active hashed devices today)</li>"
        "</ul></section>"
    )


@app.get("/", response_class=HTMLResponse)
async def review_queue(request: Request) -> Response:
    token = await asyncio.to_thread(_authenticated_session, request)
    if token is None:
        return _redirect_to_login()
    logout_csrf = _logout_csrf_token(token)
    try:
        rows, counts, metrics = await asyncio.to_thread(_load_review_queue, time.time())
    except RuntimeError:
        return _database_unavailable()

    table_rows = "".join(
        "<tr>"
        f'<td><a href="/reports/{_escape(row["report_id"])}">{_escape(row["report_id"])}</a></td>'
        f"<td>{_escape(row['category'])}</td><td>{_escape(row['status'])}</td>"
        f"<td>{_escape(row['priority'])}</td><td>{counts[row['report_id']]}</td>"
        f"<td>{_escape(_utc(row['created_at']))}</td>"
        f"<td>{'Yes' if row['low_trust'] else 'No'}</td></tr>"
        for row in rows
    )
    metrics_html = _render_metrics_card(metrics)
    content = (
        "<h1>Review queue</h1><p>Needs-review reports and high-priority items appear first.</p>"
        f"{metrics_html}"
        "<table><thead><tr><th>Report ID</th><th>Category</th><th>Status</th>"
        "<th>Priority</th><th>Trusted reporters (24h)</th><th>Received (UTC)</th>"
        f"<th>Low trust</th></tr></thead><tbody>{table_rows}</tbody></table>"
    )
    return _page("Review queue", content, logout_csrf=logout_csrf)


def _incident_sections(rows: list[sqlite3.Row], *, is_ban: bool) -> str:
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        grouped[row["incident_id"] or "Unlinked legacy/manual event"].append(row)
    sections: list[str] = []
    for incident, events in grouped.items():
        entries = []
        for event in events:
            label = str(event["identity_kind"]).upper()
            identity_hash = _short_hash(event["ip"])
            if is_ban:
                details = (
                    f"{_escape(event['reason'])} · {_escape(event['source'])} · "
                    f"started {_escape(_utc(event['starts_at']))} · "
                    f"ends {_escape(_utc(event['ends_at']))}"
                )
            else:
                details = (
                    f"{_escape(event['event_type'])} · {_escape(event['reason'])} · "
                    f"{_escape(_utc(event['occurred_at']))}"
                )
            entries.append(f"<li>{label} #{_escape(identity_hash)} — {details}</li>")
        sections.append(
            f'<section class="group"><h3>Incident {_escape(incident)}</h3>'
            f"<ul>{''.join(entries)}</ul></section>"
        )
    return "".join(sections) or "<p>None recorded.</p>"


def _load_report_detail(
    report_id: str, now: float
) -> tuple[sqlite3.Row | None, list[sqlite3.Row], int, list[sqlite3.Row], list[sqlite3.Row]]:
    with _read_moderation_db() as db:
        report = db.execute(
            """SELECT report_id, created_at, category, snapshot_json, low_trust,
                      status, priority, snapshot_deleted_at
            FROM moderation_reports WHERE report_id = ?""",
            (report_id,),
        ).fetchone()
        if report is None:
            return None, [], 0, [], []
        target_rows = db.execute(
            """SELECT identity_kind, ip FROM moderation_report_identities
            WHERE report_id = ? AND role = 'reported'""",
            (report_id,),
        ).fetchall()
        target = {row["identity_kind"]: row["ip"] for row in target_rows}
        reporter_count = _trusted_reporter_count(db, target.get("device", ""), now - 24 * 60 * 60)
        identity_hashes = tuple(target.values())
        placeholders = ",".join("?" for _ in identity_hashes)
        if identity_hashes:
            violations = db.execute(
                f"""SELECT ip, identity_kind, incident_id, event_type, reason, occurred_at
                FROM moderation_violations WHERE ip IN ({placeholders})
                ORDER BY occurred_at DESC""",
                identity_hashes,
            ).fetchall()
            bans = db.execute(
                f"""SELECT ip, identity_kind, incident_id, reason, source, starts_at,
                           ends_at, revoked_at
                FROM moderation_bans WHERE ip IN ({placeholders})
                ORDER BY starts_at DESC""",
                identity_hashes,
            ).fetchall()
        else:
            violations, bans = [], []
    return report, target_rows, reporter_count, violations, bans


@app.get("/reports/{report_id}", response_class=HTMLResponse)
async def report_detail(request: Request, report_id: str) -> Response:
    token = await asyncio.to_thread(_authenticated_session, request)
    if token is None:
        return _redirect_to_login()
    logout_csrf = _logout_csrf_token(token)
    if not REPORT_ID_RE.fullmatch(report_id):
        return _page("Report not found", "<h1>Report not found</h1>", logout_csrf=logout_csrf)
    try:
        report, target_rows, reporter_count, violations, bans = await asyncio.to_thread(
            _load_report_detail, report_id, time.time()
        )
    except RuntimeError:
        return _database_unavailable()
    if report is None:
        return _page("Report not found", "<h1>Report not found</h1>", logout_csrf=logout_csrf)

    identities = "".join(
        f"<li>{_escape(row['identity_kind'].upper())}: #{_escape(_short_hash(row['ip']))}</li>"
        for row in target_rows
    )
    snapshot = json.loads(report["snapshot_json"]) if report["snapshot_json"] else None
    if isinstance(snapshot, list):
        transcript = "".join(
            f"<p><strong>{_escape(item['sender'].title())}:</strong> {_escape(item['text'])}</p>"
            for item in snapshot
            if isinstance(item, dict)
            and item.get("sender") in {"reporter", "reported"}
            and isinstance(item.get("text"), str)
        )
        transcript = transcript or "<p>No messages in snapshot.</p>"
    else:
        transcript = "<p>Snapshot expired or unavailable.</p>"

    content = (
        f"<h1>Report {_escape(report_id)}</h1>"
        f"<p><strong>Category:</strong> {_escape(report['category'])}</p>"
        f"<p><strong>Received (UTC):</strong> {_escape(_utc(report['created_at']))}</p>"
        f"<p><strong>Status:</strong> {_escape(report['status'])} · "
        f"<strong>Priority:</strong> {_escape(report['priority'])} · "
        f"<strong>Low trust:</strong> {'Yes' if report['low_trust'] else 'No'}</p>"
        f"<p><strong>Distinct trusted reporters (24h):</strong> {reporter_count}</p>"
        f"<h2>Reported identity</h2><ul>{identities}</ul>"
        f'<h2>Conversation snapshot</h2><div class="transcript">{transcript}</div>'
        f"<h2>Violations</h2>{_incident_sections(violations, is_ban=False)}"
        f"<h2>Bans</h2>{_incident_sections(bans, is_ban=True)}"
    )
    return _page("Report detail", content, logout_csrf=logout_csrf)


def _load_bans(kind: str, now: float, cutoff: float) -> tuple[list[sqlite3.Row], dict[int, int]]:
    with _read_moderation_db() as db:
        rows = db.execute(
            """SELECT id, ip, identity_kind, starts_at, ends_at, reason, source,
                      revoked_at
            FROM moderation_bans
            WHERE (? = 'all' OR identity_kind = ?)
            ORDER BY CASE WHEN revoked_at IS NULL
                               AND (ends_at IS NULL OR ends_at > ?)
                          THEN 0 ELSE 1 END,
                     starts_at DESC""",
            (kind, kind, now),
        ).fetchall()
        device_counts = {
            row["id"]: _device_count_for_network(db, row["ip"], cutoff)
            for row in rows
            if row["identity_kind"] == "network"
        }
    return rows, device_counts


@app.get("/bans", response_class=HTMLResponse)
async def bans_page(request: Request, kind: str = "all") -> Response:
    token = await asyncio.to_thread(_authenticated_session, request)
    if token is None:
        return _redirect_to_login()
    logout_csrf = _logout_csrf_token(token)
    if kind not in {"all", "network", "device"}:
        return _page("Bans", "<h1>Invalid identity filter</h1>", logout_csrf=logout_csrf)
    now = time.time()
    cutoff = now - 30 * 24 * 60 * 60
    try:
        rows, device_counts = await asyncio.to_thread(_load_bans, kind, now, cutoff)
    except RuntimeError:
        return _database_unavailable()

    table_rows: list[str] = []
    for row in rows:
        active = row["revoked_at"] is None and (row["ends_at"] is None or row["ends_at"] > now)
        warning = ""
        if row["identity_kind"] == "network" and device_counts[row["id"]] > 3:
            count = device_counts[row["id"]]
            warning = (
                f'<p class="warning">This NETWORK ban may affect many people: '
                f"{count} distinct devices were linked to this network in the last 30 days.</p>"
            )
        table_rows.append(
            "<tr>"
            f"<td>{_escape(row['identity_kind'].upper())} #{_escape(_short_hash(row['ip']))}</td>"
            f"<td>{'Active' if active else 'Past'}</td>"
            f"<td>{_escape(row['reason'])}</td><td>{_escape(row['source'])}</td>"
            f"<td>{_escape(_utc(row['starts_at']))}</td><td>{_escape(_utc(row['ends_at']))}</td>"
            f"<td>{warning}</td></tr>"
        )
    content = (
        "<h1>Bans</h1><p>Filter: "
        f'<a href="/bans?kind=all">All</a> · '
        f'<a href="/bans?kind=network">NETWORK</a> · '
        f'<a href="/bans?kind=device">DEVICE</a></p>'
        "<table><thead><tr><th>Identity</th><th>State</th><th>Reason</th><th>Source</th>"
        f"<th>Started (UTC)</th><th>Ends (UTC)</th><th>Network impact</th></tr></thead>"
        f"<tbody>{''.join(table_rows)}</tbody></table>"
    )
    return _page("Bans", content, logout_csrf=logout_csrf)


def _load_daily_counts(since: float) -> list[sqlite3.Row]:
    with _read_moderation_db() as db:
        return db.execute(
            """SELECT 'reports' AS metric, date(created_at, 'unixepoch') AS day,
                      COUNT(*) AS count
            FROM moderation_reports WHERE created_at > ? GROUP BY day
            UNION ALL
            SELECT 'bans', date(created_at, 'unixepoch'), COUNT(*)
            FROM moderation_bans WHERE created_at > ? GROUP BY date(created_at, 'unixepoch')
            UNION ALL
            SELECT 'warnings', date(occurred_at, 'unixepoch'), COUNT(*)
            FROM moderation_audit_events
            WHERE event_type = 'warning_issued' AND occurred_at > ?
            GROUP BY date(occurred_at, 'unixepoch')
            ORDER BY day DESC""",
            (since, since, since),
        ).fetchall()


@app.get("/daily", response_class=HTMLResponse)
async def daily_counts(request: Request) -> Response:
    token = await asyncio.to_thread(_authenticated_session, request)
    if token is None:
        return _redirect_to_login()
    logout_csrf = _logout_csrf_token(token)
    since = time.time() - 90 * 24 * 60 * 60
    try:
        counts = await asyncio.to_thread(_load_daily_counts, since)
    except RuntimeError:
        return _database_unavailable()

    by_day: dict[str, dict[str, int]] = defaultdict(
        lambda: {"reports": 0, "bans": 0, "warnings": 0}
    )
    for row in counts:
        by_day[row["day"]][row["metric"]] = int(row["count"])
    table_rows = "".join(
        f"<tr><td>{_escape(day)} UTC</td><td>{values['reports']}</td>"
        f"<td>{values['bans']}</td><td>{values['warnings']}</td></tr>"
        for day, values in sorted(by_day.items(), reverse=True)
    )
    content = (
        "<h1>Daily counts</h1><p>Aggregated activity only; no message content is shown.</p>"
        "<table><thead><tr><th>UTC day</th><th>Reports</th><th>Bans</th><th>Warnings</th>"
        f"</tr></thead><tbody>{table_rows}</tbody></table>"
    )
    return _page("Daily counts", content, logout_csrf=logout_csrf)


def _load_audit_log() -> list[sqlite3.Row]:
    with _read_moderation_db() as db:
        return db.execute(
            """SELECT event_id, ip, identity_kind, event_type, reason, occurred_at,
                      duration, source, incident_id
            FROM moderation_audit_events ORDER BY occurred_at DESC LIMIT 500"""
        ).fetchall()


@app.get("/audit", response_class=HTMLResponse)
async def audit_log(request: Request) -> Response:
    token = await asyncio.to_thread(_authenticated_session, request)
    if token is None:
        return _redirect_to_login()
    logout_csrf = _logout_csrf_token(token)
    try:
        rows = await asyncio.to_thread(_load_audit_log)
    except RuntimeError:
        return _database_unavailable()
    table_rows = "".join(
        "<tr>"
        f"<td>{_escape(_utc(row['occurred_at']))}</td>"
        f"<td>{_escape(row['identity_kind'].upper())} #{_escape(_short_hash(row['ip']))}</td>"
        f"<td>{_escape(row['event_type'])}</td><td>{_escape(row['reason'])}</td>"
        f"<td>{_escape(row['source'])}</td>"
        f"<td>{_escape(row['duration']) if row['duration'] is not None else '—'}</td>"
        f"<td>{_escape(row['incident_id'] or '—')}</td></tr>"
        for row in rows
    )
    content = (
        "<h1>Audit log</h1><table><thead><tr><th>Time (UTC)</th><th>Identity</th>"
        "<th>Event</th><th>Reason</th><th>Source</th><th>Duration (seconds)</th>"
        f"<th>Incident</th></tr></thead><tbody>{table_rows}</tbody></table>"
    )
    return _page("Audit log", content, logout_csrf=logout_csrf)


if __name__ == "__main__":
    host = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
    port = int(os.environ.get("DASHBOARD_PORT", "8001"))
    uvicorn.run(app, host=host, port=port)
