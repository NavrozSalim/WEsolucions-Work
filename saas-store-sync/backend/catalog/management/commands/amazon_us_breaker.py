"""Show or clear the Amazon US pause switch (scrapers/amazon_us_breaker.py).

Usage (inside a worker or backend container; they share Redis):

  python manage.py amazon_us_breaker            # status
  python manage.py amazon_us_breaker --reset    # end the pause now, clear counters
"""
from django.core.management.base import BaseCommand

from scrapers import amazon_us_breaker as breaker


class Command(BaseCommand):
    help = "Show or clear the Amazon US scraping pause."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="End the pause now and clear the counters.")

    def handle(self, *args, **options):
        if options.get("reset"):
            breaker.reset()
            self.stdout.write(self.style.SUCCESS("Amazon US pause cleared; scraping resumes."))
        st = breaker.status()
        if not st["enabled"]:
            self.stdout.write("Pause switch: OFF (AMAZON_US_BREAKER=0)")
        elif not st["cache"]:
            self.stdout.write("Pause switch: no shared cache, so it is not active")
        elif st["paused_until"]:
            self.stdout.write(self.style.WARNING(f"Pause switch: PAUSED until {st['paused_until']}"))
        elif st["testing"]:
            wait = st["result_wait_sec"]
            countdown = f", waiting up to {wait}s for results" if wait is not None else ""
            self.stdout.write(
                f"Pause switch: TESTING (test pages left {st['test_pages_left']}, "
                f"failed {st['test_pages_failed']}{countdown})"
            )
        else:
            self.stdout.write(self.style.SUCCESS("Pause switch: running normally"))
        self.stdout.write(
            f"Last {st['settings']['window_min']} min: {st['window_ok']} OK, {st['window_refused']} refused"
        )
        self.stdout.write(f"Pauses in the last 24h: {st['pauses_last_24h']}")
        s = st["settings"]
        self.stdout.write(
            f"Settings: pause {s['pause_min']:g} min, needs {s['min_tries']} tries with "
            f"{s['block_ratio']:.0%} refused in {s['window_min']} min, {s['test_pages']} test pages"
        )
