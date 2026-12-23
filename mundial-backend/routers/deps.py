import os
from datetime import datetime, timezone

from fastapi import Cookie, Depends, HTTPException, Response, status

from db.queries import count_accounts_with_email, get_user_by_id, is_oldest_account_with_email
from domain.auth import (
    decode_access_token,
    is_session_too_old,
    is_token_revoked,
    session_max_age_days,
    should_renew_token,
)
from routers.auth_cookie import issue_auth_cookie


_ADMIN_DELETE_BLOCKED_MSG = "Nie można usunąć konta admina, dopóki inne konto ma ten sam adres email"


def _admin_emails() -> set[str]:
    # read at request time so .env changes do not need a restart in dev
    # empty / missing env = no admins, every request to admin endpoint 403s
    raw = os.getenv("ADMIN_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def is_admin(user: dict) -> bool:
    # single source of truth for "is this user an admin": the address is on the list
    # (any letter case) and it maps to this account (decisions #015).
    # used by get_current_user below and to stamp is_admin in the auth and admin routers
    if user["email"].lower() not in _admin_emails():
        return False
    return is_oldest_account_with_email(user["id"], user["email"])


def ensure_account_can_be_deleted(user: dict) -> None:
    # for both deletion endpoints. an admin account stays while another account has
    # the same address, so a listed address keeps mapping to it (decisions #015)
    if is_admin(user) and count_accounts_with_email(user["email"]) > 1:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_ADMIN_DELETE_BLOCKED_MSG)


def get_current_user(
    response: Response,
    access_token: str | None = Cookie(default=None),
) -> dict:
    # FastAPI binds the cookie named 'access_token' to this parameter
    # 401 across the board — frontend can route to /login uniformly on any failure

    if access_token is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Nie jesteś zalogowany",
        )

    secret = os.environ["JWT_SECRET"]
    payload = decode_access_token(access_token, secret)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token nieważny lub wygasł",
        )

    # token signed for a user that no longer exists (deleted account, etc.)
    user = get_user_by_id(int(payload["sub"]))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Konto nie istnieje",
        )

    # tokens signed before the last password change / reset are dead
    changed_at = user.pop("password_changed_at", None)
    if is_token_revoked(payload.get("iat"), changed_at):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesja wygasła, zaloguj się ponownie",
        )

    # renewal does not go on forever: the session ends a set time after sign-in
    now = datetime.now(timezone.utc)
    signed_in_at = payload.get("auth_time")
    if is_session_too_old(signed_in_at, now, session_max_age_days(os.getenv("SESSION_MAX_AGE_DAYS"))):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesja wygasła, zaloguj się ponownie",
        )

    # sliding session: a token older than a day gets a fresh cookie, so people
    # who open the app at least once a week stay logged in until the maximum age
    if should_renew_token(payload.get("iat"), now):
        issue_auth_cookie(response, user["id"], user["nick"], signed_in_at)
    # for the routes that re-issue the cookie themselves
    user["signed_in_at"] = signed_in_at

    # stamp admin flag so /auth/me and every protected route can expose it
    user["is_admin"] = is_admin(user)
    return user


def get_admin_user(current_user: dict = Depends(get_current_user)) -> dict:
    # admin == see is_admin, stamped by get_current_user
    # see docs/decisions.md #005 for why we don't use a users.is_admin column
    if not current_user["is_admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Brak uprawnień",
        )
    return current_user
