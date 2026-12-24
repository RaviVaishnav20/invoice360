"""The end-to-end test accounts (REVIEW H1).

`make e2e` seeds `E2E_ADMIN` and `E2E_USER`, and its tests make `e2e-temp-…@example.com` users,
only in its own Compose project (`infra/e2e.sh`), whose containers run with `E2E_STACK=true`
(`Settings.e2e_stack`). Anywhere else these accounts can't sign in, so one left in a real
database by an older `make e2e` gives no way in; `make remove-e2e-users` deletes them.
"""

E2E_ADMIN = "e2e-admin@example.com"
E2E_USER = "e2e-user@example.com"
E2E_TEMP_PREFIX = "e2e-temp-"
E2E_DOMAIN = "@example.com"
E2E_TEMP_EMAIL_PATTERN = f"{E2E_TEMP_PREFIX}%{E2E_DOMAIN}"  # SQL LIKE


def is_e2e_account(email: str) -> bool:
    """Whether `email` (normalised: trimmed, lower case) is one of the test accounts."""
    return email in (E2E_ADMIN, E2E_USER) or (
        email.startswith(E2E_TEMP_PREFIX) and email.endswith(E2E_DOMAIN)
    )
