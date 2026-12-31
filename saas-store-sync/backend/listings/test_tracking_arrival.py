"""The arrival day of a package, worked out from the words on the vendor's page."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from listings.tracking_arrival import parse_arrival, read_arrival

THURSDAY = date(2026, 12, 31)


class ParseArrivalTests(SimpleTestCase):
    def test_the_words_of_the_shops(self):
        for said, first, last, delivered in (
            ('Arriving Monday', '2027-01-04', '2027-01-04', False),                         # Amazon
            ('Arrives by Mon, Jan 4 8:00pm', '2027-01-04', '2027-01-04', False),            # eBay
            ('Arriving today 2 PM - 6 PM', '2026-12-31', '2026-12-31', False),
            ('Arriving tomorrow by 10 PM', '2027-01-01', '2027-01-01', False),
            ('Arriving Thursday', '2026-12-31', '2026-12-31', False),
            ('Arriving Friday - Monday', '2027-01-01', '2027-01-04', False),
            ('Arriving tomorrow, January 1', '2027-01-01', '2027-01-01', False),
            ('Arriving January 5 - January 8', '2027-01-05', '2027-01-08', False),
            ('Arriving Jan 5 - 8', '2027-01-05', '2027-01-08', False),
            ('Arriving Jan 5, 4 PM - 8 PM', '2027-01-05', '2027-01-05', False),
            ('Estimated delivery Tue, Dec 29 - Fri, Jan 8', '2026-12-29', '2027-01-08', False),
            ('Delivered December 30', '2026-12-30', '2026-12-30', True),
            ('Delivered today', '2026-12-31', '2026-12-31', True),
            ('Delivered Monday', '2026-12-28', '2026-12-28', True),
            ('delivered on Wed, Dec 30, 2026 at 2:15 PM', '2026-12-30', '2026-12-30', True),
            ('Estimated delivery Tue, Dec 29 | Delivered Dec 30', '2026-12-30', '2026-12-30', True),
            ('Delivered Tue, Jan 5', '2027-01-05', '2027-01-05', False),    # the last step, with the day it is expected
        ):
            with self.subTest(said):
                got = parse_arrival(said, THURSDAY)
                self.assertEqual((got['first'], got['last'], got['delivered']), (first, last, delivered))

    def test_no_day(self):
        for said in ('', None, 'Delivered', 'Arriving soon', 'Arriving February 30', 'Delivery by Amazon'):
            self.assertIsNone(parse_arrival(said, THURSDAY), said)


class ReadArrivalTests(SimpleTestCase):
    def test_the_day_is_the_stores_own_when_the_page_was_read(self):
        """The laptop is on Pakistan time, where it is already January 1."""
        us, au = SimpleNamespace(region='USA'), SimpleNamespace(region='AU')
        now = datetime(2027, 1, 1, 5, 30, tzinfo=timezone.utc)      # 00:30 on January 1 in New York
        late = '2027-01-01T02:00:00+05:00'                          # 4 pm on December 31 in New York
        with patch('django.utils.timezone.now', return_value=now):
            def first(store, at):
                return read_arrival(store, {'arrival': 'Arriving tomorrow', 'read_at': at})['first']
            self.assertEqual(first(us, late), '2027-01-01')
            self.assertEqual(first(au, late), '2027-01-02')
            for wrong in ('', 'x', '2027-01-01T02:00:00', (now + timedelta(days=1)).isoformat(), (now - timedelta(days=9)).isoformat()):
                self.assertEqual(first(us, wrong), '2027-01-02')
        self.assertIsNone(read_arrival(us, {'tracking_number': 'X'}))
