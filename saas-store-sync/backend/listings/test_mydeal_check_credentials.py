"""mydeal_check_credentials: asks for keys, tests them in two steps, saves nothing."""
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase

from listings.errors import MarketplaceError
from listings.mydeal.client import MyDealResult

CMD = "listings.management.commands.mydeal_check_credentials"
SECRET = "super-secret-value-123"
TOKEN = "seller-token-value-456"


def _run(answers, secrets, token_side_effect=None, request_result=None):
    out = StringIO()
    with mock.patch("builtins.input", side_effect=answers), \
            mock.patch(f"{CMD}.getpass.getpass", side_effect=secrets), \
            mock.patch(
                "listings.mydeal.client.MyDealClient.get_access_token",
                side_effect=token_side_effect or (lambda **kw: "tok"),
            ), \
            mock.patch(
                "listings.mydeal.client.MyDealClient.request",
                return_value=request_result or MyDealResult(ok=True, status=200),
            ):
        try:
            call_command("mydeal_check_credentials", stdout=out)
            code = 0
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue()


class MyDealCheckCredentialsTests(SimpleTestCase):
    answers = ["", "", "client-id", "seller-id"]  # production, default URL

    def test_success_and_secrets_not_printed(self):
        code, text = _run(self.answers, [SECRET, TOKEN])
        self.assertEqual(code, 0)
        self.assertIn("CONNECTION SUCCESSFUL", text)
        self.assertIn("api-integrations.mydeal.com.au", text)
        self.assertNotIn(SECRET, text)
        self.assertNotIn(TOKEN, text)

    def test_client_pair_rejected_is_step_1(self):
        code, text = _run(
            self.answers, [SECRET, TOKEN],
            token_side_effect=MarketplaceError("invalid_client"),
        )
        self.assertEqual(code, 1)
        self.assertIn("invalid_client", text)
        self.assertIn("Client Secret", text)

    def test_seller_pair_rejected_is_step_2(self):
        code, text = _run(
            self.answers, [SECRET, TOKEN],
            request_result=MyDealResult(ok=False, status=401, message="Unauthorized seller"),
        )
        self.assertEqual(code, 2)
        self.assertIn("Unauthorized seller", text)
        self.assertIn("CONNECTION FAILED at step 2", text)

    def test_missing_input_stops_before_calling_mydeal(self):
        code, text = _run(
            self.answers, ["", TOKEN],
            token_side_effect=AssertionError("MyDeal must not be called"),
        )
        self.assertEqual(code, 3)
        self.assertIn("Missing: Client Secret", text)
