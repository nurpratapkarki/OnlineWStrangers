import re
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from app.admin import create_dashboard_admin, dashboard
from app.moderation import ModerationStore
from app.moderation.ip import device_key, ip_key

ADMIN_PASSWORD = "correct horse battery staple 2031"


@pytest.fixture
def dashboard_client(monkeypatch, tmp_path):
    moderation_db = tmp_path / "moderation.sqlite3"
    auth_db = tmp_path / "dashboard-auth.sqlite3"
    monkeypatch.setenv("ONLINEWSTRANGERS_MODERATION_DB", str(moderation_db))
    monkeypatch.setenv("DASHBOARD_AUTH_DB", str(auth_db))
    monkeypatch.setenv("DASHBOARD_SECRET", "dashboard-test-secret-" * 2)
    monkeypatch.setenv("DASHBOARD_ALLOW_INSECURE_LOCALHOST", "1")
    store = ModerationStore(moderation_db)
    dashboard.create_admin_account(ADMIN_PASSWORD)
    with TestClient(dashboard.app, client=("127.0.0.1", 50001)) as client:
        yield client, store, moderation_db, auth_db


def _csrf_token(response):
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    assert match is not None
    return match.group(1)


def _login(client, password=ADMIN_PASSWORD):
    form = client.get("/login")
    return client.post(
        "/login",
        data={"csrf_token": _csrf_token(form), "password": password},
        follow_redirects=False,
    )


def test_login_csrf_security_headers_session_cookie_and_logout(dashboard_client):
    client, _, _, auth_db = dashboard_client
    anonymous = client.get("/", follow_redirects=False)
    assert anonymous.status_code == 303
    assert anonymous.headers["location"] == "/login"

    form = client.get("/login")
    _csrf_token(form)
    assert form.headers["x-content-type-options"] == "nosniff"
    assert form.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in form.headers["content-security-policy"]
    assert "<script" not in form.text.lower()
    assert "https://" not in form.text

    missing_csrf = client.post("/login", data={"password": ADMIN_PASSWORD})
    assert missing_csrf.status_code == 400
    failed = client.post(
        "/login",
        data={"csrf_token": _csrf_token(missing_csrf), "password": "wrong password"},
        follow_redirects=False,
    )
    assert failed.status_code == 401
    logged_in = client.post(
        "/login",
        data={"csrf_token": _csrf_token(failed), "password": ADMIN_PASSWORD},
        follow_redirects=False,
    )
    assert logged_in.status_code == 303
    cookie = logged_in.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "max-age=28800" in cookie
    assert "secure" not in cookie
    dashboard_home = client.get("/", follow_redirects=False)
    assert dashboard_home.status_code == 200
    assert client.get("/logout").status_code == 405
    assert client.post("/logout", data={}).status_code == 400
    assert client.post("/bans").status_code == 405

    with sqlite3.connect(auth_db) as db:
        assert db.execute("SELECT COUNT(*) FROM dashboard_sessions").fetchone()[0] == 1
        expires_at = db.execute("SELECT expires_at FROM dashboard_sessions").fetchone()[0]
    assert expires_at - time.time() <= dashboard.SESSION_SECONDS

    logged_out = client.post(
        "/logout",
        data={"csrf_token": _csrf_token(dashboard_home)},
        follow_redirects=False,
    )
    assert logged_out.status_code == 303
    assert client.get("/", follow_redirects=False).status_code == 303
    with sqlite3.connect(auth_db) as db:
        assert db.execute("SELECT COUNT(*) FROM dashboard_sessions").fetchone()[0] == 0


def test_login_lockout_after_five_failures(dashboard_client):
    client, _, _, _ = dashboard_client
    responses = [_login(client, "wrong password") for _ in range(5)]
    assert [response.status_code for response in responses] == [401, 401, 401, 401, 429]
    assert responses[-1].headers["retry-after"] == "900"
    locked_correct_password = _login(client)
    assert locked_correct_password.status_code == 429


def test_insecure_cookie_setting_only_applies_to_loopback(monkeypatch):
    monkeypatch.setenv("DASHBOARD_ALLOW_INSECURE_LOCALHOST", "1")
    local_request = dashboard.Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 1234),
            "server": ("127.0.0.1", 8001),
        }
    )
    remote_request = dashboard.Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": [],
            "client": ("192.0.2.4", 1234),
            "server": ("192.0.2.4", 8001),
        }
    )
    assert dashboard._secure_cookie(local_request) is False
    assert dashboard._secure_cookie(remote_request) is True


def test_dashboard_pages_escape_transcript_and_use_read_only_moderation_db(dashboard_client):
    client, store, moderation_db, _ = dashboard_client
    reported_device_id = "reported-device-identifier-0001"
    report_id = store.record_report(
        "dashboard-conversation",
        "spam",
        "192.0.2.10",
        "reporter-device-identifier-0001",
        "198.51.100.20",
        reported_device_id,
        [
            {"sender": "reporter", "text": "<script>alert(1)</script>"},
            {"sender": "reported", "text": "Spam message."},
        ],
    )
    store.record_violation_detail("198.51.100.20", "content_policy", device_id=reported_device_id)
    store.record_violation_detail("198.51.100.20", "content_policy", device_id=reported_device_id)
    for index in range(4):
        store.check_connection("203.0.113.8", f"observed-device-id-{index:04d}")
    store.manual_ban("203.0.113.8", "shared network review", duration=3600)
    store.manual_ban("198.51.100.20", "reported user", duration=3600)

    read_only_db = dashboard._moderation_connection()
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            read_only_db.execute("CREATE TABLE must_not_be_created (id INTEGER)")
    finally:
        read_only_db.close()

    assert _login(client).status_code == 303
    queue = client.get("/")
    assert report_id in queue.text
    assert "spam" in queue.text

    detail = client.get(f"/reports/{report_id}")
    assert "NETWORK #" in detail.text
    assert "DEVICE #" in detail.text
    assert "Distinct trusted reporters (24h):</strong> 1" in detail.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in detail.text
    assert "<script>alert(1)</script>" not in detail.text
    assert device_key(reported_device_id) not in detail.text
    assert ip_key("198.51.100.20") not in detail.text

    bans = client.get("/bans?kind=network")
    assert "shared network review" in bans.text
    assert "4 distinct devices" in bans.text
    device_bans = client.get("/bans?kind=device")
    assert "DEVICE #" in device_bans.text

    daily = client.get("/daily")
    assert "Daily counts" in daily.text
    assert "Reports" in daily.text and "Bans" in daily.text and "Warnings" in daily.text
    assert "<script>alert(1)</script>" not in daily.text

    audit = client.get("/audit")
    assert "warning_issued" in audit.text
    assert "<script>alert(1)</script>" not in audit.text

    with sqlite3.connect(moderation_db) as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE name = 'must_not_be_created'"
            ).fetchone()[0]
            == 0
        )


def test_admin_creation_script_does_not_print_password(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DASHBOARD_AUTH_DB", str(tmp_path / "created-by-cli.sqlite3"))
    monkeypatch.setenv("ONLINEWSTRANGERS_MODERATION_DB", str(tmp_path / "moderation.sqlite3"))
    answers = iter(("sensitive-dashboard-password", "sensitive-dashboard-password"))
    monkeypatch.setattr(create_dashboard_admin.getpass, "getpass", lambda _prompt: next(answers))

    assert create_dashboard_admin.main() == 0
    output = capsys.readouterr().out
    assert "created" in output.lower()
    assert "sensitive-dashboard-password" not in output
