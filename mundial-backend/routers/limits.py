# in-memory attempt limits shared by the routers (docs/decisions.md #007).
# the rules are in domain/rate_limit.py, each router owns its stores

import threading
from datetime import datetime

from fastapi import HTTPException, status

from domain.rate_limit import RateLimitState, is_locked, is_stale, record_attempt, withdraw_attempt

# makes checking and counting one step, held only for that
_STEP_LOCK = threading.Lock()


def count_attempt(
    store: dict, key, now: datetime,
    window_seconds: int, max_attempts: int, lockout_seconds: int,
) -> None:
    # count one attempt for this key, then forget keys nobody used for a while.
    # copy and pop: other request threads write to the same store
    state = store.get(key, RateLimitState())
    store[key] = record_attempt(state, now, window_seconds, max_attempts, lockout_seconds)
    for stale_key in [k for k, st in list(store.items()) if is_stale(st, now, window_seconds)]:
        store.pop(stale_key, None)


def locked_until(stores_and_keys: list[tuple[dict, object]], now: datetime) -> datetime | None:
    # latest lockout among the given keys, None when none of them is locked
    until = None
    for store, key in stores_and_keys:
        state = store.get(key)
        if state is not None and is_locked(state, now):
            until = max(until, state.locked_until) if until else state.locked_until
    return until


def raise_if_locked(stores_and_keys: list[tuple[dict, object]], now: datetime) -> None:
    until = locked_until(stores_and_keys, now)
    if until is None:
        return
    delta = until - now
    minutes = int(delta.total_seconds() // 60)
    time_str = f"{minutes} min" if minutes > 0 else f"{int(delta.total_seconds())} s"
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=f"Zbyt wiele prób, spróbuj ponownie za {time_str}",
    )


def reserve_attempt(
    store: dict, key, now: datetime,
    window_seconds: int, max_attempts: int, lockout_seconds: int,
) -> None:
    # raise when locked, otherwise count the attempt as it starts, before the
    # work is done. release_attempt gives it back when it should not count
    with _STEP_LOCK:
        raise_if_locked([(store, key)], now)
        count_attempt(store, key, now, window_seconds, max_attempts, lockout_seconds)


def release_attempt(store: dict, key, when: datetime, max_attempts: int) -> None:
    with _STEP_LOCK:
        state = store.get(key)
        if state is not None:
            store[key] = withdraw_attempt(state, when, max_attempts)
