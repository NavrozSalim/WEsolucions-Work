"""Test MyDeal / BigW (WMP) API credentials typed in by hand. Saves nothing.

Usage (on the server, inside the backend container, needs -it style input):

  python manage.py mydeal_check_credentials

It asks for the environment, base URL, Client ID, Client Secret, Seller ID and
Seller Token (secrets are typed hidden), then calls MyDeal live in two steps:

  Step 1  POST /mydealaccesstoken  -> checks Client ID + Client Secret
  Step 2  GET  /products (1 row)   -> checks Seller ID + Seller Token

Each step prints OK or FAILED with MyDeal's own message, so you can tell which
pair is wrong. Nothing is written to the database and no secret is printed.

Exit codes:
  0 = both steps passed
  1 = Client ID / Client Secret rejected (step 1)
  2 = Seller ID / Seller Token rejected (step 2)
  3 = missing input
"""
from __future__ import annotations

import getpass
from types import SimpleNamespace

from django.core.management.base import BaseCommand

from listings.errors import MarketplaceError
from listings.mydeal import client as mydeal_client
from listings.mydeal.client import MyDealClient

PRODUCTION_BASE_URL = "https://api-integrations.mydeal.com.au"


def _describe(value: str) -> str:
    """Length only, so you can see a paste went in without showing the secret."""
    return f"{len(value)} characters" if value else "empty"


class Command(BaseCommand):
    help = "Ask for MyDeal/BigW API credentials and test them live against MyDeal. Saves nothing."

    def _ask(self, label: str, default: str = "") -> str:
        suffix = f" [{default}]" if default else ""
        value = input(f"{label}{suffix}: ").strip()
        return value or default

    def _ask_secret(self, label: str) -> str:
        return getpass.getpass(f"{label} (hidden, paste then Enter): ").strip()

    def handle(self, *args, **options):
        out = self.stdout
        out.write("MyDeal / BigW credential check. Nothing is saved.\n")

        env = self._ask("Environment: production or sandbox", "production").lower()
        if env not in ("production", "sandbox"):
            out.write(self.style.ERROR(f"Unknown environment '{env}'. Type production or sandbox."))
            raise SystemExit(3)
        base_url = self._ask(
            "Base URL",
            PRODUCTION_BASE_URL if env == "production" else "",
        )
        client_id = self._ask("Client ID")
        client_secret = self._ask_secret("Client Secret")
        seller_id = self._ask("Seller ID")
        seller_token = self._ask_secret("Seller Token")

        out.write("")
        out.write(f"Environment:   {env}")
        out.write(f"Base URL:      {base_url or 'empty'}")
        out.write(f"Client ID:     {_describe(client_id)}")
        out.write(f"Client Secret: {_describe(client_secret)}")
        out.write(f"Seller ID:     {_describe(seller_id)}")
        out.write(f"Seller Token:  {_describe(seller_token)}")
        out.write("")

        missing = [
            name for name, value in (
                ("Base URL", base_url),
                ("Client ID", client_id),
                ("Client Secret", client_secret),
                ("Seller ID", seller_id),
                ("Seller Token", seller_token),
            ) if not value
        ]
        if missing:
            out.write(self.style.ERROR(f"Missing: {', '.join(missing)}. All five are needed."))
            raise SystemExit(3)

        prefix = f"mydeal_{env}"
        store = SimpleNamespace(
            name="Credential check (not saved)",
            mydeal_environment=env,
            **{
                f"{prefix}_base_url": base_url,
                f"{prefix}_client_id": client_id,
                f"{prefix}_client_secret": client_secret,
                f"{prefix}_seller_id": seller_id,
                f"{prefix}_seller_token": seller_token,
            },
        )
        other = "sandbox" if env == "production" else "production"
        for field in ("base_url", "client_id", "client_secret", "seller_id", "seller_token"):
            setattr(store, f"mydeal_{other}_{field}", "")

        client = MyDealClient(store, environment=env)

        out.write("Step 1: Client ID + Client Secret (get access token) ...")
        try:
            client.get_access_token(force=True)
        except MarketplaceError as exc:
            out.write(self.style.ERROR(f"  FAILED: {exc}"))
            out.write(
                "  MyDeal did not accept the Client ID / Client Secret pair. "
                "If BigW's new key was typed here, it is probably not the Client Secret."
            )
            raise SystemExit(1)
        out.write(self.style.SUCCESS("  OK: MyDeal issued an access token."))

        out.write("Step 2: Seller ID + Seller Token (read 1 product) ...")
        result = client.request(
            "GET",
            "/products",
            params={"page": 1, "Limit": 1, "Fields": "ProductSKU,Title"},
        )
        if result.ok or mydeal_client._is_empty_catalog_error(result):
            out.write(self.style.SUCCESS("  OK: MyDeal accepted the Seller ID and Seller Token."))
            out.write("")
            out.write(self.style.SUCCESS(f"RESULT: CONNECTION SUCCESSFUL ({env})."))
            raise SystemExit(0)

        out.write(self.style.ERROR(
            f"  FAILED: HTTP {result.status or '-'} {(result.message or '').strip()[:300]}"
        ))
        out.write(
            "  The Client ID / Secret are fine, but MyDeal did not accept the Seller ID / "
            "Seller Token. If BigW's new key was typed as the Seller Token, it is probably "
            "not the Seller Token."
        )
        out.write("")
        out.write(self.style.ERROR(f"RESULT: CONNECTION FAILED at step 2 ({env})."))
        raise SystemExit(2)
