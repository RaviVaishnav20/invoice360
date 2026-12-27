"""A temporary password is good for one thing: choosing a new one (S-34.27, architecture §13).

While `users.must_change_password` is set (an admin made the account or reset its password), only
endpoints marked with `@temporary_password_allowed` answer the signed-in user; every other one
gets 403 (`app.auth.deps.get_current_user`). Deny by default: a new endpoint stays closed. Signing
out needs no signed-in user, so it always works.
"""

from collections.abc import Callable
from typing import Any

CHOOSE_PASSWORD = "Choose a new password first."  # noqa: S105 - a message
_ALLOWED = "_temporary_password_allowed"


def temporary_password_allowed[F: Callable[..., Any]](endpoint: F) -> F:
    """Mark an endpoint as available to a user who still has a temporary password."""
    setattr(endpoint, _ALLOWED, True)
    return endpoint


def is_temporary_password_allowed(endpoint: object) -> bool:
    return getattr(endpoint, _ALLOWED, False) is True
