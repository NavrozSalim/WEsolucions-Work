"""Browse eBay the way a person does, so its bot check has less reason to stop us.

Chrome (eBay US, and eBay AU when it runs Chrome): move the mouse, scroll down
the item page, drift the mouse, scroll back up a little, then read the price.
Plain requests (eBay AU through the proxies, which cannot scroll): open the
eBay home page once per HTTP client, as a visitor arriving from Google does,
and pause before the first item.

Off by default. One switch per site:

  EBAY_US_HUMAN_BROWSE / EBAY_AU_HUMAN_BROWSE
      0 off (default) | 1 on | 0.5 on for half the pages, to compare
  EBAY_HUMAN_BROWSE_MAX_SEC
      longest a Chrome visit may take (default 6)

Every step is best effort: a failure here never fails the scrape.
"""
from __future__ import annotations

import logging
import os
import random
import time

logger = logging.getLogger("scrapers.ebay_human")

_ON = ("1", "true", "yes", "on")
_OFF = ("", "0", "false", "no", "off")

# Set on a curl client once it has opened the home page.
_WARMED_MARK = "_ebay_human_warmed"
_HOME_REFERRER = "https://www.google.com/"


def share(is_au: bool) -> float:
    """Share of pages (0 to 1) that browse like a person, from the site's switch."""
    name = "EBAY_AU_HUMAN_BROWSE" if is_au else "EBAY_US_HUMAN_BROWSE"
    raw = (os.environ.get(name) or "").strip().lower()
    if raw in _OFF:
        return 0.0
    if raw in _ON:
        return 1.0
    try:
        return max(0.0, min(1.0, float(raw)))
    except ValueError:
        return 0.0


def enabled(is_au: bool) -> bool:
    """Decide for one page: always when the switch is 1, by chance when it is a share."""
    s = share(is_au)
    if s <= 0.0:
        return False
    return s >= 1.0 or random.random() < s


def max_seconds() -> float:
    try:
        return max(1.0, float((os.environ.get("EBAY_HUMAN_BROWSE_MAX_SEC") or "6").strip()))
    except ValueError:
        return 6.0


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _viewport(driver) -> tuple[int, int]:
    try:
        width = int(driver.execute_script("return window.innerWidth") or 0)
        height = int(driver.execute_script("return window.innerHeight") or 0)
    except Exception:
        width = height = 0
    return (width if width >= 300 else 1200, height if height >= 300 else 800)


def _move_mouse(driver, x: int, y: int) -> None:
    """Move the pointer to a spot in the window over a fraction of a second."""
    from selenium.webdriver.common.action_chains import ActionChains

    chain = ActionChains(driver, duration=random.randint(120, 380))
    chain.w3c_actions.pointer_action.move_to_location(int(x), int(y))
    chain.perform()


def _scroll(driver, x: int, y: int, dy: int) -> None:
    """Turn the mouse wheel with the pointer at (x, y); fall back to a script scroll."""
    try:
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.actions.wheel_input import ScrollOrigin

        origin = ScrollOrigin.from_viewport(int(x), int(y))
        ActionChains(driver).scroll_from_origin(origin, 0, int(dy)).perform()
    except Exception:
        driver.execute_script("window.scrollBy(0, arguments[0]);", int(dy))


def nudge(driver) -> None:
    """One small mouse move, for the seconds a challenge page is open."""
    try:
        width, height = _viewport(driver)
        _move_mouse(
            driver,
            random.randint(width // 5, width * 4 // 5),
            random.randint(height // 5, height * 4 // 5),
        )
    except Exception:
        pass


def browse(driver, *, budget: float | None = None) -> bool:
    """Read the page like a person. True when it ran, False when Chrome refused it."""
    limit = max_seconds() if budget is None else budget
    start = time.monotonic()

    def left() -> float:
        return limit - (time.monotonic() - start)

    try:
        width, height = _viewport(driver)
        x = random.randint(width // 4, width * 3 // 4)
        y = random.randint(height // 5, height // 2)
        _move_mouse(driver, x, y)
        for _ in range(random.randint(2, 4)):
            if left() <= 1.0:
                break
            time.sleep(random.uniform(0.35, 0.9))
            _scroll(driver, x, y, random.randint(220, 620))
            if random.random() < 0.6:
                x = _clamp(x + random.randint(-140, 140), 20, width - 20)
                y = _clamp(y + random.randint(-90, 90), 20, height - 20)
                _move_mouse(driver, x, y)
        if left() > 1.0:
            time.sleep(random.uniform(0.3, 0.7))
            _scroll(driver, x, y, -random.randint(150, 400))
        return True
    except Exception as exc:
        logger.debug("eBay human browse stopped: %s", exc)
        return False


def warm_http_client(client, headers: dict, origin: str) -> bool:
    """Open the eBay home page once through this client, then wait as a reader would.

    The client keeps the cookies eBay hands out, and the item request that
    follows carries them, with the home page as its referrer. True when it ran.
    """
    if client is None or getattr(client, _WARMED_MARK, False) is True:
        return False
    try:
        setattr(client, _WARMED_MARK, True)
    except Exception:
        return False
    nav = dict(headers or {})
    nav["Referer"] = _HOME_REFERRER
    try:
        resp = client.get(
            origin,
            headers=nav,
            timeout=15,
            allow_redirects=True,
            impersonate="chrome131",
        )
        logger.info("eBay home page warm-up %s: HTTP %s", origin, getattr(resp, "status_code", None))
    except Exception as exc:
        logger.info("eBay home page warm-up %s failed: %s", origin, exc)
        return False
    time.sleep(random.uniform(0.8, 2.2))
    return True
