"""TP-Link account credentials, kept in the OS credential store.

Lookup order:
1. keyring service "tapo-kasa-mcp" (written by `tapo-kasa-mcp login`)
2. keyring service "tapo-l920" (older single-strip setup)
3. environment variables KASA_USERNAME / KASA_PASSWORD

Credentials are never returned to agents, logged, or written to disk by this package.
"""

from __future__ import annotations

import getpass
import os

import keyring
from kasa import Credentials

SERVICE = "tapo-kasa-mcp"
LEGACY_SERVICES = ("tapo-l920",)


class SetupError(RuntimeError):
    """A problem the user must fix (login, network). Not worth retrying."""


def load_credentials() -> Credentials | None:
    for service in (SERVICE, *LEGACY_SERVICES):
        user = keyring.get_password(service, "username")
        password = keyring.get_password(service, "password")
        if user and password:
            return Credentials(user, password)
    user, password = os.environ.get("KASA_USERNAME"), os.environ.get("KASA_PASSWORD")
    if user and password:
        return Credentials(user, password)
    return None


def require_credentials() -> Credentials:
    creds = load_credentials()
    if creds is None:
        raise SetupError(
            "No TP-Link login stored. The user must run `tapo-kasa-mcp login` in their own "
            "terminal (it asks for the email shown as typed, and the password hidden)."
        )
    return creds


def looks_like_email(value: str) -> bool:
    name, _, domain = value.partition("@")
    return bool(name) and "." in domain and " " not in value


def interactive_login() -> None:
    """Prompt for the TP-Link login and save it. Used by `tapo-kasa-mcp login`."""
    print("Save your TP-Link login (the one you use in the Tapo or Kasa app).")
    print("Your email is shown as you type. Your password stays hidden.\n")
    while True:
        email = input("Step 1 of 2 - TP-Link email: ").strip()
        if looks_like_email(email):
            break
        print("  That doesn't look like an email address. Please try again.\n")
    while True:
        password = getpass.getpass("Step 2 of 2 - TP-Link password (hidden): ")
        if not password:
            print("  The password can't be empty.\n")
            continue
        if password == getpass.getpass("Type the password again to confirm (hidden): "):
            break
        print("  The two passwords didn't match. Please try again.\n")
    keyring.set_password(SERVICE, "username", email)
    keyring.set_password(SERVICE, "password", password)
    print("\nSaved to the system credential store.")
