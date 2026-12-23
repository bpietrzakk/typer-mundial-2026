# users, email verification and password reset tokens
# every query is a module-level constant — easy to grep, easy to audit
# all parameters use %s, never f-strings with user data (iron rule #6)

from psycopg2.extras import RealDictCursor

from db.connection import get_conn, release_conn
from db.queries.errors import EmailTaken
from domain.emails import account_for_email, same_email

SQL_INSERT_USER = """
    INSERT INTO users (nick, email, password_hash)
    VALUES (%s, %s, %s)
    RETURNING id, nick, email, email_verified, created_at
"""

# emails are matched ignoring letter case, oldest account first.
# lower() here only narrows the search, domain.emails.same_email has the final say
SQL_LIST_ACCOUNTS_BY_EMAIL = """
    SELECT id, email
    FROM users
    WHERE lower(email) = lower(%s)
    ORDER BY id
"""

# the only query that reads password_hash, for the one account picked above
SQL_GET_LOGIN_USER = """
    SELECT id, nick, email, password_hash, email_verified, created_at
    FROM users
    WHERE id = %s
"""

# sign-ups take turns, so each one sees the accounts made before it. the lock is
# transaction level: released on commit/rollback, works behind Neon's pooler too
SQL_LOCK_SIGN_UP = "SELECT pg_advisory_xact_lock(%s)"
_SIGN_UP_LOCK_KEY = 20261223

# password_changed_at is only for the auth dependency (token revocation),
# get_current_user pops it before the dict goes anywhere else
SQL_GET_USER_BY_ID = """
    SELECT id, nick, email, email_verified, created_at, password_changed_at
    FROM users
    WHERE id = %s
"""

SQL_INSERT_EMAIL_VERIFICATION_TOKEN = """
    INSERT INTO email_verification_tokens (user_id, token_hash, expires_at)
    VALUES (%s, %s, %s)
"""

# consume the token: mark it used only if still valid and unused.
# RETURNING user_id is empty when the token is unknown / expired / already used
SQL_CONSUME_EMAIL_VERIFICATION_TOKEN = """
    UPDATE email_verification_tokens
    SET used_at = %s
    WHERE token_hash = %s AND used_at IS NULL AND expires_at > %s
    RETURNING user_id
"""

SQL_MARK_EMAIL_VERIFIED = """
    UPDATE users
    SET email_verified = TRUE
    WHERE id = %s
    RETURNING id, nick, email, email_verified, created_at
"""

SQL_INSERT_PASSWORD_RESET_TOKEN = """
    INSERT INTO password_reset_tokens (user_id, token_hash, expires_at)
    VALUES (%s, %s, %s)
"""

# consume the reset token: usable only if still valid and unused
SQL_CONSUME_PASSWORD_RESET_TOKEN = """
    UPDATE password_reset_tokens
    SET used_at = %s
    WHERE token_hash = %s AND used_at IS NULL AND expires_at > %s
    RETURNING user_id
"""

# password_changed_at comes from the app clock (same clock that signs tokens)
SQL_UPDATE_PASSWORD = """
    UPDATE users
    SET password_hash = %s, password_changed_at = %s
    WHERE id = %s
    RETURNING id, nick, email, email_verified, created_at
"""

SQL_UPDATE_NICK = """
    UPDATE users SET nick = %s WHERE id = %s
    RETURNING id, nick, email, email_verified, created_at
"""

SQL_CHANGE_PASSWORD = """
    UPDATE users SET password_hash = %s, password_changed_at = %s WHERE id = %s
"""

# delete user and all their data in the correct FK order
# leagues of a user who deletes the account (private_leagues.owner_user_id has no ON DELETE).
# lock them first, so nobody joins a league that is about to be deleted
SQL_LOCK_OWNED_LEAGUES = "SELECT id FROM private_leagues WHERE owner_user_id = %s FOR UPDATE"

# the longest-standing other member takes the league over and becomes its admin
SQL_TRANSFER_OWNED_LEAGUES = """
    WITH heir AS (
        SELECT DISTINCT ON (m.private_league_id) m.private_league_id, m.user_id
        FROM private_league_members m
        JOIN private_leagues l ON l.id = m.private_league_id
        WHERE l.owner_user_id = %s AND m.user_id <> %s
        ORDER BY m.private_league_id, m.joined_at, m.user_id
    ), moved AS (
        UPDATE private_leagues l
        SET owner_user_id = heir.user_id
        FROM heir
        WHERE l.id = heir.private_league_id
        RETURNING l.id, l.owner_user_id
    )
    UPDATE private_league_members m
    SET is_admin = TRUE
    FROM moved
    WHERE m.private_league_id = moved.id AND m.user_id = moved.owner_user_id
"""

# what is still owned has nobody else in it: members, scope, coupons and
# bonus questions go with it (ON DELETE CASCADE)
SQL_DELETE_OWNED_LEAGUES = "DELETE FROM private_leagues WHERE owner_user_id = %s"

SQL_DELETE_USER_PREDICTIONS = "DELETE FROM predictions WHERE user_id = %s"
SQL_DELETE_USER_BONUS_PREDICTIONS = "DELETE FROM bonus_predictions WHERE user_id = %s"
SQL_DELETE_USER_GROUP_ADVANCES = "DELETE FROM group_advance_predictions WHERE user_id = %s"
SQL_DELETE_USER_LEAGUE_MEMBERSHIPS = "DELETE FROM private_league_members WHERE user_id = %s"
SQL_DELETE_USER_RESET_TOKENS = "DELETE FROM password_reset_tokens WHERE user_id = %s"
SQL_DELETE_USER_EMAIL_TOKENS = "DELETE FROM email_verification_tokens WHERE user_id = %s"
SQL_DELETE_USER = "DELETE FROM users WHERE id = %s"


# --- user queries ---

def _accounts_with_email(cur, email: str) -> list[dict]:
    # id and email of every account with this address, oldest first
    cur.execute(SQL_LIST_ACCOUNTS_BY_EMAIL, (email,))
    return [dict(row) for row in cur.fetchall() if same_email(row["email"], email)]


def _list_accounts_with_email(email: str) -> list[dict]:
    conn = get_conn()
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                return _accounts_with_email(cur, email)
    finally:
        release_conn(conn)


def create_user(nick: str, email: str, password_hash: str) -> dict:
    # raises EmailTaken when the address has an account already, and may raise
    # psycopg2.errors.UniqueViolation if nick or email is taken
    # router catches both and returns HTTP 409
    # 'with conn:' commits on success or rolls back on exception so the
    # connection goes back to the pool clean
    conn = get_conn()
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(SQL_LOCK_SIGN_UP, (_SIGN_UP_LOCK_KEY,))
                if _accounts_with_email(cur, email):
                    raise EmailTaken()
                cur.execute(SQL_INSERT_USER, (nick, email, password_hash))
                return dict(cur.fetchone())
    finally:
        release_conn(conn)


def get_user_by_email(email: str) -> dict | None:
    # used by /auth/login and the email link endpoints — returns the full row
    # including password_hash so the router can call verify_password().
    # which account an address maps to: domain.emails.account_for_email
    conn = get_conn()
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                account = account_for_email(_accounts_with_email(cur, email), email)
                if account is None:
                    return None
                cur.execute(SQL_GET_LOGIN_USER, (account["id"],))
                row = cur.fetchone()
                return dict(row) if row else None
    finally:
        release_conn(conn)


def is_oldest_account_with_email(user_id: int, email: str) -> bool:
    # used by the admin check (routers/deps.py)
    accounts = _list_accounts_with_email(email)
    return bool(accounts) and accounts[0]["id"] == user_id


def count_accounts_with_email(email: str) -> int:
    # used before an admin account is deleted (routers/deps.py)
    return len(_list_accounts_with_email(email))


def get_user_by_id(user_id: int) -> dict | None:
    # used by the JWT auth dependency to load the current user
    # never returns password_hash — callers don't need it past login
    conn = get_conn()
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(SQL_GET_USER_BY_ID, (user_id,))
                row = cur.fetchone()
                return dict(row) if row else None
    finally:
        release_conn(conn)


def create_email_verification_token(user_id: int, token_hash: str, expires_at) -> None:
    # called right after register — stores only the hash of the emailed token
    conn = get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    SQL_INSERT_EMAIL_VERIFICATION_TOKEN,
                    (user_id, token_hash, expires_at),
                )
    finally:
        release_conn(conn)


def verify_email_token(token_hash: str, now) -> dict | None:
    # consumes the token and flips the user to verified, all in one transaction.
    # returns the updated user, or None if the token is invalid/expired/used
    conn = get_conn()
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    SQL_CONSUME_EMAIL_VERIFICATION_TOKEN,
                    (now, token_hash, now),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                cur.execute(SQL_MARK_EMAIL_VERIFIED, (row["user_id"],))
                return dict(cur.fetchone())
    finally:
        release_conn(conn)


def create_password_reset_token(user_id: int, token_hash: str, expires_at) -> None:
    # called by /auth/forgot-password — stores only the hash of the emailed token
    conn = get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    SQL_INSERT_PASSWORD_RESET_TOKEN,
                    (user_id, token_hash, expires_at),
                )
    finally:
        release_conn(conn)


def reset_password_with_token(token_hash: str, new_password_hash: str, now) -> dict | None:
    # consumes the token and sets the new password, all in one transaction.
    # returns the updated user, or None if the token is invalid/expired/used
    conn = get_conn()
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    SQL_CONSUME_PASSWORD_RESET_TOKEN,
                    (now, token_hash, now),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                cur.execute(SQL_UPDATE_PASSWORD, (new_password_hash, now, row["user_id"]))
                return dict(cur.fetchone())
    finally:
        release_conn(conn)


def update_nick(user_id: int, nick: str) -> dict:
    conn = get_conn()
    try:
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(SQL_UPDATE_NICK, (nick, user_id))
                return dict(cur.fetchone())
    finally:
        release_conn(conn)


def change_password(user_id: int, new_hash: str, changed_at) -> None:
    # changed_at also revokes every token signed before it
    conn = get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(SQL_CHANGE_PASSWORD, (new_hash, changed_at, user_id))
    finally:
        release_conn(conn)


def delete_user(user_id: int) -> None:
    # delete in FK-safe order inside a single transaction
    conn = get_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(SQL_LOCK_OWNED_LEAGUES, (user_id,))
                cur.execute(SQL_TRANSFER_OWNED_LEAGUES, (user_id, user_id))
                cur.execute(SQL_DELETE_OWNED_LEAGUES, (user_id,))
                cur.execute(SQL_DELETE_USER_PREDICTIONS, (user_id,))
                cur.execute(SQL_DELETE_USER_BONUS_PREDICTIONS, (user_id,))
                cur.execute(SQL_DELETE_USER_GROUP_ADVANCES, (user_id,))
                cur.execute(SQL_DELETE_USER_LEAGUE_MEMBERSHIPS, (user_id,))
                cur.execute(SQL_DELETE_USER_RESET_TOKENS, (user_id,))
                cur.execute(SQL_DELETE_USER_EMAIL_TOKENS, (user_id,))
                cur.execute(SQL_DELETE_USER, (user_id,))
    finally:
        release_conn(conn)
