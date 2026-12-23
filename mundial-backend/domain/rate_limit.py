from dataclasses import dataclass, field
from datetime import datetime, timedelta


# CLAUDE.md "Reguły biznesowe — Auth": max 5 login attempts per minute per IP,
# then a 15 minute lockout. only FAILED attempts count — a successful login
# resets the counter (see reset()).
MAX_ATTEMPTS = 5
WINDOW_SECONDS = 60
LOCKOUT_SECONDS = 15 * 60
# failures plus logins still being checked, per IP. above MAX_ATTEMPTS because
# friends on the same wifi may sign in at the same moment
LOGIN_IP_CEILING = 20

# Resend verification rate limits
RESEND_MAX_ATTEMPTS = 3
RESEND_WINDOW_SECONDS = 3600
RESEND_LOCKOUT_SECONDS = 3600

# failed logins per email, from any IP: slows down password guessing spread
# over many IPs. a locked account unlocks by itself after 15 minutes
LOGIN_EMAIL_MAX_ATTEMPTS = 10
LOGIN_EMAIL_WINDOW_SECONDS = 15 * 60
LOGIN_EMAIL_LOCKOUT_SECONDS = 15 * 60

# wrong league codes per signed-in player. a typo or two is normal, ten are not
JOIN_MAX_ATTEMPTS = 10
JOIN_WINDOW_SECONDS = 15 * 60
JOIN_LOCKOUT_SECONDS = 15 * 60

# new accounts per IP. generous, friends often sign up on the same wifi
REGISTER_MAX_ATTEMPTS = 10
REGISTER_WINDOW_SECONDS = 3600
REGISTER_LOCKOUT_SECONDS = 3600


@dataclass
class RateLimitState:
    # timestamps of recent attempts, oldest first
    attempts: list[datetime] = field(default_factory=list)
    # set when the lockout triggers; None means "not locked"
    locked_until: datetime | None = None


def is_locked(state: RateLimitState, now: datetime) -> bool:
    # locked while now is before the lockout expiry
    return state.locked_until is not None and now < state.locked_until


def record_attempt(
    state: RateLimitState, 
    now: datetime, 
    window_seconds: int = WINDOW_SECONDS, 
    max_attempts: int = MAX_ATTEMPTS, 
    lockout_seconds: int = LOCKOUT_SECONDS
) -> RateLimitState:
    # drop attempts that fell out of the sliding window, then add this one.
    # if that pushes us to max_attempts within the window, start the lockout.
    recent = [
        t for t in state.attempts
        if (now - t).total_seconds() < window_seconds
    ]
    recent.append(now)

    locked_until = state.locked_until
    if len(recent) >= max_attempts:
        locked_until = now + timedelta(seconds=lockout_seconds)

    return RateLimitState(attempts=recent, locked_until=locked_until)


def withdraw_attempt(state: RateLimitState, when: datetime, max_attempts: int) -> RateLimitState:
    # take back one attempt counted in advance, the lockout goes with it when
    # too few are left
    attempts = list(state.attempts)
    if when in attempts:
        attempts.remove(when)
    locked_until = state.locked_until if len(attempts) >= max_attempts else None
    return RateLimitState(attempts=attempts, locked_until=locked_until)


def record_failure(state: RateLimitState, now: datetime) -> RateLimitState:
    # alias for backward compatibility / login logic
    return record_attempt(state, now, WINDOW_SECONDS, MAX_ATTEMPTS, LOCKOUT_SECONDS)


def reset() -> RateLimitState:
    # called after a successful login — clears the slate for that IP
    return RateLimitState()


def is_stale(state: RateLimitState, now: datetime, window_seconds: int) -> bool:
    # nothing left to remember: not locked and every attempt is out of the window.
    # the router drops such keys so the in-memory dicts don't grow forever
    if is_locked(state, now):
        return False
    return all((now - t).total_seconds() >= window_seconds for t in state.attempts)


def client_ip_from_forwarded(forwarded: str | None, peer: str | None, trusted_hops: int = 1) -> str:
    # X-Forwarded-For is "client, proxy1, proxy2"; every proxy appends the peer
    # it saw, so only the right end is trustworthy. trusted_hops = how many
    # proxies we sit behind: 1 takes the rightmost entry, 2 the one before it.
    # 0 ignores the header (direct connection)
    entries = [e.strip() for e in (forwarded or "").split(",") if e.strip()]
    if trusted_hops <= 0 or not entries:
        return peer or "unknown"
    return entries[max(len(entries) - trusted_hops, 0)]
