"""Explain why an Amazon US page was classified the way it was. Read-only.

``describe_page`` returns a small dict of facts: sizes, final path (no query),
which block words appear in the *visible text* and which only in scripts or
markup, whether a "Continue shopping" sentence and button exist, and why the
shopping-prompt test said no. It never returns page HTML, cookies, headers or
proxy details, so the result is safe to log.

It makes no decisions about clicking anything: the labels are for people.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from .core import (
    _AMAZON_SHOPPING_PROMPTS,
    _BLOCK_INDICATORS,
    _HUMAN_VERIFICATION_MARKERS,
    detect_block,
    is_amazon_shopping_prompt,
)

logger = logging.getLogger("scrapers.amazon_us.diagnostics")

_ASIN = re.compile(r"/(?:dp|gp/product)/([A-Z0-9]{10})", re.I)
_ODD_PATH = ("checkpoint", "captcha", "challenge", "/ap/", "verify")
_LOG_GAP_SEC = 10.0
_last_log = 0.0


def _safe_path(url: str) -> tuple[str, str]:
    """``(host, path)`` with no query string, fragment or credentials."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return "", ""
    return (parts.hostname or ""), (parts.path or "")[:80]


def asin_of(url: str) -> str:
    m = _ASIN.search(url or "")
    return m.group(1).upper() if m else ""


def _visible_text(soup: BeautifulSoup) -> str:
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ")).lower()


def describe_page(html: str, final_url: str = "", status: int | None = None, requested_url: str = "") -> dict:
    html = html or ""
    lower = html.lower()
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        soup = BeautifulSoup(html, "html.parser")

    product_title = bool(soup.select_one("#productTitle, #title"))
    title_tag = bool(soup.title and (soup.title.string or "").strip())

    # Buttons first (they need the tree), then the visible text (which strips scripts).
    buttons = []
    for el in soup.select("button, input[type=submit], input[type=button]"):
        label = " ".join((el.get_text(" ") or el.get("value") or "").split()).lower()
        if "continue shopping" in label:
            form = el.find_parent("form")
            action = urlsplit(form.get("action", "")).path[:60] if form is not None else ""
            buttons.append({
                "disabled": el.has_attr("disabled") or el.get("aria-disabled") == "true",
                "form_action_path": action,
            })
    text = _visible_text(soup)

    in_text = [w for w in _BLOCK_INDICATORS if w in text]
    in_markup_only = [w for w in _BLOCK_INDICATORS if w in lower and w not in in_text]
    prompts = [p for p in _AMAZON_SHOPPING_PROMPTS if p in text]
    human = [m for m in _HUMAN_VERIFICATION_MARKERS if m in text]

    final_host, final_path = _safe_path(final_url)
    odd_path = [m for m in _ODD_PATH if m in final_path.lower()]
    shopping_url = (
        bool(final_host) and urlsplit(final_url).scheme == "https"
        and final_host in ("amazon.com", "www.amazon.com") and not odd_path
    )
    want = asin_of(requested_url)
    got = asin_of(final_url)

    why_not_prompt: list[str] = []
    if "continue shopping" not in lower:
        why_not_prompt.append("no 'continue shopping' text")
    if not any(p in lower for p in _AMAZON_SHOPPING_PROMPTS):
        why_not_prompt.append("no known prompt sentence")
    for w in _BLOCK_INDICATORS:
        if w in lower:
            where = "visible text" if w in in_text else "scripts/markup only"
            why_not_prompt.append(f"block word '{w}' present ({where})")
    for m in human:
        why_not_prompt.append(f"human-verification wording '{m}' present")
    if not shopping_url:
        why_not_prompt.append(f"final url is not an ordinary amazon.com page (host={final_host or '-'}, flags={odd_path or '-'})")

    # A button whose form posts to a captcha/validation endpoint is the bot check itself.
    check_form = [b["form_action_path"] for b in buttons
                  if any(k in b["form_action_path"].lower() for k in ("captcha", "validate", "errors_page"))]
    if check_form:
        why_not_prompt.append(f"button posts to a verification endpoint ({check_form[0]})")

    blocked, reason = detect_block(html)
    if product_title:
        verdict = "product_page"
    elif check_form or human or any(w in in_text for w in ("captcha", "recaptcha", "robot check", "enter the characters you see",
                                              "type the characters", "verify you are human")):
        verdict = "human_verification"
    elif prompts and buttons:
        verdict = "shopping_prompt_page"
    elif in_text:
        verdict = "block_page"
    else:
        verdict = "unknown_page"

    return {
        "status": status,
        "bytes": len(html),
        "final_host": final_host,
        "final_path": final_path,
        "asin_requested": want,
        "asin_final": got,
        "title_tag": title_tag,
        "product_title": product_title,
        "detect_block": (blocked, reason),
        "is_shopping_prompt": is_amazon_shopping_prompt(html),
        "prompt_sentences": len(prompts),
        "continue_buttons": buttons,
        "block_words_visible": in_text,
        "block_words_markup_only": in_markup_only,
        "human_verification_wording": human,
        "why_not_shopping_prompt": why_not_prompt,
        "verdict": verdict,
    }


def log_classification(html: str, final_url: str, status: int | None, requested_url: str, code: str, *, force=False) -> None:
    """One log line saying why this page got ``code``. Sampled so a block storm stays readable."""
    global _last_log
    now = time.monotonic()
    if not force and now - _last_log < _LOG_GAP_SEC:
        return
    _last_log = now
    try:
        d = describe_page(html, final_url, status, requested_url)
        logger.info(
            "Amazon US page check code=%s asin=%s status=%s bytes=%s final=%s%s asin_match=%s verdict=%s "
            "title_tag=%s product_title=%s detect_block=%s shopping_prompt=%s buttons=%s "
            "words_visible=%s words_markup_only=%s why_not_prompt=%s",
            code, d["asin_requested"] or "-", d["status"], d["bytes"], d["final_host"], d["final_path"],
            (not d["asin_requested"] or not d["asin_final"] or d["asin_requested"] == d["asin_final"]),
            d["verdict"], d["title_tag"], d["product_title"], d["detect_block"], d["is_shopping_prompt"],
            [(b["disabled"], b["form_action_path"]) for b in d["continue_buttons"]],
            d["block_words_visible"], d["block_words_markup_only"], d["why_not_shopping_prompt"],
        )
    except Exception:  # diagnostics must never break a scrape
        logger.debug("Amazon US page check failed", exc_info=True)
