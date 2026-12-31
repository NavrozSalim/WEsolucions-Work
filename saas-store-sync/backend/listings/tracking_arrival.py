"""The day a package arrives, or was delivered, from what the vendor's page said.

The laptop sends the shop's own words: "Arriving Monday" (Amazon, also before the order ships), "Arrives by Mon, Jan 4
8:00pm" (eBay), "Estimated delivery Tue, Jan 5 - Fri, Jan 8", "Delivered December 30"; several with " | " between. Which
date "Monday" is, is worked out here from the store's own day at the time the page was read: the clock of a laptop can be
on another country's time.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

_MONTHS = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')
_WEEKDAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
_WORDS = {'today': 0, 'tonight': 0, 'tomorrow': 1, 'overnight': 1, 'yesterday': -1}
_DATE_RE = re.compile(rf"\b({'|'.join(_MONTHS)})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(20\d\d)\b)?"
                      r"(?:\s*(?:[-\u2013\u2014]|to|and)\s*(\d{1,2})\b(?!\s*(?::|[ap]\.?m)))?", re.I)    # "Jan 5 - 8"
_WORD_RE = re.compile(rf"\b({'|'.join(_WORDS)})\b", re.I)
_WEEKDAY_RE = re.compile(r"\b(mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\b", re.I)
MAX_RANGE = timedelta(days=60)
OLDEST_READ = timedelta(days=2)


def _dated(month: str, day: str, year: str | None, today: date) -> date | None:
    """The page gives no year: the date closest to today."""
    found = []
    for y in ([int(year)] if year else (today.year - 1, today.year, today.year + 1)):
        try:
            found.append(date(y, _MONTHS.index(month[:3].lower()) + 1, int(day)))
        except ValueError:
            pass
    return min(found, key=lambda d: abs(d - today), default=None)


def _days(words: str, today: date, done: bool) -> list[date]:
    dates = []
    for month, day, year, end in _DATE_RE.findall(words):
        dates += [_dated(month, day, year, today)] + ([_dated(month, end, year, today)] if end else [])
    if any(dates):
        return [d for d in dates if d]
    dates = [today + timedelta(days=_WORDS[w.lower()]) for w in _WORD_RE.findall(words)]
    if dates:
        return dates
    for name in _WEEKDAY_RE.findall(words):
        ahead = (_WEEKDAYS.index(name[:3].lower()) - today.weekday()) % 7
        if done and ahead:
            ahead -= 7
        day = today + timedelta(days=ahead)
        dates.append(day + timedelta(days=7) if dates and day < dates[0] else day)     # "Friday - Monday"
    return dates


def parse_arrival(said: str, today: date) -> dict | None:
    """{'text', 'first', 'last', 'delivered'} (dates as 2027-01-04), None when nothing is said. A delivery comes first."""
    found = []
    for words in str(said or '').split('|'):
        words = ' '.join(words.split())
        done = words.lower().startswith('delivered')
        days = _days(words, today, done)
        if not days:
            continue
        first, last = days[0], max(days)
        if not first <= last <= first + MAX_RANGE:
            last = first
        done = done and first <= today      # "Delivered" as the last step, with the day it is expected
        found.append({'text': words[:200], 'first': first.isoformat(), 'last': (first if done else last).isoformat(),
                      'delivered': done})
    return next((a for a in found if a['delivered']), found[0] if found else None)


def _read_at(value, now: datetime) -> datetime:
    """When the laptop read the page; now when it does not say, or says something that cannot be."""
    try:
        at = datetime.fromisoformat(str(value or ''))
    except ValueError:
        return now
    return at if at.tzinfo and now - OLDEST_READ < at <= now else now


def read_arrival(store, row) -> dict | None:
    """What to save for one result row of the laptop."""
    from django.utils import timezone

    from .order_file_import import store_today

    at = _read_at(row.get('read_at'), timezone.now())
    arrival = parse_arrival(row.get('arrival'), store_today(store, at))
    if arrival is None:
        return None
    return {**arrival, 'read_at': at.isoformat(), 'vendor_order_number': str(row.get('vendor_order_number') or '')[:255]}


def arrival_payload(saved, store) -> dict | None:
    """For the Orders page. ``passed``: the day is over in the store's own time and it was not delivered when last read."""
    from .order_file_import import store_today

    if not saved:
        return None
    return {**{k: saved.get(k) for k in ('text', 'first', 'last', 'delivered', 'read_at')},
            'passed': not saved.get('delivered') and str(saved.get('last') or '') < store_today(store).isoformat()}
