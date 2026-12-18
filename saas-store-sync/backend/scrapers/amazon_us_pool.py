"""
Scored proxy pool for Amazon US.

It is the shared sticky pool (``CostcoAuProxyPool``: one proxy per worker thread,
per-proxy request gap, cooldown after a block) with three additions. It is used
by Amazon US only; Costco AU, eBay and Amazon AU keep the plain pool.

* Every proxy remembers its last 50 results (1 = page loaded, 0 = refused).
* A new proxy is picked at random, weighted by score squared, so proxies that
  keep working get most of the traffic and new ones still get tried.
* Repeat refusals lengthen the cooldown: 5 min, then 10, 20 ... up to
  ``AMAZON_US_PROXY_MAX_COOLDOWN_SEC`` (default 2 h). One success resets it.

The public calls are unchanged (acquire / mark_blocked / mark_success /
wait_for_gap), so nothing that uses ``scrapers.amazon_us_proxies`` changes.
Proxy URLs and passwords never leave this module: ``stats()`` and the logs show
only ``host:port``.
"""
from __future__ import annotations

import logging
import os
import random
import threading
import time
from collections import deque
from typing import Dict, Iterable, List, Optional

from .costco_au_proxies import CostcoAuProxyPool, ProxyAssignment

logger = logging.getLogger("scrapers.amazon_us.pool")

WINDOW = 50


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def max_cooldown_sec() -> float:
    return max(10.0, _env_float("AMAZON_US_PROXY_MAX_COOLDOWN_SEC", 7200.0))


class ScoredProxyPool(CostcoAuProxyPool):
    def __init__(self, urls: Iterable[str], *, min_gap_sec: float = 0.0, name: str = "Amazon US") -> None:
        super().__init__(urls, min_gap_sec=min_gap_sec, name=name)
        self._results: Dict[int, deque] = {}
        self._strikes: Dict[int, int] = {}
        # Proxy each thread is rotating away from. The base class forgets it before
        # choosing, and a weighted pick could otherwise land on it again.
        self._rotating_from: Dict[int, int] = {}

    # -- scoring -----------------------------------------------------------

    def _score(self, idx: int) -> float:
        """Smoothed success rate; a proxy nobody has tried yet starts at 0.67."""
        results = self._results.get(idx, ())
        return (sum(results) + 2) / (len(results) + 3)

    def _record(self, idx: int, ok: bool) -> None:
        self._results.setdefault(idx, deque(maxlen=WINDOW)).append(1 if ok else 0)

    def acquire(self, *, force_rotate: bool = False, allow_cooling: bool = True):
        tid = threading.get_ident()
        if force_rotate and self.size > 1:
            with self._lock:
                current = self._sticky.get(tid)
                if current is not None:
                    self._rotating_from[tid] = current
        try:
            return super().acquire(force_rotate=force_rotate, allow_cooling=allow_cooling)
        finally:
            with self._lock:
                self._rotating_from.pop(tid, None)

    def _next_free_index(self, now, *, exclude=None, allow_cooling=True):
        # Called with self._lock held (from acquire).
        if exclude is None:
            exclude = self._rotating_from.get(threading.get_ident())
        choices = [
            i for i in range(len(self._urls))
            if i != exclude and self._cooldown_until.get(i, 0.0) <= now
        ]
        if not choices:
            return super()._next_free_index(now, exclude=exclude, allow_cooling=allow_cooling)
        weights = [self._score(i) ** 2 for i in choices]
        return random.choices(choices, weights=weights, k=1)[0]

    # -- results -----------------------------------------------------------

    def mark_blocked(self, assignment: ProxyAssignment, cooldown_sec: float = 300.0) -> None:
        """Cool a refused proxy down. The first refusal uses ``cooldown_sec``; repeats double it.

        A proxy that is already cooling keeps its deadline and gets no extra strike,
        so several retries on one refusal do not push it out for hours.
        """
        if assignment is None:
            return
        now = time.monotonic()
        with self._lock:
            self._record(assignment.index, False)
            if self._cooldown_until.get(assignment.index, 0.0) > now:
                return
            strikes = self._strikes.get(assignment.index, 0) + 1
            self._strikes[assignment.index] = strikes
            cooldown = min(max(0.0, float(cooldown_sec)) * 2 ** (strikes - 1), max_cooldown_sec())
            self._cooldown_until[assignment.index] = now + cooldown
            score = self._score(assignment.index)
        (logger.warning if cooldown >= 300.0 else logger.debug)(
            "%s proxy %d (%s) cooled down for %.0fs after block (strike %d, score %.2f)",
            self.name, assignment.index, assignment.label, cooldown, strikes, score,
        )

    def mark_success(self, assignment: ProxyAssignment) -> None:
        if assignment is None:
            return
        with self._lock:
            self._record(assignment.index, True)
            self._strikes.pop(assignment.index, None)
        super().mark_success(assignment)

    # -- diagnostics -------------------------------------------------------

    def stats(self) -> List[dict]:
        """One row per proxy, for logs and tests. ``host:port`` only, never credentials."""
        now = time.monotonic()
        with self._lock:
            return [
                {
                    "index": i,
                    "proxy": self._label(url),
                    "score": round(self._score(i), 2),
                    "recent_requests": len(self._results.get(i, ())),
                    "strikes": self._strikes.get(i, 0),
                    "cooling_for_s": max(0, round(self._cooldown_until.get(i, 0.0) - now)),
                }
                for i, url in enumerate(self._urls)
            ]


__all__ = ["ScoredProxyPool", "max_cooldown_sec"]
