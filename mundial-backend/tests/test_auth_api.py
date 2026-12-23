import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

# JWT_SECRET must be set BEFORE we import the app, otherwise the cookie
# helper inside the router blows up on first request
os.environ.setdefault("JWT_SECRET", "test-secret-string-at-least-32-chars-long")
os.environ.setdefault("JWT_EXPIRE_DAYS", "7")

import jwt  # noqa: E402
import pytest  # noqa: E402
from fastapi import HTTPException, Request, Response  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from datetime import datetime, timedelta, timezone  # noqa: E402

from domain.auth import create_access_token, decode_access_token  # noqa: E402
from main import app  # noqa: E402
from routers import auth as auth_module  # noqa: E402
from routers import deps as deps_module  # noqa: E402
from schemas.models import (  # noqa: E402
    ForgotPasswordRequest,
    LoginRequest,
    RegisterRequest,
    ResendVerificationRequest,
)


SECRET = os.environ["JWT_SECRET"]
client = TestClient(app)


@pytest.fixture(autouse=True)
def _clear_cookies():
    # TestClient persists cookies across calls by default — wipe them so each
    # test starts with a clean jar, otherwise tokens leak between tests
    client.cookies.clear()
    # also wipe the rate-limit stores so attempts don't leak between tests
    auth_module.reset_rate_limits()


FAKE_USER = {
    "id": 1,
    "nick": "bartek",
    "email": "b@example.com",
    "email_verified": False,
    "created_at": "2026-06-02T10:00:00+00:00",
}


# --- /auth/me — protected endpoint, exercises the cookie + JWT path ---

def test_me_without_cookie_returns_401():
    # no cookie set at all
    resp = client.get("/auth/me")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Nie jesteś zalogowany"


def test_me_with_garbage_cookie_returns_401():
    # cookie present but not a valid JWT — decode returns None
    resp = client.get("/auth/me", cookies={"access_token": "definitely-not-a-jwt"})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Token nieważny lub wygasł"


def test_me_with_valid_jwt_returns_user(monkeypatch):
    # patch the DB lookup so we don't need Postgres for this test
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: FAKE_USER)

    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7)
    resp = client.get("/auth/me", cookies={"access_token": token})

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == 1
    assert body["nick"] == "bartek"
    assert "password_hash" not in body  # UserResponse strips it


def test_me_when_user_was_deleted_returns_401(monkeypatch):
    # token still valid but the underlying user is gone
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: None)

    token = create_access_token(user_id=99, nick="ghost", secret=SECRET, expires_days=7)
    resp = client.get("/auth/me", cookies={"access_token": token})

    assert resp.status_code == 401
    assert resp.json()["detail"] == "Konto nie istnieje"


# --- /auth/refresh ---

def test_refresh_issues_new_cookie(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: FAKE_USER)

    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7)
    resp = client.post("/auth/refresh", cookies={"access_token": token})

    assert resp.status_code == 200
    # response sets a fresh Set-Cookie header
    set_cookie = resp.headers.get("set-cookie", "")
    assert "access_token=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie


# --- sliding session: day-old token gets a fresh cookie on any request ---

def test_me_with_fresh_token_does_not_touch_the_cookie(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: dict(FAKE_USER))
    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7)

    resp = client.get("/auth/me", cookies={"access_token": token})

    assert resp.status_code == 200
    assert "set-cookie" not in resp.headers


def test_me_with_day_old_token_sets_a_fresh_cookie(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: dict(FAKE_USER))
    issued = datetime.now(timezone.utc) - timedelta(hours=25)
    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7, now=issued)

    resp = client.get("/auth/me", cookies={"access_token": token})

    assert resp.status_code == 200
    set_cookie = resp.headers.get("set-cookie", "")
    assert "access_token=" in set_cookie
    new_token = set_cookie.split("access_token=")[1].split(";")[0]
    assert decode_access_token(new_token, SECRET)["iat"] > int(issued.timestamp())


def test_other_protected_routes_also_renew_a_day_old_token(monkeypatch):
    # the renewal sits in get_current_user, so any protected endpoint does it
    from fastapi import Depends, FastAPI

    mini = FastAPI()

    @mini.get("/protected")
    def protected(user: dict = Depends(deps_module.get_current_user)) -> dict:
        return {"id": user["id"]}

    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: dict(FAKE_USER))
    issued = datetime.now(timezone.utc) - timedelta(days=3)
    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7, now=issued)

    resp = TestClient(mini).get("/protected", cookies={"access_token": token})

    assert resp.status_code == 200
    assert "access_token=" in resp.headers.get("set-cookie", "")


def test_refresh_without_cookie_returns_401():
    resp = client.post("/auth/refresh")
    assert resp.status_code == 401


# --- login rate limiting (5 failed attempts / min per IP -> 15 min lockout) ---

def test_login_locks_after_five_failed_attempts(monkeypatch):
    # unknown email -> get_user_by_email returns None -> failed attempt
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)

    body = {"email": "nobody@example.com", "password": "wrong"}
    # first 5 attempts are 401 (bad credentials)
    for _ in range(5):
        resp = client.post("/auth/login", json=body)
        assert resp.status_code == 401

    # 6th attempt is blocked by the lockout, regardless of credentials
    resp = client.post("/auth/login", json=body)
    assert resp.status_code == 429
    assert "Zbyt wiele prób" in resp.json()["detail"]


# --- registration sends a verification email ---

def test_register_sends_verification_email(monkeypatch):
    new_user = {**FAKE_USER, "email": "new@example.com"}
    monkeypatch.setattr(auth_module, "create_user", lambda n, e, p: new_user)
    # capture the token stored and the email sent
    stored = {}
    monkeypatch.setattr(
        auth_module, "create_email_verification_token",
        lambda uid, th, exp: stored.update(user_id=uid, token_hash=th),
    )
    sent = {}
    monkeypatch.setattr(
        auth_module, "send_verification_email",
        lambda to, token: sent.update(to=to, token=token),
    )

    resp = client.post(
        "/auth/register",
        json={"nick": "bartek", "email": "new@example.com", "password": "hunter22"},
    )

    assert resp.status_code == 201
    assert resp.json()["email_verified"] is False
    # a token was stored and an email went out to the new address
    assert stored["user_id"] == new_user["id"]
    assert sent["to"] == "new@example.com"
    assert sent["token"]  # non-empty raw token


def test_register_succeeds_even_if_email_send_fails(monkeypatch):
    # email is best-effort — a Resend outage must not break registration
    monkeypatch.setattr(auth_module, "create_user", lambda n, e, p: FAKE_USER)
    monkeypatch.setattr(
        auth_module, "create_email_verification_token", lambda uid, th, exp: None,
    )

    def boom(to, token):
        raise RuntimeError("resend down")

    monkeypatch.setattr(auth_module, "send_verification_email", boom)

    resp = client.post(
        "/auth/register",
        json={"nick": "bartek", "email": "b@example.com", "password": "hunter22"},
    )
    assert resp.status_code == 201


# --- /auth/verify-email ---

def test_verify_email_with_valid_token(monkeypatch):
    verified = {**FAKE_USER, "email_verified": True}
    monkeypatch.setattr(auth_module, "verify_email_token", lambda th, now: verified)

    resp = client.post("/auth/verify-email", json={"token": "good-token"})
    assert resp.status_code == 200
    assert resp.json()["email_verified"] is True


def test_verify_email_with_bad_token_returns_400(monkeypatch):
    monkeypatch.setattr(auth_module, "verify_email_token", lambda th, now: None)

    resp = client.post("/auth/verify-email", json={"token": "expired-or-fake"})
    assert resp.status_code == 400
    assert "nieprawidłowy" in resp.json()["detail"]


# --- /auth/resend-verification (no enumeration) ---

def test_resend_verification_for_unverified_user_sends(monkeypatch):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: FAKE_USER)
    monkeypatch.setattr(
        auth_module, "create_email_verification_token", lambda *a: None,
    )
    sent = {}
    monkeypatch.setattr(
        auth_module, "send_verification_email",
        lambda to, token: sent.update(to=to),
    )

    resp = client.post("/auth/resend-verification", json={"email": "b@example.com"})
    assert resp.status_code == 204
    assert sent["to"] == FAKE_USER["email"]


def test_resend_verification_skips_already_verified(monkeypatch):
    verified = {**FAKE_USER, "email_verified": True}
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: verified)
    calls = []
    monkeypatch.setattr(
        auth_module, "send_verification_email", lambda *a: calls.append("sent"),
    )

    resp = client.post("/auth/resend-verification", json={"email": "b@example.com"})
    assert resp.status_code == 204
    assert calls == []


def test_resend_verification_unknown_email_still_204(monkeypatch):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    calls = []
    monkeypatch.setattr(
        auth_module, "send_verification_email", lambda *a: calls.append("sent"),
    )

    resp = client.post("/auth/resend-verification", json={"email": "x@example.com"})
    assert resp.status_code == 204
    assert calls == []


def test_resend_verification_is_limited_per_mailbox(monkeypatch):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: FAKE_USER)
    monkeypatch.setattr(auth_module, "create_email_verification_token", lambda *a: None)
    sent = []
    monkeypatch.setattr(auth_module, "send_verification_email", lambda to, token: sent.append(to))

    def resend(email, ip):
        return client.post("/auth/resend-verification", json={"email": email}, headers={"x-forwarded-for": ip})

    spellings = ("b@example.com", "B@example.com", "b@EXAMPLE.com")
    for i, email in enumerate(spellings):
        assert resend(email, f"3.3.3.{i}").status_code == 204

    assert resend("b@example.com", "4.4.4.4").status_code == 429
    assert len(sent) == len(spellings)
    # another mailbox is not affected
    assert resend("c@example.com", "4.4.4.4").status_code == 204


# --- maximum session age: sliding renewal stops this long after sign-in ---

def _token(signed_in_days_ago: float, issued_days_ago: float = 0) -> str:
    now = datetime.now(timezone.utc)
    return create_access_token(
        user_id=1, nick="bartek", secret=SECRET, expires_days=7,
        now=now - timedelta(days=issued_days_ago),
        signed_in_at=int((now - timedelta(days=signed_in_days_ago)).timestamp()),
    )


def _token_without_sign_in_time(issued_days_ago: float) -> str:
    # the shape of every cookie handed out before this limit existed
    issued = datetime.now(timezone.utc) - timedelta(days=issued_days_ago)
    payload = {
        "sub": "1", "nick": "bartek",
        "iat": int(issued.timestamp()), "exp": int((issued + timedelta(days=400)).timestamp()),
    }
    return jwt.encode(payload, SECRET, algorithm="HS256")


def _renewed_claims(resp) -> dict:
    # the last Set-Cookie wins in the browser
    cookie = resp.headers.get_list("set-cookie")[-1]
    return decode_access_token(cookie.split("access_token=")[1].split(";")[0], SECRET)


@pytest.fixture
def signed_in(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: dict(FAKE_USER))
    monkeypatch.delenv("SESSION_MAX_AGE_DAYS", raising=False)


@pytest.mark.parametrize("days, expected", [(179, 200), (181, 401)])
def test_session_lasts_180_days_from_sign_in(signed_in, days, expected):
    resp = client.get("/auth/me", cookies={"access_token": _token(signed_in_days_ago=days)})
    assert resp.status_code == expected


def test_max_session_age_can_be_changed_by_env(signed_in, monkeypatch):
    monkeypatch.setenv("SESSION_MAX_AGE_DAYS", "10")
    resp = client.get("/auth/me", cookies={"access_token": _token(signed_in_days_ago=11)})
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Sesja wygasła, zaloguj się ponownie"


@pytest.mark.parametrize("method, path, body", [
    ("get", "/auth/me", None),
    ("post", "/auth/refresh", None),
    ("patch", "/auth/profile", {"nick": "nowy"}),
])
def test_renewal_keeps_the_sign_in_time(signed_in, monkeypatch, method, path, body):
    monkeypatch.setattr(auth_module, "update_nick", lambda uid, nick: {**FAKE_USER, "nick": nick})
    token = _token(signed_in_days_ago=100, issued_days_ago=2)
    signed_in_at = decode_access_token(token, SECRET)["auth_time"]

    resp = client.request(method, path, json=body, cookies={"access_token": token})

    assert resp.status_code == 200
    for cookie in resp.headers.get_list("set-cookie"):
        renewed = cookie.split("access_token=")[1].split(";")[0]
        assert decode_access_token(renewed, SECRET)["auth_time"] == signed_in_at


@pytest.mark.parametrize("max_age_days", [None, "1"])
def test_existing_session_stays_signed_in_and_starts_counting_at_renewal(signed_in, monkeypatch, max_age_days):
    if max_age_days:
        monkeypatch.setenv("SESSION_MAX_AGE_DAYS", max_age_days)
    token = _token_without_sign_in_time(issued_days_ago=300)

    resp = client.get("/auth/me", cookies={"access_token": token})

    assert resp.status_code == 200
    assert _renewed_claims(resp)["auth_time"] == pytest.approx(datetime.now(timezone.utc).timestamp(), abs=5)


def test_signing_in_starts_a_new_session(monkeypatch):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: {**FAKE_USER, "password_hash": "h"})
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: True)

    resp = client.post("/auth/login", json={"email": "b@example.com", "password": "ok"})

    assert _renewed_claims(resp)["auth_time"] == pytest.approx(datetime.now(timezone.utc).timestamp(), abs=5)


def test_changing_the_password_counts_as_signing_in_again(signed_in, monkeypatch):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: {**FAKE_USER, "password_hash": "h"})
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: True)
    monkeypatch.setattr(auth_module, "change_password", lambda *a: None)

    resp = client.post(
        "/auth/change-password",
        json={"current_password": "old-password", "new_password": "new-password-123"},
        cookies={"access_token": _token(signed_in_days_ago=100)},
    )

    assert resp.status_code == 204
    assert _renewed_claims(resp)["auth_time"] == pytest.approx(datetime.now(timezone.utc).timestamp(), abs=5)


# --- login gate when REQUIRE_VERIFIED_EMAIL=true ---

def test_login_blocked_for_unverified_when_required(monkeypatch):
    monkeypatch.setenv("REQUIRE_VERIFIED_EMAIL", "true")
    unverified = {**FAKE_USER, "email_verified": False, "password_hash": "h"}
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: unverified)
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: True)

    resp = client.post("/auth/login", json={"email": "b@example.com", "password": "ok"})
    assert resp.status_code == 403
    assert "Potwierdź" in resp.json()["detail"]


def test_login_allowed_for_verified_when_required(monkeypatch):
    monkeypatch.setenv("REQUIRE_VERIFIED_EMAIL", "true")
    verified = {**FAKE_USER, "email_verified": True, "password_hash": "h"}
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: verified)
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: True)

    resp = client.post("/auth/login", json={"email": "b@example.com", "password": "ok"})
    assert resp.status_code == 200


def test_register_does_not_auto_login_when_verification_required(monkeypatch):
    monkeypatch.setenv("REQUIRE_VERIFIED_EMAIL", "true")
    monkeypatch.setattr(auth_module, "create_user", lambda n, e, p: FAKE_USER)
    monkeypatch.setattr(
        auth_module, "create_email_verification_token", lambda *a: None,
    )
    monkeypatch.setattr(auth_module, "send_verification_email", lambda *a: None)

    resp = client.post(
        "/auth/register",
        json={"nick": "bartek", "email": "b@example.com", "password": "hunter22"},
    )
    assert resp.status_code == 201
    # no session cookie handed out — user must verify then log in
    assert "access_token=" not in resp.headers.get("set-cookie", "")


# --- /auth/forgot-password (no user enumeration) ---

def test_forgot_password_known_email_sends_reset(monkeypatch):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: FAKE_USER)
    stored = {}
    monkeypatch.setattr(
        auth_module, "create_password_reset_token",
        lambda uid, th, exp: stored.update(user_id=uid),
    )
    sent = {}
    monkeypatch.setattr(
        auth_module, "send_password_reset_email",
        lambda to, token: sent.update(to=to, token=token),
    )

    resp = client.post("/auth/forgot-password", json={"email": "b@example.com"})
    assert resp.status_code == 204
    assert stored["user_id"] == FAKE_USER["id"]
    assert sent["to"] == FAKE_USER["email"]
    assert sent["token"]


def test_forgot_password_unknown_email_still_204(monkeypatch):
    # unknown email must look identical to a known one — no token, no email
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    calls = []
    monkeypatch.setattr(
        auth_module, "create_password_reset_token",
        lambda *a: calls.append("token"),
    )
    monkeypatch.setattr(
        auth_module, "send_password_reset_email",
        lambda *a: calls.append("email"),
    )

    resp = client.post("/auth/forgot-password", json={"email": "nobody@example.com"})
    assert resp.status_code == 204
    assert calls == []


# --- /auth/reset-password ---

def test_reset_password_with_valid_token(monkeypatch):
    monkeypatch.setattr(
        auth_module, "reset_password_with_token", lambda th, ph, now: FAKE_USER,
    )

    resp = client.post(
        "/auth/reset-password",
        json={"token": "good-token", "password": "newpass12"},
    )
    assert resp.status_code == 204


def test_reset_password_with_bad_token_returns_400(monkeypatch):
    monkeypatch.setattr(
        auth_module, "reset_password_with_token", lambda th, ph, now: None,
    )

    resp = client.post(
        "/auth/reset-password",
        json={"token": "expired", "password": "newpass12"},
    )
    assert resp.status_code == 400
    assert "nieprawidłowy" in resp.json()["detail"]


def test_reset_password_rejects_short_password():
    # pydantic validation — below 8 chars never reaches the handler
    resp = client.post(
        "/auth/reset-password",
        json={"token": "whatever", "password": "short"},
    )
    assert resp.status_code == 422


def test_successful_login_resets_attempt_counter(monkeypatch):
    # verified user so the login succeeds regardless of REQUIRE_VERIFIED_EMAIL
    real_user = {**FAKE_USER, "email_verified": True, "password_hash": "argon2-hash-placeholder"}

    # 4 failed attempts (one below the threshold)
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    for _ in range(4):
        assert client.post(
            "/auth/login", json={"email": "x@example.com", "password": "no"},
        ).status_code == 401

    # now a successful login (valid user + password verifies)
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: real_user)
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: True)
    assert client.post(
        "/auth/login", json={"email": "b@example.com", "password": "ok"},
    ).status_code == 200

    # counter was reset — 4 more failures should NOT lock (would need 5 fresh)
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    for _ in range(4):
        assert client.post(
            "/auth/login", json={"email": "x@example.com", "password": "no"},
        ).status_code == 401


# --- password change / reset kills older tokens ---

def test_token_signed_before_password_change_returns_401(monkeypatch):
    changed = datetime.now(timezone.utc) - timedelta(minutes=5)
    monkeypatch.setattr(
        deps_module, "get_user_by_id", lambda uid: {**FAKE_USER, "password_changed_at": changed},
    )
    issued = changed - timedelta(hours=1)
    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7, now=issued)

    resp = client.get("/auth/me", cookies={"access_token": token})

    assert resp.status_code == 401
    assert resp.json()["detail"] == "Sesja wygasła, zaloguj się ponownie"


def test_token_signed_after_password_change_still_works(monkeypatch):
    changed = datetime.now(timezone.utc) - timedelta(minutes=5)
    monkeypatch.setattr(
        deps_module, "get_user_by_id", lambda uid: {**FAKE_USER, "password_changed_at": changed},
    )
    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7)

    resp = client.get("/auth/me", cookies={"access_token": token})

    assert resp.status_code == 200
    assert "password_changed_at" not in resp.json()


def test_change_password_stamps_the_time_and_hands_out_a_fresh_cookie(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: dict(FAKE_USER))
    monkeypatch.setattr(
        auth_module, "get_user_by_email", lambda email: {**FAKE_USER, "password_hash": "h"},
    )
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: True)
    calls = []
    monkeypatch.setattr(
        auth_module, "change_password", lambda uid, new_hash, at: calls.append((uid, at)),
    )
    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7)

    resp = client.post(
        "/auth/change-password",
        json={"current_password": "old-password", "new_password": "new-password-123"},
        cookies={"access_token": token},
    )

    assert resp.status_code == 204
    assert calls and calls[0][0] == 1
    changed_at = calls[0][1]
    # the cookie we got back survives the revocation check
    new_token = resp.headers["set-cookie"].split("access_token=")[1].split(";")[0]
    monkeypatch.setattr(
        deps_module, "get_user_by_id", lambda uid: {**FAKE_USER, "password_changed_at": changed_at},
    )
    client.cookies.clear()
    assert client.get("/auth/me", cookies={"access_token": new_token}).status_code == 200


def test_cookie_is_samesite_lax_even_when_secure(monkeypatch):
    # prod sets COOKIE_SECURE=true, the cookie must stay lax (same-origin front)
    from routers import auth_cookie

    monkeypatch.setattr(auth_cookie, "COOKIE_SECURE", True)
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: dict(FAKE_USER))
    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7)

    set_cookie = client.post("/auth/refresh", cookies={"access_token": token}).headers["set-cookie"]

    assert "SameSite=lax" in set_cookie
    assert "Secure" in set_cookie


# --- rate limiting: real client ip, per email, register, pruning ---

def _fail_login(email="x@example.com", xff=None):
    headers = {"x-forwarded-for": xff} if xff else {}
    return client.post("/auth/login", json={"email": email, "password": "no"}, headers=headers)


def test_spoofed_left_xff_entries_do_not_dodge_the_ip_limit(monkeypatch):
    # attacker rotates the left part, the proxy-added right entry stays the same
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    for i in range(5):
        assert _fail_login(email=f"u{i}@example.com", xff=f"9.9.9.{i}, 1.2.3.4").status_code == 401
    assert _fail_login(email="new@example.com", xff="8.8.8.8, 1.2.3.4").status_code == 429


def test_trusted_proxy_hops_picks_the_entry_before_our_proxy(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    # same client (1.2.3.4) seen through different last proxies
    for i in range(5):
        assert _fail_login(email=f"u{i}@example.com", xff=f"1.2.3.4, 10.0.0.{i}").status_code == 401
    assert _fail_login(email="new@example.com", xff="1.2.3.4, 10.0.0.99").status_code == 429


def test_failed_logins_for_one_email_from_many_ips_lock_that_email(monkeypatch):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    for i in range(10):
        assert _fail_login(email="Victim@example.com", xff=f"1.1.1.{i}").status_code == 401
    # a fresh IP is still refused for that email (case does not matter)...
    assert _fail_login(email="victim@example.com", xff="2.2.2.2").status_code == 429
    # ...but another email from that IP is fine
    assert _fail_login(email="other@example.com", xff="2.2.2.2").status_code == 401


def test_register_is_limited_per_ip(monkeypatch):
    monkeypatch.setattr(auth_module, "create_user", lambda n, e, p: dict(FAKE_USER))
    monkeypatch.setattr(auth_module, "create_email_verification_token", lambda *a: None)
    monkeypatch.setattr(auth_module, "send_verification_email", lambda *a: None)
    monkeypatch.setattr(auth_module, "hash_password", lambda p: "hash")
    body = {"nick": "bartek", "email": "b@example.com", "password": "password-123"}
    for _ in range(10):
        assert client.post("/auth/register", json=body).status_code == 201
    assert client.post("/auth/register", json=body).status_code == 429


def test_forgot_password_is_limited_per_email_across_ips(monkeypatch):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    for i in range(3):
        resp = client.post(
            "/auth/forgot-password", json={"email": "b@example.com"}, headers={"x-forwarded-for": f"3.3.3.{i}"},
        )
        assert resp.status_code == 204
    resp = client.post(
        "/auth/forgot-password", json={"email": "b@example.com"}, headers={"x-forwarded-for": "4.4.4.4"},
    )
    assert resp.status_code == 429


def test_old_rate_limit_keys_are_pruned(monkeypatch):
    from domain.rate_limit import RateLimitState

    old = datetime.now(timezone.utc) - timedelta(hours=2)
    auth_module._LOGIN_RATE_LIMIT["5.5.5.5"] = RateLimitState(attempts=[old])
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)

    _fail_login(xff="6.6.6.6")

    assert "5.5.5.5" not in auth_module._LOGIN_RATE_LIMIT
    assert "6.6.6.6" in auth_module._LOGIN_RATE_LIMIT


# --- login timing: unknown email still pays for one argon2 verify ---

def test_login_with_unknown_email_still_runs_a_password_verify(monkeypatch):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    hashes = []
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: hashes.append(h) or False)

    resp = _fail_login(email="nobody@example.com")

    assert resp.status_code == 401
    assert len(hashes) == 1
    assert hashes[0].startswith("$argon2id$")


# --- limits: attempts are counted as they start ---

@pytest.fixture
def slow_lock_check(monkeypatch):
    # a short pause right after the lock is looked up, so that requests overlap
    from routers import limits

    real = limits.locked_until

    def locked_until(*args):
        result = real(*args)
        time.sleep(0.01)
        return result

    monkeypatch.setattr(limits, "locked_until", locked_until)


def _request(ip: str) -> Request:
    return Request({"type": "http", "headers": [], "client": (ip, 1)})


def _status(call) -> int:
    try:
        call()
    except HTTPException as exc:
        return exc.status_code
    return 200


def _together(calls: list) -> Counter:
    with ThreadPoolExecutor(len(calls)) as pool:
        return Counter(pool.map(_status, calls))


def _login(email: str, password: str, ip: str):
    body = LoginRequest(email=email, password=password)
    return lambda: auth_module.login(body, _request(ip), Response())


@pytest.fixture
def passwords(monkeypatch):
    # "right-password" is the good one. returns the passwords that were checked
    checked = []

    def verify(password, _hash):
        checked.append(password)
        time.sleep(0.05)
        return password == "right-password"

    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: dict(FAKE_USER, password_hash="hash"))
    monkeypatch.setattr(auth_module, "verify_password", verify)
    return checked


def test_email_login_limit_counts_attempts_from_every_address(passwords, slow_lock_check):
    statuses = _together([_login("b@example.com", "wrong", f"2.2.2.{i}") for i in range(30)])

    assert statuses == {401: 10, 429: 20}
    assert len(passwords) == 10


@pytest.mark.parametrize("password, answer, afterwards", [("right-password", 200, 200), ("wrong", 401, 429)])
@pytest.mark.parametrize("wrong_before", [0, 4])
def test_logins_beyond_the_free_room_are_refused_at_once(
    monkeypatch, passwords, slow_lock_check, wrong_before, password, answer, afterwards,
):
    # one address: failures and attempts in progress fill up to 20 together
    for i in range(wrong_before):
        assert _status(_login(f"w{i}@example.com", "wrong", "3.3.3.3")) == 401
    room = 20 - wrong_before
    others_answered = threading.Event()
    monkeypatch.setattr(
        auth_module, "verify_password", lambda p, h: others_answered.wait(5) and p == "right-password",
    )

    with ThreadPoolExecutor(60) as pool:
        futures = [pool.submit(_status, _login(f"u{i}@example.com", password, "3.3.3.3")) for i in range(60)]
        done = as_completed(futures, timeout=4)
        first = [next(done).result() for _ in range(60 - room)]
        others_answered.set()

    assert first == [429] * (60 - room)
    assert Counter(f.result() for f in futures) == {answer: room, 429: 60 - room}
    assert _status(_login("b@example.com", "right-password", "3.3.3.3")) == afterwards
    assert auth_module._LOGIN_IN_PROGRESS == {}


@pytest.mark.parametrize("friends", [6, 20])
def test_friends_on_one_address_can_sign_in_at_the_same_moment(monkeypatch, passwords, friends):
    all_in = threading.Barrier(friends)
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: all_in.wait(5) >= 0)

    statuses = _together([_login(f"u{i}@example.com", "right-password", "7.7.7.7") for i in range(friends)])

    assert statuses == {200: friends}


@pytest.mark.parametrize("broken", ["get_user_by_email", "verify_password"])
def test_login_that_breaks_on_our_side_holds_nothing_back(monkeypatch, passwords, broken):
    def fail(*args):
        raise RuntimeError("database is away")

    monkeypatch.setattr(auth_module, broken, fail)

    # more times than any limit allows
    for _ in range(25):
        with pytest.raises(RuntimeError):
            _login("b@example.com", "wrong", "4.4.4.4")()
    assert auth_module._LOGIN_IN_PROGRESS == {}


def test_failure_stays_counted_when_a_success_finishes_first(monkeypatch, passwords):
    def verify(password, _hash):
        if password == "wrong":
            # the right password comes in while this one is still being checked
            assert _status(_login("b@example.com", "right-password", "6.6.6.6")) == 200
        return password == "right-password"

    monkeypatch.setattr(auth_module, "verify_password", verify)

    assert _status(_login("b@example.com", "wrong", "6.6.6.6")) == 401

    assert len(auth_module._LOGIN_RATE_LIMIT["6.6.6.6"].attempts) == 1
    assert len(auth_module._LOGIN_EMAIL_RATE_LIMIT["b@example.com"].attempts) == 1


@pytest.mark.parametrize("route, body_model, body, allowed", [
    ("forgot_password", ForgotPasswordRequest, {"email": "b@example.com"}, 3),
    ("resend_verification", ResendVerificationRequest, {"email": "b@example.com"}, 3),
    ("register", RegisterRequest, {"nick": "bartek", "email": "b@example.com", "password": "password-123"}, 10),
])
def test_mail_and_sign_up_limits_count_requests_as_they_start(
    monkeypatch, slow_lock_check, route, body_model, body, allowed,
):
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)
    monkeypatch.setattr(auth_module, "create_user", lambda n, e, p: dict(FAKE_USER))
    monkeypatch.setattr(auth_module, "hash_password", lambda p: "hash")
    monkeypatch.setattr(auth_module, "_issue_verification", lambda user: None)
    endpoint = getattr(auth_module, route)
    extra = (Response(),) if route == "register" else ()

    statuses = _together([
        lambda: endpoint(body_model(**body), _request("5.5.5.5"), *extra) for _ in range(30)
    ])

    assert statuses == {200: allowed, 429: 30 - allowed}


def test_register_nick_with_a_nul_character_returns_422(monkeypatch):
    seen = []
    monkeypatch.setattr(auth_module, "create_user", lambda *a: seen.append(a))
    resp = client.post(
        "/auth/register", json={"nick": "bar\x00tek", "email": "b@example.com", "password": "password-123"},
    )
    assert resp.status_code == 422
    assert seen == []


def test_profile_nick_with_a_nul_character_returns_422(monkeypatch):
    seen = []
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: dict(FAKE_USER))
    monkeypatch.setattr(auth_module, "update_nick", lambda *a: seen.append(a))
    token = create_access_token(user_id=1, nick="bartek", secret=SECRET, expires_days=7)
    resp = client.patch("/auth/profile", json={"nick": "bar\x00tek"}, cookies={"access_token": token})
    assert resp.status_code == 422
    assert seen == []


def test_failures_older_than_the_window_do_not_fill_the_ip_ceiling(monkeypatch):
    from domain.rate_limit import LOGIN_IP_CEILING, RateLimitState

    # 20 failures from one address, each more than a minute old and alone in its
    # window. only failures from the last 60 seconds fill the ceiling, so the next
    # login gets its normal answer (401), not a 429
    now = datetime.now(timezone.utc)
    old = [now - timedelta(seconds=70 * (i + 1)) for i in range(LOGIN_IP_CEILING)]
    auth_module._LOGIN_RATE_LIMIT["8.8.8.8"] = RateLimitState(attempts=old)
    monkeypatch.setattr(auth_module, "get_user_by_email", lambda email: None)

    assert _fail_login(email="new@example.com", xff="8.8.8.8").status_code == 401
