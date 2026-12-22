"""
Residential proxy pool for Amazon US (``amazon.com``) HTTP scrapes.

Same sticky pool as Amazon AU / eBay AU. Only US lists are read, so an AU
proxy never ends up in front of ``amazon.com`` on a shared env file.

Configuration (precedence for URLs):

    AMAZON_US_PROXY_URLS  — Amazon-only list (optional)
    US_PROXY_URLS         — shared US list when the Amazon list is unset

    AMAZON_US_DISABLE_PROXIES          — 1 to send Amazon from the VPS IP
    AMAZON_US_MIN_REQUEST_GAP_SEC      — per-proxy gap (default 2)
    AMAZON_US_PROXY_BLOCK_COOLDOWN_SEC — cooldown after the first block (default 300);
                                         repeat blocks double it
    AMAZON_US_PROXY_MAX_COOLDOWN_SEC   — longest cooldown (default 7200)
    AMAZON_US_PROXY_ROTATE             — 0 to keep one proxy per scrape lane (default 1)

Rotation (``reserve_ready_proxy``): each product page goes to whichever proxy
is free, so every proxy works at once. Without it a lane stays on one proxy
and waits out that proxy's gap, so 5 lanes used 5 of 17 proxies and at most 15
pages a minute (2026-12-22). The gap and the cooldown after a refusal are kept
in the shared cache, so every worker process (and every server on the same
Redis) respects them for the same IP: one IP never gets more than one page per
``AMAZON_US_MIN_REQUEST_GAP_SEC``.
"""
from __future__ import annotations

import hashlib
import logging
import os
import random
import re
import threading
import time
from typing import Optional

from .amazon_us_pool import ScoredProxyPool
from .costco_au_proxies import (
    CostcoAuProxyPool,
    ProxyAssignment,
    _normalize_proxy,
)

logger = logging.getLogger("scrapers.amazon_us.proxies")

_POOL_LOCK = threading.Lock()
_POOL: Optional[CostcoAuProxyPool] = None


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def proxies_disabled() -> bool:
    return (os.environ.get("AMAZON_US_DISABLE_PROXIES") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def load_us_proxy_urls(primary_var: str, env: dict | None = None) -> list[str]:
    """``primary_var`` first, then ``US_PROXY_URLS``. Shared by Amazon US and eBay US."""
    source = os.environ if env is None else env
    scheme = (source.get("PROXY_SCHEME") or "http").lower()
    user = source.get("PROXY_USER", "")
    password = source.get("PROXY_PASS", "")
    for var in (primary_var, "US_PROXY_URLS"):
        raw = (source.get(var) or "").strip()
        if not raw:
            continue
        out: list[str] = []
        for part in re.split(r"[\s,]+", raw):
            norm = _normalize_proxy(part.strip(), scheme, user, password) if part.strip() else None
            if norm and norm not in out:
                out.append(norm)
        if out:
            return out
    return []


def load_amazon_us_proxy_urls(env: dict | None = None) -> list[str]:
    return load_us_proxy_urls("AMAZON_US_PROXY_URLS", env)


def get_pool() -> Optional[CostcoAuProxyPool]:
    if proxies_disabled():
        return None
    global _POOL
    if _POOL is not None:
        return _POOL
    with _POOL_LOCK:
        if _POOL is None:
            urls = load_amazon_us_proxy_urls()
            if not urls:
                return None
            _POOL = ScoredProxyPool(
                urls, min_gap_sec=max(0.0, _env_float("AMAZON_US_MIN_REQUEST_GAP_SEC", 2.0)), name="Amazon US",
            )
            logger.info(
                "Amazon US proxy pool initialised: %d proxies, min_gap=%.1fs",
                len(urls), _POOL._min_gap_sec,
            )
    return _POOL


def reset_pool_for_tests() -> None:
    global _POOL
    with _POOL_LOCK:
        _POOL = None


def proxies_configured() -> bool:
    pool = get_pool()
    return pool is not None and pool.size > 0


def acquire_proxy(*, force_rotate: bool = False) -> Optional[ProxyAssignment]:
    pool = get_pool()
    if pool is None:
        return None
    return pool.acquire(force_rotate=force_rotate)


def wait_for_gap(assignment: Optional[ProxyAssignment]) -> None:
    pool = get_pool()
    if pool is not None and assignment is not None:
        pool.wait_for_gap(assignment)


def mark_blocked(assignment: Optional[ProxyAssignment]) -> None:
    pool = get_pool()
    if pool is not None and assignment is not None:
        pool.mark_blocked(
            assignment,
            cooldown_sec=max(10.0, _env_float("AMAZON_US_PROXY_BLOCK_COOLDOWN_SEC", 300.0)),
        )
        _share_cooldown(pool, assignment)


# -- rotation across every proxy, shared by all workers ------------------------

_SHARED = "amzus-px:"


def _cache():
    try:
        from django.conf import settings

        if not settings.configured:
            return None
        from django.core.cache import cache

        return cache
    except Exception:
        return None


def _proxy_id(url: str) -> str:
    """Opaque id per proxy URL: the same IP on another worker or server maps to the same keys."""
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def _gap_key(url: str) -> str:
    return f"{_SHARED}gap:{_proxy_id(url)}"


def _cool_key(url: str) -> str:
    return f"{_SHARED}cool:{_proxy_id(url)}"


def gap_sec() -> float:
    return max(0.0, _env_float("AMAZON_US_MIN_REQUEST_GAP_SEC", 2.0))


def rotation_enabled() -> bool:
    if (os.environ.get("AMAZON_US_PROXY_ROTATE") or "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    return proxies_configured() and _cache() is not None


def _share_cooldown(pool, assignment: ProxyAssignment) -> None:
    """Tell every worker that this proxy is cooling, for as long as this worker's pool says."""
    cache = _cache()
    if cache is None:
        return
    try:
        remain = pool._cooldown_until.get(assignment.index, 0.0) - time.monotonic()
        if remain >= 1:
            cache.set(_cool_key(assignment.url), 1, int(remain))
    except Exception:
        pass


def _ordered_candidates(pool, now: float) -> list[int]:
    """Proxies this worker does not see cooling, good ones first (weighted random order)."""
    scores = getattr(pool, "_score", None)
    keyed = []
    for i in range(pool.size):
        if pool._cooldown_until.get(i, 0.0) > now:
            continue
        weight = max(1e-6, scores(i) ** 2) if scores else 1.0
        keyed.append((random.random() ** (1.0 / weight), i))
    keyed.sort(reverse=True)
    return [i for _, i in keyed]


def reserve_ready_proxy(max_wait_sec: Optional[float] = None) -> Optional[ProxyAssignment]:
    """A proxy no worker has used in the last gap and none sees cooling, reserved for one page.

    Waits up to ``max_wait_sec`` (default: one gap plus 10 s) for one to come
    free. ``None`` when rotation is off or every proxy is cooling; the caller
    then uses its lane's own proxy the old way.
    """
    if not rotation_enabled():
        return None
    pool = get_pool()
    cache = _cache()
    if pool is None or cache is None or not pool.size:
        return None
    gap = gap_sec()
    ttl = max(1, int(round(gap))) if gap > 0 else 0
    deadline = time.monotonic() + (gap + 10.0 if max_wait_sec is None else max(0.0, max_wait_sec))
    urls = pool.urls
    while True:
        candidates = _ordered_candidates(pool, time.monotonic())
        try:
            cooling = cache.get_many([_cool_key(urls[i]) for i in candidates]) if candidates else {}
        except Exception:
            return None
        ready = [i for i in candidates if _cool_key(urls[i]) not in cooling]
        if not ready:
            return None  # all cooling: waiting one gap would not help
        for i in ready:
            try:
                got = cache.add(_gap_key(urls[i]), 1, ttl) if ttl else True
            except Exception:
                return None
            if got:
                assignment = ProxyAssignment(index=i, url=urls[i], label=pool._label(urls[i]))
                pool.note_request_started(assignment)
                return assignment
        if time.monotonic() >= deadline:
            return None
        time.sleep(random.uniform(0.3, 0.8))


def mark_success(assignment: Optional[ProxyAssignment]) -> None:
    pool = get_pool()
    if pool is not None and assignment is not None:
        pool.mark_success(assignment)


__all__ = [
    "acquire_proxy",
    "get_pool",
    "load_amazon_us_proxy_urls",
    "load_us_proxy_urls",
    "mark_blocked",
    "mark_success",
    "proxies_configured",
    "proxies_disabled",
    "reserve_ready_proxy",
    "reset_pool_for_tests",
    "rotation_enabled",
    "wait_for_gap",
]
