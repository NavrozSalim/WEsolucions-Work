"""Fetch Amazon US product pages once each, over HTTP only, and say what came back.

Usage (inside the US worker container):

  python manage.py amazon_us_diagnose
  python manage.py amazon_us_diagnose --url https://www.amazon.com/dp/B0DPNQ3GX5 --url https://www.amazon.com/dp/B00FLYWNYQ

For each product it prints: HTTP status, which kind of page came back, why the
shopping-prompt test said yes or no, and, only when a real product page came
back, the price, stock and delivery location the scraper reads.

It sends one request per product through the normal proxy session (with the
usual gap between requests), at most 6 products. It never clicks anything,
never starts Chrome, never saves cookies and never prints page HTML. It does
not touch any listing and does not feed the pause switch counters.

It will not run while the pause switch is paused or testing: those requests are
exactly what the switch is holding back. Wait for "running normally".
"""
from __future__ import annotations

import requests
from bs4 import BeautifulSoup
from django.core.management.base import BaseCommand, CommandError

from scrapers import amazon_us_breaker
from scrapers import amazon_us_diagnostics as diag
from scrapers.amazon_us_proxies import proxies_configured, wait_for_gap
from scrapers.amazon_us_scraper import FETCH_TIMEOUT, _SESSION_PROXY_KEY, AmazonHTTP, AmazonParser

DEFAULT_URLS = (
    "https://www.amazon.com/dp/B0DPNQ3GX5",
    "https://www.amazon.com/dp/B00FLYWNYQ",
    "https://www.amazon.com/dp/B0BKT3MP7F",
    "https://www.amazon.com/dp/B015G03DFW",
)


class Command(BaseCommand):
    help = "Fetch Amazon US pages once over HTTP and explain how each page is classified. No clicking, no Chrome."

    def add_arguments(self, parser):
        parser.add_argument("--url", action="append", default=[], help="Product URL (repeat for several; max 6).")

    def handle(self, *args, **options):
        urls = options["url"] or list(DEFAULT_URLS)
        if len(urls) > 6:
            raise CommandError("At most 6 products per run.")
        for u in urls:
            if not u.startswith("https://www.amazon.com/"):
                raise CommandError(f"Only https://www.amazon.com/ product URLs: {u}")

        st = amazon_us_breaker.status()
        if st["paused_until"] or st["testing"]:
            raise CommandError(
                "The Amazon US pause switch is "
                + (f"paused until {st['paused_until']}" if st["paused_until"] else "testing")
                + ". Not sending requests now. Run `manage.py amazon_us_breaker` and try again when it is running normally."
            )
        self.stdout.write(f"Proxies on: {proxies_configured()} (HTTP only; Chrome is not used here)\n")
        state: dict = {}
        try:
            for i, url in enumerate(urls, 1):
                self._one(i, len(urls), url, state)
        finally:
            http = state.pop("amazon_http_session", None)
            if http is not None:
                http.close()

    def _one(self, n: int, total: int, url: str, state: dict) -> None:
        out = self.stdout.write
        out(f"[{n}/{total}] {url.split('?')[0]}")
        s = AmazonHTTP._get_session(state, rotate=n > 1)
        AmazonHTTP._ensure_zip(s, url, state)
        wait_for_gap(state.get(_SESSION_PROXY_KEY))
        try:
            resp = s.get(url, timeout=FETCH_TIMEOUT, allow_redirects=True)
        except requests.RequestException as exc:
            out(self.style.ERROR(f"    request failed: {type(exc).__name__}"))
            return
        d = diag.describe_page(resp.text, resp.url, resp.status_code, url)
        out(f"    status {d['status']} | {d['bytes']} bytes | final {d['final_host']}{d['final_path']}")
        out(f"    kind of page: {d['verdict']} | title tag: {d['title_tag']} | product title: {d['product_title']}")
        out(f"    detect_block: {d['detect_block']} | counts as ordinary shopping prompt: {d['is_shopping_prompt']}")
        if d["continue_buttons"]:
            out(f"    'Continue shopping' buttons: {[(b['disabled'], b['form_action_path']) for b in d['continue_buttons']]} "
                "(disabled?, form action path)")
        out(f"    block words in visible text: {d['block_words_visible'] or '-'}")
        out(f"    block words only in scripts/markup: {d['block_words_markup_only'] or '-'}")
        if d["why_not_shopping_prompt"]:
            out(f"    why not a shopping prompt: {'; '.join(d['why_not_shopping_prompt'])}")
        if d["product_title"]:
            soup = BeautifulSoup(resp.text, "lxml")
            price = AmazonParser.extract_price(soup, resp.text)
            final = AmazonParser.apply_delivery_shipping(soup, price) if price is not None else None
            loc = soup.select_one("#glow-ingress-line2")
            ship = loc.get_text(" ", strip=True) if loc else "-"
            out(self.style.SUCCESS(
                f"    PRODUCT PAGE: item price {price} | final price (with paid shipping) {final} | "
                f"stock {AmazonParser.extract_stock(soup)} | delivery days {AmazonParser.extract_delivery_days(soup)} | "
                f"deliver-to '{ship[:40]}' | ASIN match {d['asin_requested'] == d['asin_final'] or not d['asin_final']}"
            ))
        out("")
