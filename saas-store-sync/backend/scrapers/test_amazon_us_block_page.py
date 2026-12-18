"""Amazon US: the "Continue shopping" check page counts as a block, and pages
without a product title are saved for a look later."""
import unittest
from unittest import mock

from scrapers.amazon_us_scraper import AmazonDriver, AmazonHTTP, AmazonScraper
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


def _http_fetch(html, response_url=URL):
    resp = mock.Mock(status_code=200, text=html, url=response_url)
    session = mock.Mock()
    session.get.return_value = resp
    with mock.patch.object(AmazonHTTP, "_get_session", return_value=session), \
            mock.patch.object(AmazonHTTP, "_ensure_zip"), \
            mock.patch("scrapers.amazon_us_proxies.wait_for_gap"), \
            mock.patch("scrapers.core.save_debug_html"), \
            mock.patch("scrapers.amazon_us_scraper.save_debug_html") as save:
        result = AmazonHTTP.fetch(URL, {})
    return result, save


class ContinueShoppingPageTests(unittest.TestCase):
    def test_detect_block_flags_continue_shopping_page(self):
        self.assertEqual(detect_block(CONTINUE_SHOPPING_HTML), (True, "blocked"))

    def test_full_layout_check_page_is_blocked_and_retried(self):
        self.assertEqual(detect_block(FULL_LAYOUT_CHECK_HTML), (True, "blocked"))
        result, save = _http_fetch(FULL_LAYOUT_CHECK_HTML)
        self.assertEqual(result.error_code, "blocked_shopping_prompt")
        self.assertTrue(should_retry_failure(result.error_code))
        save.assert_not_called()

    def test_plain_continue_shopping_text_on_product_page_is_not_a_block(self):
        self.assertEqual(detect_block(PRODUCT_HTML), (False, ""))

    def test_http_distinguishes_plain_shopping_prompt(self):
        result, save = _http_fetch(CONTINUE_SHOPPING_HTML)
        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "blocked_shopping_prompt")
        self.assertTrue(should_retry_failure(result.error_code))
        save.assert_not_called()

    def test_http_does_not_offer_browser_recovery_for_verification_or_denial(self):
        for extra, url in (
            ("I am human", URL), ("Check the box to continue.", URL), ("Access denied", URL),
            ("CAPTCHA", URL), ("", "https://www.amazon.com/checkpoint/continue"),
            ("", "https://example.org/"),
        ):
            with self.subTest(extra=extra, url=url):
                result, _ = _http_fetch(FULL_LAYOUT_CHECK_HTML + extra, url)
                self.assertIn(result.error_code, ("blocked_blocked", "blocked_captcha"))


class ContinueShoppingBrowserTests(unittest.TestCase):
    def _browser(self, html=CONTINUE_SHOPPING_HTML):
        driver = mock.Mock(current_url=URL, page_source=html)
        button = mock.Mock(text="Continue shopping")
        driver.find_elements.side_effect = [[], [button], [mock.Mock()]]
        driver.execute_script.return_value = "https://www.amazon.com/"
        button.click.side_effect = lambda: setattr(driver, "page_source", PRODUCT_HTML)
        return driver, button

    def test_both_prompts_click_once_and_read_the_product(self):
        for html in (CONTINUE_SHOPPING_HTML, FULL_LAYOUT_CHECK_HTML):
            with self.subTest(layout=html[:30]):
                driver, button = self._browser(html)
                self.assertEqual(AmazonDriver.us_navigation_html(driver, URL), PRODUCT_HTML)
                button.click.assert_called_once()
                driver.get.assert_not_called()

    def test_normal_product_and_verification_pages_are_left_alone(self):
        for html in (PRODUCT_HTML, CONTINUE_SHOPPING_HTML + "Robot Check",
                     CONTINUE_SHOPPING_HTML + "Access denied", CONTINUE_SHOPPING_HTML + "captcha"):
            driver, button = self._browser(html)
            self.assertEqual(AmazonDriver.us_navigation_html(driver, URL), html)
            button.click.assert_not_called()

    def test_does_not_click_on_an_existing_product(self):
        driver, button = self._browser()
        driver.find_elements.side_effect = [[mock.Mock()]]
        AmazonDriver.us_navigation_html(driver, URL)
        button.click.assert_not_called()

    def test_hidden_disabled_unrelated_or_external_buttons_are_skipped(self):
        for case in ("hidden", "disabled", "aria-disabled", "different", "external", "offsite",
                     "checkpoint", "verification-form"):
            with self.subTest(case=case):
                driver, button = self._browser()
                button.is_displayed.return_value = case != "hidden"
                button.is_enabled.return_value = case != "disabled"
                if case == "aria-disabled":
                    button.get_attribute.return_value = "true"
                if case == "checkpoint":
                    driver.current_url = "https://www.amazon.com/checkpoint/continue"
                if case == "verification-form":
                    driver.execute_script.return_value = "https://www.amazon.com/errors/validateCaptcha"
                if case == "different":
                    button.text = "Continue shopping elsewhere"
                if case == "external":
                    driver.execute_script.return_value = "https://example.org/"
                if case == "offsite":
                    driver.current_url = "https://www.amazon.com.example.org/"
                self.assertEqual(AmazonDriver.us_navigation_html(driver, URL), CONTINUE_SHOPPING_HTML)
                button.click.assert_not_called()

    def test_wrong_product_is_not_used(self):
        driver, button = self._browser()
        driver.current_url = "https://www.amazon.com/dp/B000000002"
        self.assertEqual(AmazonDriver.us_navigation_html(driver, URL), CONTINUE_SHOPPING_HTML)
        button.click.assert_called_once()

    def test_timeout_keeps_original_block_without_clicking_again(self):
        from selenium.common.exceptions import TimeoutException

        driver, button = self._browser()
        with mock.patch("selenium.webdriver.support.ui.WebDriverWait.until", side_effect=TimeoutException):
            self.assertEqual(AmazonDriver.us_navigation_html(driver, URL), CONTINUE_SHOPPING_HTML)
        button.click.assert_called_once()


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
