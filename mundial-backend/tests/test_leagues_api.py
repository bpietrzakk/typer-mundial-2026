import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("JWT_SECRET", "test-secret-string-at-least-32-chars-long")
os.environ.setdefault("JWT_EXPIRE_DAYS", "7")

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from domain.auth import create_access_token  # noqa: E402
from main import app  # noqa: E402
from routers import deps as deps_module  # noqa: E402
from routers import leagues as leagues_module  # noqa: E402
from schemas.models import JoinLeagueRequest  # noqa: E402


SECRET = os.environ["JWT_SECRET"]
client = TestClient(app)


USER = {
    "id": 1, "nick": "bartek", "email": "b@example.com",
    "email_verified": True, "created_at": "2026-06-02T08:00:00+00:00",
}
OTHER = {
    "id": 2, "nick": "daniel", "email": "d@example.com",
    "email_verified": True, "created_at": "2026-06-02T08:00:00+00:00",
}


def _cookie_for(user: dict) -> dict[str, str]:
    token = create_access_token(
        user_id=user["id"], nick=user["nick"], secret=SECRET, expires_days=7,
    )
    return {"access_token": token}


@pytest.fixture(autouse=True)
def _clear_cookies():
    client.cookies.clear()


# stub league row that the queries layer would normally return
def _fake_league(id_: int = 10, name: str = "Mundial znajomi") -> dict:
    return {
        "id": id_, "name": name,
        "owner_user_id": USER["id"],
        "owner_nick": USER["nick"],
        "join_code": "ABCD2345",
        "created_at": "2026-06-02T08:00:00+00:00",
    }


def _fake_members(extra: list[dict] | None = None) -> list[dict]:
    base = [{
        "user_id": USER["id"], "nick": USER["nick"],
        "is_admin": True, "joined_at": "2026-06-02T08:00:00+00:00",
    }]
    return base + (extra or [])


# --- GET /leagues ---

def test_list_my_leagues_returns_summaries(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    monkeypatch.setattr(
        leagues_module, "list_user_leagues",
        lambda uid: [{"id": 10, "name": "Mundial znajomi", "member_count": 3}],
    )

    resp = client.get("/leagues", cookies=_cookie_for(USER))
    assert resp.status_code == 200
    body = resp.json()
    assert body == [{"id": 10, "name": "Mundial znajomi", "member_count": 3}]


def test_list_my_leagues_empty(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    monkeypatch.setattr(leagues_module, "list_user_leagues", lambda uid: [])

    resp = client.get("/leagues", cookies=_cookie_for(USER))
    assert resp.status_code == 200
    assert resp.json() == []


def test_list_my_leagues_requires_auth():
    resp = client.get("/leagues")
    assert resp.status_code == 401


# --- POST /leagues ---

def test_create_league_returns_201_with_owner_as_first_member(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    monkeypatch.setattr(
        leagues_module, "create_league",
        lambda name, owner_id: _fake_league(name=name),
    )
    monkeypatch.setattr(
        leagues_module, "get_league_with_owner", lambda lid: _fake_league(),
    )
    monkeypatch.setattr(
        leagues_module, "list_league_members", lambda lid: _fake_members(),
    )
    monkeypatch.setattr(leagues_module, "update_league_coupon_settings", lambda *args: None)

    resp = client.post(
        "/leagues", json={"name": "Mundial znajomi"}, cookies=_cookie_for(USER),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "Mundial znajomi"
    assert body["owner_user_id"] == USER["id"]
    assert body["owner_nick"] == "bartek"
    assert len(body["join_code"]) == 8
    assert len(body["members"]) == 1
    assert body["members"][0]["is_admin"] is True


def test_create_league_is_always_coupon_mode(monkeypatch):
    # docs/decisions.md #014: an old client may still send 'scope', it is ignored
    # and the router writes domain.leagues.LEAGUE_RANKING_MODE itself
    calls = []
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    monkeypatch.setattr(leagues_module, "create_league", lambda name, owner_id: _fake_league(name=name))
    monkeypatch.setattr(
        leagues_module, "update_league_coupon_settings",
        lambda lid, mode, size, auto: calls.append((lid, mode, size, auto)),
    )
    monkeypatch.setattr(
        leagues_module, "get_league_with_owner", lambda lid: {**_fake_league(), "ranking_mode": "coupon"},
    )
    monkeypatch.setattr(leagues_module, "list_league_members", lambda lid: _fake_members())

    for body, expected_calls in [
        ({"name": "Biuro", "ranking_mode": "scope", "coupon_size": 8}, [(10, "coupon", 8, None)]),
        ({"name": "Biuro", "ranking_mode": "scope"}, [(10, "coupon", None, None)]),
        ({"name": "Biuro"}, [(10, "coupon", None, None)]),
    ]:
        calls.clear()
        resp = client.post("/leagues", json=body, cookies=_cookie_for(USER))
        assert resp.status_code == 201, body
        assert resp.json()["ranking_mode"] == "coupon"
        assert calls == expected_calls, body


def test_league_response_defaults_to_coupon_mode(monkeypatch):
    # an older row shape without the column still says coupon
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    monkeypatch.setattr(leagues_module, "get_league_with_owner", lambda lid: _fake_league())
    monkeypatch.setattr(leagues_module, "is_league_member", lambda lid, uid: True)
    monkeypatch.setattr(leagues_module, "list_league_members", lambda lid: _fake_members())
    assert client.get("/leagues/10", cookies=_cookie_for(USER)).json()["ranking_mode"] == "coupon"


def test_create_league_without_auth_returns_401():
    resp = client.post("/leagues", json={"name": "Mundial znajomi"})
    assert resp.status_code == 401


def test_create_league_too_short_returns_422(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    resp = client.post("/leagues", json={"name": "x"}, cookies=_cookie_for(USER))
    assert resp.status_code == 422


def test_create_league_name_with_a_nul_character_returns_422(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    seen = []
    monkeypatch.setattr(leagues_module, "create_league", lambda name, owner_id: seen.append(name))
    resp = client.post("/leagues", json={"name": "Biu\x00ro"}, cookies=_cookie_for(USER))
    assert resp.status_code == 422
    assert seen == []


# --- POST /leagues/join ---

def test_join_league_returns_200_with_full_member_list(monkeypatch):
    from db.queries import AlreadyMember, LeagueNotFound  # noqa: F401
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: OTHER)
    monkeypatch.setattr(
        leagues_module, "join_league", lambda code, uid: _fake_league(),
    )
    monkeypatch.setattr(
        leagues_module, "get_league_with_owner", lambda lid: _fake_league(),
    )
    monkeypatch.setattr(
        leagues_module, "list_league_members",
        lambda lid: _fake_members(extra=[{
            "user_id": OTHER["id"], "nick": OTHER["nick"],
            "is_admin": False, "joined_at": "2026-06-02T09:00:00+00:00",
        }]),
    )

    resp = client.post(
        "/leagues/join", json={"join_code": "ABCD2345"}, cookies=_cookie_for(OTHER),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["members"]) == 2
    nicks = [m["nick"] for m in body["members"]]
    assert "bartek" in nicks and "daniel" in nicks


def test_join_with_unknown_code_returns_404(monkeypatch):
    from db.queries import LeagueNotFound
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: OTHER)
    def boom(*a):
        raise LeagueNotFound()
    monkeypatch.setattr(leagues_module, "join_league", boom)
    resp = client.post(
        "/leagues/join", json={"join_code": "ZZZZZZZZ"}, cookies=_cookie_for(OTHER),
    )
    assert resp.status_code == 404


def test_join_when_already_member_returns_409(monkeypatch):
    from db.queries import AlreadyMember
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    def boom(*a):
        raise AlreadyMember()
    monkeypatch.setattr(leagues_module, "join_league", boom)
    resp = client.post(
        "/leagues/join", json={"join_code": "ABCD2345"}, cookies=_cookie_for(USER),
    )
    assert resp.status_code == 409
    assert "Już" in resp.json()["detail"]


def test_join_code_with_a_nul_character_returns_422(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    seen = []
    monkeypatch.setattr(leagues_module, "join_league", lambda code, uid: seen.append(code))
    resp = client.post(
        "/leagues/join", json={"join_code": "ABCD\x00345"}, cookies=_cookie_for(USER),
    )
    assert resp.status_code == 422
    assert seen == []


def test_preview_code_with_a_nul_character_is_not_found(monkeypatch):
    seen = []
    monkeypatch.setattr(leagues_module, "get_league_preview_by_code", seen.append)
    resp = client.get("/leagues/preview/ABCD%00345")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Nie znaleziono ligi z tym kodem"
    assert seen == []


def test_join_with_short_code_returns_422(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    resp = client.post(
        "/leagues/join", json={"join_code": "ABC"}, cookies=_cookie_for(USER),
    )
    assert resp.status_code == 422


# --- join: wrong codes are limited per player ---

def _join(user, code="ZZZZZZZZ", ip="5.5.5.5"):
    client.cookies.clear()
    return client.post(
        "/leagues/join", json={"join_code": code}, cookies=_cookie_for(user), headers={"x-forwarded-for": ip},
    )


@pytest.fixture
def join_codes(monkeypatch):
    # ABCD2345 exists, anything else does not. returns the codes that reached the database
    from db.queries import AlreadyMember, LeagueNotFound
    seen = []

    def join(code, user_id):
        seen.append(code)
        if code != "ABCD2345":
            raise LeagueNotFound()
        raise AlreadyMember()

    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: dict(USER if uid == USER["id"] else OTHER))
    monkeypatch.setattr(leagues_module, "join_league", join)
    return seen


def test_join_pauses_after_ten_wrong_codes(join_codes):
    assert [_join(USER).status_code for _ in range(10)] == [404] * 10

    # also with a good code and from another address, until the pause ends
    resp = _join(USER, code="ABCD2345", ip="6.6.6.6")
    assert resp.status_code == 429
    assert resp.json()["detail"].startswith("Zbyt wiele prób, spróbuj ponownie za")
    assert len(join_codes) == 10


def test_join_pause_is_per_player_not_per_address(join_codes):
    for _ in range(10):
        _join(USER)
    assert _join(USER).status_code == 429
    assert _join(OTHER).status_code == 404


def test_opening_the_invite_of_my_own_league_is_not_counted(join_codes):
    assert [_join(USER, code="ABCD2345").status_code for _ in range(30)] == [409] * 30


def test_attempts_are_counted_as_they_start(monkeypatch):
    from db.queries import LeagueNotFound
    seen = []

    def join(code, user_id):
        seen.append(code)
        time.sleep(0.2)  # long enough for all of them to be in flight together
        raise LeagueNotFound()

    monkeypatch.setattr(leagues_module, "join_league", join)

    def attempt(_):
        try:
            leagues_module.join_existing_league(JoinLeagueRequest(join_code="ZZZZZZZZ"), current_user=dict(USER))
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(30) as pool:
        statuses = list(pool.map(attempt, range(30)))
    assert Counter(statuses) == {404: 10, 429: 20}
    assert len(seen) == 10


def test_a_good_code_after_nine_wrong_ones_is_not_counted(join_codes):
    for _ in range(9):
        _join(USER)
    assert _join(USER, code="ABCD2345").status_code == 409
    assert _join(USER).status_code == 404
    assert _join(USER).status_code == 429


def test_a_failure_of_ours_is_not_counted(monkeypatch):
    def broken(code, user_id):
        raise RuntimeError("database is away")

    monkeypatch.setattr(leagues_module, "join_league", broken)
    for _ in range(15):
        with pytest.raises(RuntimeError):
            leagues_module.join_existing_league(JoinLeagueRequest(join_code="ABCD2345"), current_user=dict(USER))


# --- GET /leagues/{id} ---

def test_get_league_as_member_returns_full_detail(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    monkeypatch.setattr(
        leagues_module, "get_league_with_owner", lambda lid: _fake_league(),
    )
    monkeypatch.setattr(leagues_module, "is_league_member", lambda lid, uid: True)
    monkeypatch.setattr(
        leagues_module, "list_league_members", lambda lid: _fake_members(),
    )

    resp = client.get("/leagues/10", cookies=_cookie_for(USER))
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == 10
    assert body["join_code"] == "ABCD2345"


def test_get_league_as_non_member_returns_404(monkeypatch):
    # non-members get 404 — don't leak existence of private leagues
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: OTHER)
    monkeypatch.setattr(
        leagues_module, "get_league_with_owner", lambda lid: _fake_league(),
    )
    monkeypatch.setattr(leagues_module, "is_league_member", lambda lid, uid: False)

    resp = client.get("/leagues/10", cookies=_cookie_for(OTHER))
    assert resp.status_code == 404


def test_get_missing_league_returns_404(monkeypatch):
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    monkeypatch.setattr(leagues_module, "get_league_with_owner", lambda lid: None)

    resp = client.get("/leagues/9999", cookies=_cookie_for(USER))
    assert resp.status_code == 404


# --- GET /leagues/preview/{code} (public) ---

def test_preview_works_without_login(monkeypatch):
    captured = {}
    def fake_preview(code):
        captured["code"] = code
        return {
            "name": "Mundial znajomi", "owner_nick": "bartek",
            "member_count": 3, "competitions": ["Mistrzostwa Świata"],
        }
    monkeypatch.setattr(leagues_module, "get_league_preview_by_code", fake_preview)

    resp = client.get("/leagues/preview/abcd2345")
    assert resp.status_code == 200
    assert resp.json() == {
        "name": "Mundial znajomi", "owner_nick": "bartek",
        "member_count": 3, "competitions": ["Mistrzostwa Świata"],
    }
    # case is handled by the query, router passes the code as-is
    assert captured["code"] == "abcd2345"


def test_preview_empty_scope_means_all(monkeypatch):
    monkeypatch.setattr(
        leagues_module, "get_league_preview_by_code",
        lambda code: {"name": "X", "owner_nick": "bartek", "member_count": 1, "competitions": []},
    )
    resp = client.get("/leagues/preview/ABCD2345")
    assert resp.status_code == 200
    assert resp.json()["competitions"] == []


def test_preview_does_not_leak_ids_or_emails(monkeypatch):
    # even if the query returned more, the response model drops it
    monkeypatch.setattr(
        leagues_module, "get_league_preview_by_code",
        lambda code: {
            "id": 10, "owner_user_id": 1, "email": "b@example.com", "join_code": "ABCD2345",
            "name": "X", "owner_nick": "bartek", "member_count": 1, "competitions": [],
        },
    )
    body = client.get("/leagues/preview/ABCD2345").json()
    assert set(body) == {"name", "owner_nick", "member_count", "competitions"}


def test_preview_unknown_code_404(monkeypatch):
    monkeypatch.setattr(leagues_module, "get_league_preview_by_code", lambda code: None)
    resp = client.get("/leagues/preview/ZZZZ9999")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Nie znaleziono ligi z tym kodem"


def test_preview_code_ranking_does_not_hit_league_ranking(monkeypatch):
    # "ranking" as a code must reach the preview, not /{league_id}/ranking
    monkeypatch.setattr(leagues_module, "get_league_preview_by_code", lambda code: None)
    resp = client.get("/leagues/preview/ranking")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Nie znaleziono ligi z tym kodem"


# --- PATCH /leagues/{id}/settings: only coupon mode (docs/decisions.md #014) ---

def _settings_world(monkeypatch) -> list:
    calls = []
    monkeypatch.setattr(deps_module, "get_user_by_id", lambda uid: USER)
    monkeypatch.setattr(leagues_module, "get_league_with_owner", lambda lid: _fake_league())
    monkeypatch.setattr(leagues_module, "is_league_member", lambda lid, uid: True)
    monkeypatch.setattr(
        leagues_module, "update_league_coupon_settings",
        lambda lid, mode, size, auto: calls.append((lid, mode, size, auto)),
    )
    monkeypatch.setattr(leagues_module, "update_prize_pool", lambda lid, uid, amount: calls.append(("pool", amount)))
    return calls


def test_settings_scope_mode_is_422_and_changes_nothing(monkeypatch):
    calls = _settings_world(monkeypatch)
    resp = client.patch(
        "/leagues/10/settings", json={"ranking_mode": "scope", "coupon_size": 8, "prize_pool_per_person": 5},
        cookies=_cookie_for(USER),
    )
    assert resp.status_code == 422
    assert resp.json()["detail"] == "Ranking ligi liczy tylko mecze z kuponu tygodnia — innego trybu już nie ma"
    assert calls == []


def test_settings_coupon_mode_is_still_accepted(monkeypatch):
    calls = _settings_world(monkeypatch)
    resp = client.patch(
        "/leagues/10/settings", json={"ranking_mode": "coupon", "coupon_size": 8}, cookies=_cookie_for(USER),
    )
    assert resp.status_code == 204
    assert calls == [(10, "coupon", 8, None)]


def test_settings_without_mode_keep_working(monkeypatch):
    calls = _settings_world(monkeypatch)
    resp = client.patch("/leagues/10/settings", json={"coupon_auto": False}, cookies=_cookie_for(USER))
    assert resp.status_code == 204
    assert calls == [(10, None, None, False)]
