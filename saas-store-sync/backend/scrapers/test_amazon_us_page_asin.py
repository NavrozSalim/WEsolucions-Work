"""Which product an Amazon US page really is: Amazon can open another one than the link asks for."""
from unittest import mock

from bs4 import BeautifulSoup
from django.test import SimpleTestCase

from scrapers import get_price_and_stock
from scrapers.amazon_us_scraper import AmazonHTTP, page_asin

OLD, NEW = "B0TEST0001", "B0TEST0002"
URL = f"https://www.amazon.com/dp/{OLD}"
PAGE = """<html><body><span id="productTitle">Guitar stand</span>
<div id="corePrice_feature_div"><span class="a-price"><span class="a-offscreen">$16.49</span></span></div>
<div id="availability"><span>%s</span></div>%s</body></html>"""
BUY_BOX = f'<form id="addToCart"><input type="hidden" name="ASIN" value="{NEW}"></form>'


class PageAsinTests(SimpleTestCase):
    def found(self, html, landed=URL):
        return page_asin(BeautifulSoup(html, "html.parser"), landed)

    def test_where_it_is_read(self):
        for html in (
            BUY_BOX,
            f'<form id="addToCart"><input name="items[0.base][asin]" value="{NEW.lower()}"></form>',
            f'<input id="ASIN" value="{NEW}">',
            f"<table><tr><th> ASIN </th><td> {NEW} </td></tr></table>",
            f'<li><span><span class="a-text-bold">ASIN &rlm; : &lrm; </span><span>{NEW}</span></span></li>',
            f'<div id="averageCustomerReviews" data-asin="{NEW}"></div>',
            f'<div id="title_feature_div" data-csa-c-asin="{NEW}"></div>',
            f'<script>var d = {{"parentAsin" : "B0TEST0009", "currentAsin" : "{NEW}"}};</script>',
        ):
            with self.subTest(html):
                self.assertEqual(self.found(html), NEW)

    def test_the_buy_box_counts_more_than_the_rest_of_the_page(self):
        other = f'<div id="averageCustomerReviews" data-asin="{OLD}"></div><div data-asin="B0TEST0003"></div>'
        self.assertEqual(self.found(other + BUY_BOX), NEW)
        self.assertEqual(self.found('<input id="ASIN" value=""><div data-asin="B0TEST0003"></div>'), OLD)   # the address
        self.assertEqual(self.found("<p>nothing</p>", "https://www.amazon.com/"), "")

    def read(self, html, landed=URL):
        answer = mock.Mock(status_code=200, text=html, url=landed)
        with mock.patch.object(AmazonHTTP, "_get_session", return_value=mock.Mock(get=mock.Mock(return_value=answer))), \
                mock.patch.object(AmazonHTTP, "_ensure_zip"), \
                mock.patch("scrapers.amazon_us_scraper._browser_fallback", side_effect=lambda url, session, result: result):
            return get_price_and_stock(URL, "USA", None)

    def test_it_comes_with_the_price_and_the_stock(self):
        got = self.read(PAGE % ("In Stock", BUY_BOX))
        self.assertEqual((got["price"], got["page_asin"], got.get("error_code")), (16.49, NEW, None))
        got = self.read(PAGE % ("In Stock", ""), landed=f"https://www.amazon.com/Stand/dp/{NEW}?th=1")
        self.assertEqual(got["page_asin"], NEW)
        self.assertEqual(self.read(PAGE % ("In Stock", ""))["page_asin"], OLD)
