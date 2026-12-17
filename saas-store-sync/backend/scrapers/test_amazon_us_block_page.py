"""Amazon US: the "Continue shopping" check page counts as a block, and pages
without a product title are saved for a look later."""
import unittest
from unittest import mock

from scrapers.amazon_us_scraper import AmazonHTTP, AmazonScraper
from scrapers.core import detect_block, should_retry_failure

URL = "https://www.amazon.com/dp/B0DPNQ3GX5"

CONTINUE_SHOPPING_HTML = """
<html><head><title>Amazon.com</title></head><body>
<div class="a-container">
  <h4>Click the button below to continue shopping</h4>
  <form action="/"><button type="submit">Continue shopping</button></form>
</div>
""" + ("<!-- padding -->" * 40) + "</body></html>"

# Dec 2026: full Amazon layout (menu, "Deliver to"), no <title>, curly quotes.
FULL_LAYOUT_CHECK_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'/></head><body>"
    "<a href='#'>Skip to Main content</a><div id='nav-belt'>Deliver to New York 10001</div>"
    + ("<option>Department</option>" * 200)
    + "<div class='a-section'><p>To continue, please click the “Continue shopping” button below.</p>"
    "<button>Continue shopping</button></div><div>Conditions of Use Privacy Notice</div></body></html>"
)

NO_TITLE_HTML ="<html><body>" + ("<div>other page</div>" * 40) + "</body></html>"

PRODUCT_HTML = (
    "<html><body><span id='productTitle'>2-Pack XLR Cables</span>"
    "<div>Continue shopping</div>" + ("<p>x</p>" * 100) + "</body></html>"
)


def _http_fetch(html):
    resp = mock.Mock(status_code=200, text=html)
    session = mock.Mock()
    session.get.return_value = resp
    with mock.patch.object(AmazonHTTP, "_get_session", return_value=session), \
            mock.patch.object(AmazonHTTP, "_ensure_zip"), \
            mock.patch("scrapers.amazon_us_proxies.wait_for_gap"), \
            mock.patch("scrapers.amazon_us_scraper.save_debug_html") as save:
        result = AmazonHTTP.fetch(URL, {})
    return result, save


class ContinueShoppingPageTests(unittest.TestCase):
    def test_detect_block_flags_continue_shopping_page(self):
        self.assertEqual(detect_block(CONTINUE_SHOPPING_HTML), (True, "blocked"))

    def test_full_layout_check_page_is_blocked_and_retried(self):
        self.assertEqual(detect_block(FULL_LAYOUT_CHECK_HTML), (True, "blocked"))
        result, save = _http_fetch(FULL_LAYOUT_CHECK_HTML)
        self.assertTrue(result.error_code.startswith("blocked"))
        self.assertTrue(should_retry_failure(result.error_code))
        save.assert_not_called()

    def test_plain_continue_shopping_text_on_product_page_is_not_a_block(self):
        self.assertEqual(detect_block(PRODUCT_HTML), (False, ""))

    def test_http_fetch_reports_blocked_so_it_retries_on_another_proxy(self):
        result, save = _http_fetch(CONTINUE_SHOPPING_HTML)
        self.assertFalse(result.success)
        self.assertTrue(result.error_code.startswith("blocked"))
        self.assertTrue(should_retry_failure(result.error_code))
        save.assert_not_called()


class NotProductPageDebugTests(unittest.TestCase):
    def test_http_fetch_saves_page_without_title(self):
        result, save = _http_fetch(NO_TITLE_HTML)
        self.assertEqual(result.error_code, "not_product_page")
        save.assert_called_once_with(NO_TITLE_HTML, "amazon_us", URL, "not_product_page")

    def test_selenium_parse_saves_page_without_title(self):
        from bs4 import BeautifulSoup

        with mock.patch("scrapers.amazon_us_scraper.save_debug_html") as save:
            result = AmazonScraper._parse_product_page(
                BeautifulSoup(NO_TITLE_HTML, "html.parser"), URL, NO_TITLE_HTML,
            )
        self.assertEqual(result.error_code, "not_product_page")
        save.assert_called_once_with(NO_TITLE_HTML, "amazon_us", URL, "not_product_page")


if __name__ == "__main__":
    unittest.main()
