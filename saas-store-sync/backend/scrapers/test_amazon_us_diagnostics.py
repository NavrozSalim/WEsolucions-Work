"""Amazon US page diagnostics: they explain a classification and never leak page content."""
import unittest

from scrapers import amazon_us_diagnostics as diag
from scrapers.core import detect_block, is_amazon_shopping_prompt

URL = "https://www.amazon.com/dp/B0DPNQ3GX5"
PROMPT = "To continue, please click the \u201cContinue shopping\u201d button below."


def _page(body="", script="", title="<title>Amazon.com</title>"):
    return f"<html><head>{title}<script>{script}</script></head><body>{body}</body></html>"


PROMPT_BODY = f'<form action="/"><p>{PROMPT}</p><button type="submit">Continue shopping</button></form>'
PRODUCT = _page('<span id="productTitle">XLR cable</span>')


class WhyBlockedTests(unittest.TestCase):
    def test_plain_prompt_is_a_shopping_prompt(self):
        d = diag.describe_page(_page(PROMPT_BODY), URL, 200, URL)
        self.assertTrue(d["is_shopping_prompt"])
        self.assertEqual(d["verdict"], "shopping_prompt_page")
        self.assertEqual(d["why_not_shopping_prompt"], [])
        self.assertEqual(d["continue_buttons"], [{"disabled": False, "form_action_path": "/"}])

    def test_block_word_only_in_a_script_explains_blocked_blocked(self):
        """The page shows the prompt, but a script mentions 'access denied'.
        detect_block says 'blocked' and the prompt test says no: the log must say why."""
        html = _page(PROMPT_BODY, script="var m = 'Access denied';")
        self.assertEqual(detect_block(html), (True, "blocked"))
        self.assertFalse(is_amazon_shopping_prompt(html))
        d = diag.describe_page(html, URL, 200, URL)
        self.assertEqual(d["block_words_visible"], [])
        self.assertEqual(d["block_words_markup_only"], ["access denied"])
        self.assertTrue(any("scripts/markup only" in w for w in d["why_not_shopping_prompt"]))

    def test_visible_captcha_wording_is_human_verification(self):
        d = diag.describe_page(_page(PROMPT_BODY + "<p>Enter the characters you see below</p>"), URL, 200, URL)
        self.assertEqual(d["verdict"], "human_verification")
        self.assertFalse(d["is_shopping_prompt"])
        self.assertIn("enter the characters you see", d["block_words_visible"])

    def test_human_verification_wording_is_reported(self):
        d = diag.describe_page(_page(PROMPT_BODY + "<p>Check the box to continue</p>"), URL, 200, URL)
        self.assertEqual(d["verdict"], "human_verification")
        self.assertFalse(d["is_shopping_prompt"])
        self.assertTrue(any("human-verification" in w for w in d["why_not_shopping_prompt"]))

    def test_button_posting_to_validate_captcha_is_a_bot_check(self):
        """The real page seen on the US server: 3.7 KB, a comment about automated access,
        and a Continue shopping button that posts to validateCaptcha."""
        html = ("<html><head><title>Amazon.com</title></head><body><!-- To discuss automated access to "
                "Amazon data please contact api-services-support@amazon.com. -->"
                f'<form method="get" action="/errors_page/validateCaptcha"><p>{PROMPT}</p>'
                "<button>Continue shopping</button></form></body></html>")
        d = diag.describe_page(html, URL, 200, URL)
        self.assertEqual(d["verdict"], "human_verification")
        self.assertFalse(d["is_shopping_prompt"])
        self.assertEqual(detect_block(html), (True, "captcha"))
        self.assertTrue(any("verification endpoint" in w for w in d["why_not_shopping_prompt"]))

    def test_disabled_button_is_reported(self):
        body = f'<p>{PROMPT}</p><button disabled>Continue shopping</button>'
        d = diag.describe_page(_page(body), URL, 200, URL)
        self.assertEqual(d["continue_buttons"][0]["disabled"], True)

    def test_checkpoint_url_is_not_an_ordinary_page(self):
        d = diag.describe_page(_page(PROMPT_BODY), "https://www.amazon.com/checkpoint/abc?token=SECRET", 200, URL)
        self.assertTrue(any("not an ordinary amazon.com page" in w for w in d["why_not_shopping_prompt"]))
        self.assertNotIn("SECRET", repr(d))

    def test_other_host_is_not_an_ordinary_page(self):
        d = diag.describe_page(_page(PROMPT_BODY), "https://www.amazon.com.evil.example/x", 200, URL)
        self.assertTrue(any("not an ordinary amazon.com page" in w for w in d["why_not_shopping_prompt"]))

    def test_product_page_and_asin_match(self):
        d = diag.describe_page(PRODUCT, URL + "?th=1", 200, URL)
        self.assertEqual(d["verdict"], "product_page")
        self.assertEqual((d["asin_requested"], d["asin_final"]), ("B0DPNQ3GX5", "B0DPNQ3GX5"))

    def test_other_asin_is_visible(self):
        d = diag.describe_page(PRODUCT, "https://www.amazon.com/dp/B000000002", 200, URL)
        self.assertNotEqual(d["asin_requested"], d["asin_final"])

    def test_empty_or_odd_input_never_raises(self):
        for html in ("", None, "<<<", "x" * 10):
            d = diag.describe_page(html, "", None, "")
            self.assertIn(d["verdict"], {"unknown_page", "block_page"})

    def test_no_title_is_reported(self):
        d = diag.describe_page(_page(PROMPT_BODY, title=""), URL, 200, URL)
        self.assertFalse(d["title_tag"])


class LogSafetyTests(unittest.TestCase):
    def setUp(self):
        diag._last_log = 0.0

    def test_log_line_has_no_page_text_query_or_cookies(self):
        html = _page(PROMPT_BODY + "<p>session-id 123-4567890-1234567 SECRETCOOKIE</p>", script="var a='Access denied'")
        with self.assertLogs("scrapers.amazon_us.diagnostics", level="INFO") as cm:
            diag.log_classification(html, URL + "?tag=SECRETQUERY", 200, URL, "blocked_blocked", force=True)
        line = "\n".join(cm.output)
        for secret in ("SECRETCOOKIE", "SECRETQUERY", "123-4567890", "Continue shopping"):
            self.assertNotIn(secret, line)
        self.assertIn("blocked_blocked", line)
        self.assertIn("scripts/markup only", line)

    def test_log_is_sampled_during_a_block_storm(self):
        with self.assertLogs("scrapers.amazon_us.diagnostics", level="INFO") as cm:
            for _ in range(5):
                diag.log_classification(PRODUCT, URL, 200, URL, "x")
        self.assertEqual(len(cm.output), 1)

    def test_broken_diagnostics_do_not_break_a_scrape(self):
        from unittest import mock
        with mock.patch.object(diag, "describe_page", side_effect=RuntimeError("boom")):
            diag.log_classification("<html/>", URL, 200, URL, "x", force=True)


if __name__ == "__main__":
    unittest.main()
