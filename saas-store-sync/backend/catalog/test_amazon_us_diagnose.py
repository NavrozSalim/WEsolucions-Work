"""amazon_us_diagnose: read-only, and it will not send requests while the pause switch holds them back."""
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

STATUS = {"paused_until": None, "testing": False}
PROMPT = ('<html><head><title>Amazon.com</title></head><body><p>To continue, please click the '
          '\u201cContinue shopping\u201d button below.</p><button>Continue shopping</button></body></html>')


class Resp:
    def __init__(self, text, url="https://www.amazon.com/dp/B0DPNQ3GX5", status_code=200):
        self.text, self.url, self.status_code = text, url, status_code


class DiagnoseCommandTests(SimpleTestCase):
    def test_refuses_while_paused_or_testing(self):
        for st in ({"paused_until": "12:13 UTC", "testing": False}, {"paused_until": None, "testing": True}):
            with mock.patch("scrapers.amazon_us_breaker.status", return_value={**STATUS, **st}), \
                 mock.patch("curl_cffi.requests.Session.get") as get:
                with self.assertRaises(CommandError):
                    call_command("amazon_us_diagnose", stdout=StringIO())
                get.assert_not_called()

    def test_rejects_other_hosts_and_too_many_products(self):
        with self.assertRaises(CommandError):
            call_command("amazon_us_diagnose", url=["https://example.org/dp/B0DPNQ3GX5"])
        with self.assertRaises(CommandError):
            call_command("amazon_us_diagnose", url=["https://www.amazon.com/dp/B0DPNQ3GX5"] * 7)

    @mock.patch("scrapers.amazon_us_proxies.proxies_configured", return_value=False)
    @mock.patch("scrapers.amazon_us_scraper.AmazonHTTP._ensure_zip")
    @mock.patch("scrapers.amazon_us_proxies.acquire_proxy", return_value=None)
    def test_reports_one_request_per_product_and_no_page_text(self, _acq, _zip, _px):
        out = StringIO()
        with mock.patch("scrapers.amazon_us_breaker.status", return_value=STATUS), \
             mock.patch("curl_cffi.requests.Session.get", return_value=Resp(PROMPT)) as get:
            call_command("amazon_us_diagnose", url=["https://www.amazon.com/dp/B0DPNQ3GX5"], stdout=out)
        self.assertEqual(get.call_count, 1)
        text = out.getvalue()
        self.assertIn("shopping_prompt_page", text)
        self.assertIn("counts as ordinary shopping prompt: True", text)
        self.assertNotIn("button below", text)
