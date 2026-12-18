"""Amazon US parser additions: extra product fields, shipping read, delivery-location check."""
import os
from unittest import mock

from bs4 import BeautifulSoup
from django.test import SimpleTestCase

from scrapers.amazon_us_scraper import AmazonHTTP, AmazonParser, _check_zip

URL = "https://www.amazon.com/dp/B0DPNQ3GX5"


def soup(html):
    return BeautifulSoup(html, "html.parser")


PRODUCT = """
<html><body>
<span id="productTitle">2-Pack XLR Cables</span>
<a id="bylineInfo">Visit the Hosa Store</a>
<span id="acrPopover" title="4.6 out of 5 stars"></span>
<span id="acrCustomerReviewText">1,234 ratings</span>
<div id="corePrice_feature_div"><span class="a-price"><span class="a-offscreen">$16.49</span></span>
  <span class="a-price a-text-price" data-a-strike="true"><span class="a-offscreen">$24.99</span></span></div>
<div id="availability"><span>In Stock</span></div>
<div id="mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE">FREE delivery <span class="a-text-bold">Tomorrow</span></div>
<div id="merchantInfoFeature_feature_div"><span class="offer-display-feature-text-message">Amazon.com</span></div>
<div id="feature-bullets"><ul><li><span class="a-list-item">Gold plated</span></li><li><span class="a-list-item">10 ft</span></li></ul></div>
<div id="wayfinding-breadcrumbs_feature_div"><ul><li><a>Musical Instruments</a></li><li><a>Cables</a></li></ul></div>
<img id="landingImage" src="https://img/main.jpg">
<table><tr><th>Best Sellers Rank</th><td>#1,234 in Musical Instruments (See Top 100) #5 in Cables</td></tr></table>
<span id="glow-ingress-line2">New York 10001</span>
</body></html>
"""


class DetailsTests(SimpleTestCase):
    def test_extra_fields_are_read(self):
        d = AmazonParser.extract_details(soup(PRODUCT), PRODUCT, URL)
        self.assertEqual(d["asin"], "B0DPNQ3GX5")
        self.assertEqual(d["brand"], "Hosa")
        self.assertEqual(d["rating"], 4.6)
        self.assertEqual(d["reviews_count"], 1234)
        self.assertEqual(d["list_price"], 24.99)
        self.assertEqual(d["availability"], "In Stock")
        self.assertEqual(d["sold_by"], "Amazon.com")
        self.assertEqual(d["delivery_days"], 1)
        self.assertEqual(d["shipping"], 0.0)
        self.assertTrue(d["has_buy_box"])
        self.assertEqual(d["bullets"], ["Gold plated", "10 ft"])
        self.assertEqual(d["categories"], ["Musical Instruments", "Cables"])
        self.assertEqual(d["images"], ["https://img/main.jpg"])
        self.assertEqual(d["best_sellers_rank"][0], {"rank": 1234, "category": "Musical Instruments"})
        self.assertEqual(d["page_location"], "New York 10001")

    def test_missing_fields_are_none_not_errors(self):
        d = AmazonParser.extract_details(soup("<html><span id='productTitle'>x</span></html>"), "", URL)
        self.assertIsNone(d["brand"])
        self.assertIsNone(d["rating"])
        self.assertIsNone(d["list_price"])
        self.assertEqual(d["images"], [])
        self.assertEqual(d["best_sellers_rank"], [])

    def test_gallery_json_gives_hires_images(self):
        html = "<html>'colorImages': { 'initial': [] }, x = [{\"hiRes\":\"https://a/1.jpg\"},{\"large\":\"https://a/2.jpg\"}]</html>"
        html = html.replace("'colorImages': { 'initial': [] }, x = ", "'colorImages' : ")
        from scrapers.amazon_us_scraper import _extract_images
        self.assertEqual(_extract_images(soup(html), html), ["https://a/1.jpg", "https://a/2.jpg"])


class ShippingTests(SimpleTestCase):
    def _page(self, attr):
        return soup(
            f'<div id="mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE">'
            f'<span data-csa-c-delivery-price="{attr}">$5.99 delivery <b>Friday</b></span></div>'
        )

    def test_unreadable_attribute_reads_the_visible_delivery_text(self):
        self.assertEqual(AmazonParser.extract_delivery_price(self._page("see details")), 5.99)

    def test_free_and_paid_attributes_are_unchanged(self):
        self.assertEqual(AmazonParser.extract_delivery_price(self._page("FREE")), 0.0)
        self.assertEqual(AmazonParser.extract_delivery_price(self._page("$4.50")), 4.5)

    def test_unreadable_attribute_with_no_text_is_still_free(self):
        s = soup('<div id="mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE">'
                 '<span data-csa-c-delivery-price="see details">Details</span></div>')
        self.assertEqual(AmazonParser.extract_delivery_price(s), 0.0)


class DeliveryLocationTests(SimpleTestCase):
    def test_other_location_clears_the_zip_flag_up_to_the_limit(self):
        s = soup('<span id="glow-ingress-line2">Pakistan</span>')
        state = {"amazon_http_zip_set": True}
        for expected_tries in (1, 2):
            state["amazon_http_zip_set"] = True
            self.assertEqual(_check_zip(s, state), "Pakistan")
            self.assertNotIn("amazon_http_zip_set", state)
            self.assertEqual(state["amazon_http_zip_tries"], expected_tries)
        state["amazon_http_zip_set"] = True
        _check_zip(s, state)
        self.assertIn("amazon_http_zip_set", state)  # limit reached: stop retrying

    def test_correct_or_missing_location_changes_nothing(self):
        state = {"amazon_http_zip_set": True}
        self.assertEqual(_check_zip(soup('<span id="glow-ingress-line2">New York 10001</span>'), state), "New York 10001")
        self.assertIsNone(_check_zip(soup("<html></html>"), state))
        self.assertIsNone(_check_zip(None, state))
        self.assertEqual(state, {"amazon_http_zip_set": True})


class FetchDetailsTests(SimpleTestCase):
    def _fetch(self, state=None):
        resp = mock.Mock(status_code=200, text=PRODUCT, url=URL)
        session = mock.Mock()
        session.get.return_value = resp
        with mock.patch.object(AmazonHTTP, "_get_session", return_value=session), \
             mock.patch.object(AmazonHTTP, "_ensure_zip"), \
             mock.patch("scrapers.amazon_us_proxies.wait_for_gap"):
            return AmazonHTTP.fetch(URL, state if state is not None else {})

    def test_details_are_off_by_default(self):
        with mock.patch.dict(os.environ, {"AMAZON_US_DETAILS": ""}):
            r = self._fetch()
        self.assertTrue(r.success)
        self.assertNotIn("details", r.to_legacy())
        self.assertEqual((r.price, r.stock), (16.49, 99))

    def test_details_appear_when_switched_on_and_price_stock_are_the_same(self):
        with mock.patch.dict(os.environ, {"AMAZON_US_DETAILS": "1"}):
            r = self._fetch()
        legacy = r.to_legacy()
        self.assertEqual((legacy["price"], legacy["stock"]), (16.49, 99))
        self.assertEqual(legacy["details"]["brand"], "Hosa")
        self.assertEqual(legacy["details"]["source"], "http")

    def test_wrong_location_on_a_page_resets_the_zip_for_the_next_product(self):
        wrong = PRODUCT.replace("New York 10001", "Pakistan")
        resp = mock.Mock(status_code=200, text=wrong, url=URL)
        session = mock.Mock()
        session.get.return_value = resp
        state = {"amazon_http_zip_set": True}
        with mock.patch.object(AmazonHTTP, "_get_session", return_value=session), \
             mock.patch.object(AmazonHTTP, "_ensure_zip"), \
             mock.patch("scrapers.amazon_us_proxies.wait_for_gap"):
            AmazonHTTP.fetch(URL, state)
        self.assertNotIn("amazon_http_zip_set", state)
