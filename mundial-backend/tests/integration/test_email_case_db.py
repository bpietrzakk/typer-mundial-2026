# emails are matched ignoring letter case, checked on a real Postgres: sign-up,
# sign-in, password reset, resend-verification, the admin flag and account deletion

import os
import threading
import time

os.environ.setdefault("JWT_SECRET", "test-secret-string-at-least-32-characters-long")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from psycopg2 import pool  # noqa: E402

from domain.auth import hash_password  # noqa: E402
from main import app  # noqa: E402
from routers import auth as auth_module  # noqa: E402
from tests.integration.sync_fakes import execute, rows, scalar  # noqa: E402
from tests.integration.wc_dataset import migrate_to  # noqa: E402


PASSWORD = "password-123"
EMAIL_TAKEN = "Użytkownik z tym adresem email już istnieje"
ADMIN_KEPT = "Nie można usunąć konta admina, dopóki inne konto ma ten sam adres email"


@pytest.fixture
def db(conn, app_pool):
    migrate_to(conn)
    return conn


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(auth_module, "send_password_reset_email", lambda to, token: sent.append(("reset", to)))
    monkeypatch.setattr(auth_module, "send_verification_email", lambda to, token: sent.append(("verify", to)))
    return sent


def _account(conn, nick: str, email: str, password: str = PASSWORD) -> int:
    # written directly, for rows that the sign-up endpoint does not produce
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (nick, email, password_hash) VALUES (%s, %s, %s) RETURNING id",
                (nick, email, hash_password(password)),
            )
            return cur.fetchone()[0]


def _register(nick: str, email: str):
    return TestClient(app).post("/auth/register", json={"nick": nick, "email": email, "password": PASSWORD})


def _login(email: str, password: str = PASSWORD):
    # a fresh client per sign-in, so every call has its own cookie jar
    auth_module.reset_rate_limits()
    client = TestClient(app)
    return client, client.post("/auth/login", json={"email": email, "password": password})


def _delete_own(client, password: str = PASSWORD):
    return client.request("DELETE", "/auth/account", json={"password": password})


def _user_ids(conn) -> list[int]:
    return [r[0] for r in rows(conn, "SELECT id FROM users ORDER BY id")]


def _ask(path: str, email: str) -> None:
    auth_module.reset_rate_limits()
    assert TestClient(app).post(path, json={"email": email}).status_code == 204


# --- sign-up ---

@pytest.mark.parametrize("again", ["jan.kowalski@example.com", "JAN.KOWALSKI@EXAMPLE.COM", "Jan.Kowalski@example.com"])
def test_sign_up_treats_any_letter_case_as_the_same_address(db, again):
    assert _register("jan", "Jan.Kowalski@example.com").status_code == 201

    resp = _register("drugi", again)

    assert resp.status_code == 409
    assert resp.json()["detail"] == EMAIL_TAKEN
    assert "set-cookie" not in resp.headers
    assert scalar(db, "SELECT COUNT(*) FROM users") == 1


def test_taken_nick_is_still_reported_as_taken_nick(db):
    assert _register("jan", "jan@example.com").status_code == 201

    resp = _register("jan", "inny@example.com")

    assert resp.status_code == 409
    assert resp.json()["detail"] == "Użytkownik z takim nickiem już istnieje"


def test_simultaneous_sign_ups_for_one_address_create_one_account(db, db_params, server_conn, monkeypatch):
    from db import connection as db_connection

    # the two requests run in threads, they need a thread safe pool
    threaded = pool.ThreadedConnectionPool(minconn=1, maxconn=3, **db_params)
    monkeypatch.setattr(db_connection, "_pool", threaded)
    statuses = []
    threads = [
        threading.Thread(target=lambda n=n, e=e: statuses.append(_register(n, e).status_code))
        for n, e in (("pierwszy", "Ola@example.com"), ("drugi", "ola@example.com"))
    ]

    # hold back every insert until both requests are waiting on the database,
    # so neither has finished when the other one looks for the address
    with db.cursor() as cur:
        cur.execute("LOCK TABLE users IN EXCLUSIVE MODE")
    try:
        for t in threads:
            t.start()
        deadline = time.monotonic() + 10
        waiting = 0
        while waiting < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
            with server_conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'",
                    (db_params["dbname"],),
                )
                waiting = cur.fetchone()[0]
    finally:
        db.rollback()
        for t in threads:
            t.join(timeout=20)
        threaded.closeall()

    assert waiting == 2
    assert sorted(statuses) == [201, 409]
    assert scalar(db, "SELECT COUNT(*) FROM users") == 1


# --- sign-in ---

@pytest.mark.parametrize("typed", ["Jan.Kowalski@example.com", "jan.kowalski@example.com", "JAN.KOWALSKI@EXAMPLE.COM"])
def test_sign_in_works_with_any_letter_case(db, typed):
    user_id = _account(db, "jan", "Jan.Kowalski@example.com")

    _, resp = _login(typed)

    assert resp.status_code == 200
    assert resp.json()["id"] == user_id


def test_exact_spelling_picks_its_own_account(db):
    first = _account(db, "pierwszy", "Ala@example.com", "first-password")
    second = _account(db, "drugi", "ala@example.com", "second-password")

    assert _login("Ala@example.com", "first-password")[1].json()["id"] == first
    assert _login("ala@example.com", "second-password")[1].json()["id"] == second


@pytest.mark.parametrize("password", ["first-password", "second-password"])
def test_shared_address_needs_the_exact_spelling(db, password):
    _account(db, "pierwszy", "Ala@example.com", "first-password")
    _account(db, "drugi", "ala@example.com", "second-password")

    _, resp = _login("ALA@example.com", password)

    assert resp.status_code == 401
    assert resp.json()["detail"] == "Niepoprawny email lub hasło"


def test_non_ascii_letters_are_matched_ignoring_case_too(db):
    user_id = _account(db, "zaneta", "Żaneta@example.com")

    assert _login("żaneta@example.com")[1].json()["id"] == user_id


def test_only_letter_case_is_ignored(db):
    # the app's lower() decides, not the database's: the per email rate limit uses it too
    _account(db, "ivan", "ivan@example.com")

    assert _login("İvan@example.com")[1].status_code == 401
    assert _register("ivan2", "İvan@example.com").status_code == 201


def test_account_settings_apply_to_the_signed_in_account_only(db):
    first = _account(db, "pierwszy", "Ala@example.com", "first-password")
    second = _account(db, "drugi", "ala@example.com", "second-password")
    client, resp = _login("ala@example.com", "second-password")
    assert resp.status_code == 200

    changed = client.post(
        "/auth/change-password",
        json={"current_password": "second-password", "new_password": "newer-password"},
    )
    deleted = client.request("DELETE", "/auth/account", json={"password": "newer-password"})

    assert changed.status_code == 204
    assert deleted.status_code == 204
    assert [r[0] for r in rows(db, "SELECT id FROM users")] == [first]
    assert second != first
    assert _login("Ala@example.com", "first-password")[1].status_code == 200


# --- password reset and resend verification ---

@pytest.mark.parametrize("path, kind, table", [
    ("/auth/forgot-password", "reset", "password_reset_tokens"),
    ("/auth/resend-verification", "verify", "email_verification_tokens"),
])
def test_email_links_find_the_account_in_any_letter_case(db, outbox, path, kind, table):
    user_id = _account(db, "jan", "Jan.Kowalski@example.com")

    _ask(path, "jan.KOWALSKI@example.com")

    # sent to the address as it was registered
    assert outbox == [(kind, "Jan.Kowalski@example.com")]
    assert [r[0] for r in rows(db, f"SELECT user_id FROM {table}")] == [user_id]


@pytest.mark.parametrize("path, kind, table", [
    ("/auth/forgot-password", "reset", "password_reset_tokens"),
    ("/auth/resend-verification", "verify", "email_verification_tokens"),
])
def test_email_links_for_a_shared_address_need_the_exact_spelling(db, outbox, path, kind, table):
    _account(db, "pierwszy", "Ala@example.com")
    second = _account(db, "drugi", "ala@example.com")

    _ask(path, "ALA@example.com")
    assert outbox == []
    assert rows(db, f"SELECT user_id FROM {table}") == []

    _ask(path, "ala@example.com")
    assert outbox == [(kind, "ala@example.com")]
    assert [r[0] for r in rows(db, f"SELECT user_id FROM {table}")] == [second]


# --- admin flag (ADMIN_EMAILS) ---

@pytest.mark.parametrize("listed", ["admin@example.com", "Admin@Example.com", "ADMIN@EXAMPLE.COM"])
def test_admin_access_does_not_depend_on_letter_case(db, monkeypatch, listed):
    monkeypatch.setenv("ADMIN_EMAILS", listed)
    assert _register("szef", "AdMin@example.com").json()["is_admin"] is True

    client, resp = _login("admin@example.com")

    assert resp.json()["is_admin"] is True
    assert resp.json()["email_verified"] is False
    assert client.get("/auth/me").json()["is_admin"] is True
    assert client.get("/admin/stats").status_code == 200


def test_listed_address_maps_to_one_account(db, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    first = _account(db, "pierwszy", "Admin@example.com")
    second = _account(db, "drugi", "admin@example.com")
    execute(db, "UPDATE users SET email_verified = TRUE WHERE id = %s", (second,))
    # rewrite the first row so it now sits after the second one in the table:
    # "oldest" has to come from the id, not from the order rows happen to be read in
    execute(db, "UPDATE users SET nick = nick WHERE id = %s", (first,))
    assert [r[0] for r in rows(db, "SELECT id FROM users")] == [second, first]

    owner, owner_login = _login("Admin@example.com")
    other, other_login = _login("admin@example.com")

    assert owner_login.json()["is_admin"] is True
    assert owner.get("/admin/stats").status_code == 200
    assert {u["id"]: u["is_admin"] for u in owner.get("/admin/users").json()} == {first: True, second: False}

    assert other_login.json()["is_admin"] is False
    assert other.get("/auth/me").json()["is_admin"] is False
    assert other.patch("/auth/profile", json={"nick": "nowy"}).json()["is_admin"] is False
    assert other.get("/admin/stats").status_code == 403


# --- deleting accounts ---

@pytest.mark.parametrize("listed", ["admin@example.com", "ADMIN@Example.com"])
def test_admin_account_stays_while_its_address_is_shared(db, monkeypatch, listed):
    monkeypatch.setenv("ADMIN_EMAILS", listed)
    first = _account(db, "pierwszy", "Admin@example.com")
    second = _account(db, "drugi", "admin@example.com")
    owner, _ = _login("Admin@example.com")
    other, _ = _login("admin@example.com")

    resp = _delete_own(owner)

    assert resp.status_code == 409
    assert resp.json()["detail"] == ADMIN_KEPT
    assert "set-cookie" not in resp.headers
    assert _user_ids(db) == [first, second]
    assert owner.get("/admin/stats").status_code == 200
    assert other.get("/auth/me").json()["is_admin"] is False
    # a wrong password is still reported as a wrong password
    assert _delete_own(owner, "wrong-password").status_code == 400

    # the other account deletes as usual, after that the admin account does too
    assert _delete_own(other).status_code == 204
    assert _delete_own(owner).status_code == 204
    assert _user_ids(db) == []


def test_admin_panel_keeps_an_admin_account_while_its_address_is_shared(db, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "boss@example.com,admin@example.com")
    boss = _account(db, "szef", "boss@example.com")
    first = _account(db, "pierwszy", "Admin@example.com")
    second = _account(db, "drugi", "admin@example.com")
    client, _ = _login("boss@example.com")

    resp = client.delete(f"/admin/users/{first}")

    assert resp.status_code == 409
    assert resp.json()["detail"] == ADMIN_KEPT
    assert _user_ids(db) == [boss, first, second]

    assert client.delete(f"/admin/users/{second}").status_code == 204
    assert client.delete(f"/admin/users/{first}").status_code == 204
    # an id with no account is answered as before
    assert client.delete(f"/admin/users/{first}").status_code == 204
    assert _user_ids(db) == [boss]
