"""Amazon US pause switch ("circuit breaker"), shared by every worker process.

When nearly every recent Amazon US page is refused (block page or captcha),
sending more requests only keeps the IPs flagged. So:

1. Counting: each page result is counted in one-minute buckets in the Django
   cache (Redis in production, so all worker processes share it).
2. Pause: when the last ``AMAZON_US_BREAKER_WINDOW_MIN`` minutes hold at least
   ``AMAZON_US_BREAKER_MIN_TRIES`` results and at least
   ``AMAZON_US_BREAKER_BLOCK_RATIO`` of them were refused, Amazon US scraping
   pauses for ``AMAZON_US_BREAKER_PAUSE_MIN`` minutes (default 5). No request
   is sent; the scraper answers ``blocked_paused`` straight away.
3. Test pages: after the pause, up to ``AMAZON_US_BREAKER_PROBES`` product
   lookups (default 5) share one minimum request gap across workers. Each
   lookup reports one result. One success resumes full scraping. If all fail
   or a worker loses a result, another normal pause follows.

``AMAZON_US_BREAKER=0`` turns it off. Without a cache it does nothing.
Outside recovery, only refusals count against Amazon.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

PAUSED_CODE = "blocked_paused"
_P = "amzus-breaker:"
_OPEN_UNTIL = _P + "open_until"
_PROBING = _P + "probing"
_PROBE_LEFT = _P + "probe_left"
_PROBE_FAILED = _P + "probe_failed"
_PROBE_DEADLINE = _P + "probe_deadline"
_PROBE_GAP = _P + "probe_gap"
_STATE_KEYS = (_OPEN_UNTIL, _PROBING, _PROBE_LEFT, _PROBE_FAILED, _PROBE_DEADLINE)
# A new HTTP session can make two ZIP requests and a product request (30s
# each). Allow extra time for queueing, request spacing and parsing.
PROBE_TIMEOUT_SEC = 120
_TRIPS = _P + "trips"


def _env_float(name: str, default: float, low: float, high: float) -> float:
    try:
        value = float((os.environ.get(name) or "").strip() or default)
    except ValueError:
        return default
    return max(low, min(high, value))


def enabled() -> bool:
    return (os.environ.get("AMAZON_US_BREAKER") or "1").strip().lower() not in ("0", "false", "no", "off")


def pause_sec() -> int:
    return int(_env_float("AMAZON_US_BREAKER_PAUSE_MIN", 5, 0.5, 120) * 60)


def window_min() -> int:
    return int(_env_float("AMAZON_US_BREAKER_WINDOW_MIN", 10, 1, 60))


def min_tries() -> int:
    return int(_env_float("AMAZON_US_BREAKER_MIN_TRIES", 30, 3, 10000))


def block_ratio() -> float:
    return _env_float("AMAZON_US_BREAKER_BLOCK_RATIO", 0.9, 0.5, 1.0)


def probes() -> int:
    return int(_env_float("AMAZON_US_BREAKER_PROBES", 5, 1, 50))


def _cache():
    try:
        from django.conf import settings

        if not settings.configured:
            return None
        from django.core.cache import cache

        return cache
    except Exception:
        return None


def is_refusal(code: str) -> bool:
    """Amazon refused the page (block page, captcha, 403/503). Our own pause is not one."""
    code = (code or "").lower()
    if not code or code == PAUSED_CODE:
        return False
    return code.startswith(("blocked", "captcha", "challenge", "dog_page")) or code in ("http_403", "http_503")


def _minute(now: float) -> int:
    return int(now // 60)


def _bucket_keys(now: float) -> list[tuple[str, str]]:
    m = _minute(now)
    return [(f"{_P}ok:{i}", f"{_P}blk:{i}") for i in range(m - window_min() + 1, m + 1)]


def _incr(cache, key: str, ttl: int) -> int:
    try:
        cache.add(key, 0, ttl)
        return int(cache.incr(key))
    except Exception:
        return 0


def _clear_window(cache, now: float) -> None:
    try:
        cache.delete_many([k for pair in _bucket_keys(now) for k in pair])
    except Exception:
        pass


def _fmt_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M UTC")


def paused_message(until: float | None = None) -> str:
    when = f" Next try after {_fmt_utc(until)}." if until else " Testing a few pages now."
    return (
        "Amazon US scraping paused: nearly every recent page was refused by Amazon "
        f"(block or captcha).{when} Price and stock were left unchanged."
    )


def _state(cache, now: float) -> dict:
    """Advance an exhausted test round without consuming a test slot."""
    state = cache.get_many(_STATE_KEYS)
    if (
        not state.get(_PROBING)
        or now < state.get(_OPEN_UNTIL, 0)
        or state.get(_PROBE_LEFT, 1) > 0
    ):
        return state

    deadline = state.get(_PROBE_DEADLINE)
    if deadline is None:
        # Also covers exhausted rounds left by older workers. Never extend
        # the deadline when another worker checks the same round.
        deadline = cache.get_or_set(_PROBE_DEADLINE, now + PROBE_TIMEOUT_SEC, 3600)
        state[_PROBE_DEADLINE] = deadline
    if now >= deadline:
        failed = state.get(_PROBE_FAILED, 0)
        _trip(
            cache, now, reason=f"test results timed out ({failed}/{probes()} failed)",
            expected_deadline=deadline,
        )
        return cache.get_many(_STATE_KEYS)
    return state


def check() -> tuple[bool, float | None]:
    """``(allowed, paused_until)``. While testing after a pause, only the test pages are allowed."""
    allowed, until, _ = reserve()
    return allowed, until


def reserve(*, allow_probe: bool = True) -> tuple[bool, float | None, int | None]:
    """Return permission, pause expiry and the test number from the same reservation."""
    if not enabled():
        return True, None, None
    cache = _cache()
    if cache is None:
        return True, None, None
    now = time.time()
    try:
        state = _state(cache, now)
        until = state.get(_OPEN_UNTIL)
        if until is not None and now < float(until):
            return False, float(until), None
        if not state.get(_PROBING):
            return True, None, None
        if not allow_probe or state.get(_PROBE_LEFT, 1) <= 0:
            return False, None, None
        # During recovery share one minimum request gap across all workers.
        # A busy worker leaves the product pending without taking a slot.
        gap = _env_float("AMAZON_US_MIN_REQUEST_GAP_SEC", 2, 0, 60)
        if gap and not cache.add(_PROBE_GAP, 1, gap):
            return False, None, None
        if _PROBE_LEFT not in state:
            cache.add(_PROBE_LEFT, probes(), pause_sec() + 3600)
        left = int(cache.decr(_PROBE_LEFT))
        if left == 0:
            cache.add(_PROBE_DEADLINE, now + PROBE_TIMEOUT_SEC, 3600)
    except Exception:
        return True, None, None
    if left >= 0:
        return True, None, probes() - left
    return False, None, None  # every test page is out; waiting for their results


def record(code: str = "", *, success: bool = False) -> None:
    """Count one Amazon US page result and pause when nearly all were refused."""
    if not enabled():
        return
    cache = _cache()
    if cache is None:
        return
    now = time.time()
    refused = (not success) and is_refusal(code)
    try:
        state = _state(cache, now)
        probing = bool(state.get(_PROBING))
        until = state.get(_OPEN_UNTIL)
    except Exception:
        return
    if until is not None and now < float(until):
        return  # a page sent before the pause began; it says nothing new
    if _PROBE_DEADLINE in state and now >= state[_PROBE_DEADLINE]:
        return  # another worker is still opening the new pause
    if success:
        if probing:
            logger.warning("Amazon US pause: a test page got through; scraping resumes.")
            try:
                cache.delete_many([*_STATE_KEYS, _PROBE_GAP, _TRIPS])
            except Exception:
                pass
        _incr(cache, f"{_P}ok:{_minute(now)}", window_min() * 60 + 120)
        return
    if probing:
        # Any failed test page counts: a timeout does not prove Amazon accepts us again.
        if _incr(cache, _PROBE_FAILED, pause_sec() + 3600) >= probes():
            _trip(cache, now, reason=f"all {probes()} test pages failed")
        return
    if not refused:
        return
    _incr(cache, f"{_P}blk:{_minute(now)}", window_min() * 60 + 120)
    ok = blk = 0
    try:
        values = cache.get_many([k for pair in _bucket_keys(now) for k in pair])
    except Exception:
        return
    for ok_key, blk_key in _bucket_keys(now):
        ok += int(values.get(ok_key) or 0)
        blk += int(values.get(blk_key) or 0)
    total = ok + blk
    if total >= min_tries() and blk / total >= block_ratio():
        _trip(cache, now, reason=f"{blk} of the last {total} pages refused in {window_min()} min")


def _trip(cache, now: float, *, reason: str, expected_deadline: float | None = None) -> None:
    until = now + pause_sec()
    try:
        if not cache.add(_P + "trip-lock", "1", 5):
            return  # another process is pausing at this moment
        if expected_deadline is not None and cache.get(_PROBE_DEADLINE) != expected_deadline:
            return  # the round already finished
        cache.set(_OPEN_UNTIL, until, pause_sec() + 60)
        cache.set(_PROBING, "1", pause_sec() + 3600)
        cache.set(_PROBE_LEFT, probes(), pause_sec() + 3600)
        cache.delete_many([_PROBE_FAILED, _PROBE_DEADLINE, _PROBE_GAP])
        trips = _incr(cache, _TRIPS, 24 * 3600)
    except Exception:
        return
    _clear_window(cache, now)
    logger.warning(
        "Amazon US pause #%d: %s; no Amazon US requests until %s, then %d test pages.",
        trips, reason, _fmt_utc(until), probes(),
    )


def status() -> dict:
    """For the amazon_us_breaker command and the logs."""
    cache = _cache()
    now = time.time()
    out = {
        "enabled": enabled(), "cache": cache is not None, "paused_until": None,
        "testing": False, "test_pages_left": None, "test_pages_failed": 0,
        "result_wait_sec": None,
        "pauses_last_24h": 0, "window_ok": 0, "window_refused": 0,
        "settings": {
            "pause_min": pause_sec() / 60, "window_min": window_min(), "min_tries": min_tries(),
            "block_ratio": block_ratio(), "test_pages": probes(),
        },
    }
    if cache is None:
        return out
    try:
        state = _state(cache, now) if out["enabled"] else {}
        until = state.get(_OPEN_UNTIL)
        out["paused_until"] = _fmt_utc(float(until)) if until and now < float(until) else None
        out["testing"] = bool(state.get(_PROBING)) and not out["paused_until"]
        left = state.get(_PROBE_LEFT)
        out["test_pages_left"] = max(0, int(left)) if left is not None else None
        out["test_pages_failed"] = int(state.get(_PROBE_FAILED, 0))
        if out["testing"] and _PROBE_DEADLINE in state:
            out["result_wait_sec"] = max(0, int(state[_PROBE_DEADLINE] - now))
        out["pauses_last_24h"] = int(cache.get(_TRIPS) or 0)
        values = cache.get_many([k for pair in _bucket_keys(now) for k in pair])
        for ok_key, blk_key in _bucket_keys(now):
            out["window_ok"] += int(values.get(ok_key) or 0)
            out["window_refused"] += int(values.get(blk_key) or 0)
    except Exception:
        pass
    return out


def reset() -> None:
    """Clear the pause and all counters (scraping resumes at once)."""
    cache = _cache()
    if cache is None:
        return
    now = time.time()
    try:
        cache.delete_many([*_STATE_KEYS, _PROBE_GAP, _TRIPS, _P + "trip-lock"])
    except Exception:
        pass
    _clear_window(cache, now)
