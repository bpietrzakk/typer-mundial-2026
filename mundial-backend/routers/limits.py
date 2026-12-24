# in-memory attempt limits shared by the routers (docs/decisions.md #007).
# the rules are in domain/rate_limit.py, each router owns its stores

import threading
from datetime import datetime, timedelta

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


def reserve_attempts(
    stores_and_keys: list[tuple[dict, object]], now: datetime,
    window_seconds: int, max_attempts: int, lockout_seconds: int,
) -> None:
    # raise when any of them is locked, otherwise count the attempt for each as it
    # starts, before the work is done
    with _STEP_LOCK:
        raise_if_locked(stores_and_keys, now)
        for store, key in stores_and_keys:
            count_attempt(store, key, now, window_seconds, max_attempts, lockout_seconds)


def reserve_attempt(
    store: dict, key, now: datetime,
    window_seconds: int, max_attempts: int, lockout_seconds: int,
) -> None:
    # the same for one key. release_attempt gives it back when it should not count
    reserve_attempts([(store, key)], now, window_seconds, max_attempts, lockout_seconds)


def release_attempt(store: dict, key, when: datetime, max_attempts: int) -> None:
    with _STEP_LOCK:
        state = store.get(key)
        if state is not None:
            store[key] = withdraw_attempt(state, when, max_attempts)


def reserve_unless_locked(
    limits: list[tuple[dict, object, int, int, int]], now: datetime,
    failures: dict, in_progress: dict, caller, window_seconds: int, ceiling: int,
) -> datetime | None:
    # limits: keys where an attempt is counted as it starts, each one is (store,
    # key, window_seconds, max_attempts, lockout_seconds). the store of the caller
    # holds failures only, together with the attempts still running they may fill
    # up to ceiling. returns when to try again, or None after counting the attempt,
    # then finish_attempt has to follow
    with _STEP_LOCK:
        until = locked_until([(failures, caller)] + [(store, key) for store, key, *_ in limits], now)
        if until is not None:
            return until
        state = failures.get(caller, RateLimitState())
        recent = sum((now - t).total_seconds() < window_seconds for t in state.attempts)
        running = in_progress.get(caller, 0)
        if recent + running >= ceiling:
            return now + timedelta(seconds=window_seconds)
        in_progress[caller] = running + 1
        for store, key, *rules in limits:
            count_attempt(store, key, now, *rules)
        return None


def finish_attempt(in_progress: dict, caller) -> None:
    with _STEP_LOCK:
        in_progress[caller] -= 1
        if not in_progress[caller]:
            del in_progress[caller]


def add_attempt(
    store: dict, key, now: datetime,
    window_seconds: int, max_attempts: int, lockout_seconds: int,
) -> None:
    # count one attempt without looking for a lockout first
    with _STEP_LOCK:
        count_attempt(store, key, now, window_seconds, max_attempts, lockout_seconds)


def clear_attempts(stores_and_keys: list[tuple[dict, object]]) -> None:
    # forget the counted attempts of these keys, under the same step lock as the checks
    with _STEP_LOCK:
        for store, key in stores_and_keys:
            store.pop(key, None)


def keep_attempts(limits: list[tuple[dict, object, int, int, int]], now: datetime) -> None:
    # count the attempt taken at now again if it was cleared in the meantime
    with _STEP_LOCK:
        for store, key, *rules in limits:
            state = store.get(key)
            if state is None or now not in state.attempts:
                count_attempt(store, key, now, *rules)
