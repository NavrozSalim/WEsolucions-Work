"""Pace price/stock updates sent to Reverb, shared by every worker process.

Reverb allows 600 updates a minute (3,000 per 10 minutes) and answers 429 when an
app sends more. This app paces itself well below that:

- At most ``REVERB_PUSH_BATCH`` updates (default 60) in one batch.
- After a full batch, wait at least ``REVERB_PUSH_GAP_SEC`` (default 60) after the
  last update, and start the next batch no sooner than ``REVERB_PUSH_PERIOD_SEC``
  (default 120) after the batch began. With the defaults: 60 updates in the first
  minute, nothing in the second, the next 60 from the third minute.
- A batch that is not full also ends once nothing was sent for that long.

The count is kept per Reverb account (the API token), in the Celery Redis
(``REDIS_URL``), so scheduled updates, manual pushes and scrape pushes on any
server share one budget. Without Redis each process paces on its own.

``REVERB_PUSH_PACE=0`` turns pacing off.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

_KEY_PREFIX = "reverb-push-pace:"
_REDIS_RETRY_AFTER_SEC = 60.0
# Sleep in short steps so a Stop on the push is noticed while waiting.
_SLEEP_STEP_SEC = 5.0

# Returns how many milliseconds the caller must wait; 0 means "send now" and the
# update is counted. Same rules as ``decide`` below.
_RESERVE_LUA = """
if redis.replicate_commands then pcall(redis.replicate_commands) end
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local batch = tonumber(ARGV[1])
local gap = tonumber(ARGV[2])
local period = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])
local start = tonumber(redis.call('HGET', KEYS[1], 'start') or '0')
local count = tonumber(redis.call('HGET', KEYS[1], 'count') or '0')
local last = tonumber(redis.call('HGET', KEYS[1], 'last') or '0')
local ready = math.max(start + period, last + gap)
if start > 0 and count < batch and now < ready then
  redis.call('HSET', KEYS[1], 'count', count + 1, 'last', now)
  redis.call('EXPIRE', KEYS[1], ttl)
  return 0
end
if start == 0 or now >= ready then
  redis.call('HSET', KEYS[1], 'start', now, 'count', 1, 'last', now)
  redis.call('EXPIRE', KEYS[1], ttl)
  return 0
end
return ready - now
"""

# Blocks the account for ARGV[1] milliseconds (after Reverb answered 429).
_BLOCK_LUA = """
if redis.replicate_commands then pcall(redis.replicate_commands) end
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local wait = tonumber(ARGV[1])
local batch = tonumber(ARGV[2])
local gap = tonumber(ARGV[3])
local period = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])
redis.call('HSET', KEYS[1], 'start', now + wait - period, 'count', batch, 'last', now + wait - gap)
redis.call('EXPIRE', KEYS[1], ttl + math.ceil(wait / 1000))
return 0
"""


class ReverbPushStopped(Exception):
    """The push was stopped while it waited for the Reverb pause."""


def _env_float(name: str, default: float, low: float, high: float) -> float:
    try:
        value = float((os.environ.get(name) or "").strip() or default)
    except ValueError:
        return default
    return max(low, min(high, value))


def enabled() -> bool:
    return (os.environ.get("REVERB_PUSH_PACE") or "1").strip().lower() not in ("0", "false", "no", "off")


def batch_size() -> int:
    return int(_env_float("REVERB_PUSH_BATCH", 60, 1, 500))


def gap_sec() -> float:
    return _env_float("REVERB_PUSH_GAP_SEC", 60, 0, 3600)


def period_sec() -> float:
    return _env_float("REVERB_PUSH_PERIOD_SEC", 120, 0, 3600)


def account_key(token: str | None, store_id=None) -> str:
    """One key per Reverb account. The token is hashed, never stored."""
    token = (token or "").strip()
    if token:
        return _KEY_PREFIX + hashlib.sha256(token.encode("utf-8")).hexdigest()[:24]
    return _KEY_PREFIX + "store:" + str(store_id or "unknown")


def decide(state: dict | None, now: float, *, batch: int, gap: float, period: float) -> tuple[float, dict]:
    """Pure pacing rule (seconds). Returns ``(wait, new_state)``; wait 0 = send now.

    ``state`` holds ``start`` (batch start), ``count`` (updates in the batch) and
    ``last`` (last update time).
    """
    state = dict(state or {})
    start = float(state.get("start") or 0)
    count = int(state.get("count") or 0)
    last = float(state.get("last") or 0)
    ready = max(start + period, last + gap)
    if start > 0 and count < batch and now < ready:
        return 0.0, {"start": start, "count": count + 1, "last": now}
    if start <= 0 or now >= ready:
        return 0.0, {"start": now, "count": 1, "last": now}
    return ready - now, state


def blocked_state(now: float, wait: float, *, batch: int, gap: float, period: float) -> dict:
    """State that makes ``decide`` wait ``wait`` seconds from ``now``."""
    return {"start": now + wait - period, "count": batch, "last": now + wait - gap}


def _clock() -> float:
    return time.time()


class _LocalStore:
    """In-process fallback when Redis cannot be reached."""

    def __init__(self):
        self._lock = threading.Lock()
        self._states: dict[str, dict] = {}

    def reserve(self, key, *, batch, gap, period) -> float:
        with self._lock:
            wait, new_state = decide(self._states.get(key), _clock(), batch=batch, gap=gap, period=period)
            self._states[key] = new_state
            return wait

    def block(self, key, wait, *, batch, gap, period) -> None:
        with self._lock:
            self._states[key] = blocked_state(_clock(), wait, batch=batch, gap=gap, period=period)

    def clear(self) -> None:
        with self._lock:
            self._states.clear()


_local = _LocalStore()
_redis_lock = threading.Lock()
_redis_client = None
_redis_down_until = 0.0
_scripts: dict = {}


def _redis():
    """Shared Redis client, or None when REDIS_URL is unset or was unreachable just now."""
    global _redis_client
    if time.time() < _redis_down_until:
        return None
    url = (os.environ.get("REDIS_URL") or "").strip()
    if not url.startswith(("redis://", "rediss://")):
        return None
    with _redis_lock:
        if _redis_client is None:
            import redis

            _redis_client = redis.Redis.from_url(url, socket_connect_timeout=3, socket_timeout=5)
            _scripts["reserve"] = _redis_client.register_script(_RESERVE_LUA)
            _scripts["block"] = _redis_client.register_script(_BLOCK_LUA)
        return _redis_client


def _redis_failed(exc: Exception) -> None:
    global _redis_down_until
    _redis_down_until = time.time() + _REDIS_RETRY_AFTER_SEC
    logger.warning("Reverb push pacing: Redis unavailable (%s); pacing per process for now.", type(exc).__name__)


def _ttl(gap: float, period: float) -> int:
    return int(max(gap, period)) + 60


def _reserve(key: str) -> float:
    batch, gap, period = batch_size(), gap_sec(), period_sec()
    client = _redis()
    if client is not None:
        try:
            ms = _scripts["reserve"](
                keys=[key],
                args=[batch, int(gap * 1000), int(period * 1000), _ttl(gap, period)],
            )
            return max(0.0, float(ms or 0) / 1000.0)
        except Exception as exc:  # noqa: BLE001 - any Redis error falls back to local pacing
            _redis_failed(exc)
    return _local.reserve(key, batch=batch, gap=gap, period=period)


def wait_for_slot(key: str, *, should_abort=None, sleep=time.sleep) -> float:
    """Block until this account may send one more update. Returns seconds waited.

    Raises ``ReverbPushStopped`` when ``should_abort()`` turns true while waiting.
    """
    if not enabled():
        return 0.0
    waited = 0.0
    logged = False
    while True:
        wait = _reserve(key)
        if wait <= 0:
            return waited
        if not logged:
            logger.info("Reverb push pacing: batch of %d sent, waiting %.0f s before the next one.", batch_size(), wait)
            logged = True
        step = min(wait, _SLEEP_STEP_SEC)
        sleep(step)
        waited += step
        if should_abort is not None and should_abort():
            raise ReverbPushStopped("Push stopped while waiting for the Reverb pause.")


def block_for(key: str, wait: float) -> None:
    """Make every worker pause this account for ``wait`` seconds (after a 429)."""
    if not enabled() or wait <= 0:
        return
    batch, gap, period = batch_size(), gap_sec(), period_sec()
    client = _redis()
    if client is not None:
        try:
            _scripts["block"](
                keys=[key],
                args=[int(wait * 1000), batch, int(gap * 1000), int(period * 1000), _ttl(gap, period)],
            )
            return
        except Exception as exc:  # noqa: BLE001
            _redis_failed(exc)
    _local.block(key, wait, batch=batch, gap=gap, period=period)


def reset_local_state() -> None:
    """Tests: forget in-process pacing."""
    _local.clear()
