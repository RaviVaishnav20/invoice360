"""Google's OAuth web flow with state and PKCE (S-30.2, architecture §8.2, docs/setup/google.md).

1. `PendingStore.begin(user_id)` makes a random `state` and a PKCE code verifier, and keeps both in
   Redis for `STATE_TTL_SECONDS`, tied to the user who started. `authorization_url` is the Google
   address to send the browser to: one scope (`gmail.readonly`), offline access (a refresh token)
   and the consent screen every time, so Google always returns a refresh token and the user can
   pick another account.
2. Google sends the browser back with `code` and `state`. `PendingStore.take(state)` returns the
   pending sign-in once and deletes it (a replayed or forged `state` finds nothing).
3. `GoogleClient.exchange_code` trades the code and the verifier for tokens, and
   `GoogleClient.account_email` reads the Gmail address with the short-lived access token. Only
   the refresh token is kept, encrypted.

Later, `GoogleClient.refresh_access_token` turns the stored refresh token into a short-lived access
token, and `GoogleClient.revoke` withdraws the access at Google when the user disconnects (S-30.3).

Tokens, codes and verifiers are never logged. Errors from Google carry only Google's error code.
"""

import base64
import hashlib
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import redis

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an address, not a secret
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly"

STATE_TTL_SECONDS = 10 * 60
TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 64 * 1024
_STATE_PREFIX = "oauth:google:state:"


# Google's reasons for refusing a Gmail call because the Gmail API is off in the Cloud project
# (`details[].reason`, and the older `errors[].reason`).
GMAIL_API_DISABLED = frozenset({"SERVICE_DISABLED", "accessNotConfigured"})

# Google's error code when a refresh token no longer works: revoked by the user, expired (7 days in
# Testing mode, architecture §8.1), or the password changed. Only reconnecting helps.
INVALID_GRANT = "invalid_grant"
# The revoke endpoint's code for a token that is already revoked or expired.
INVALID_TOKEN = "invalid_token"  # noqa: S105 - an error code, not a secret


class GoogleError(Exception):
    """Google refused a request or answered something unexpected. The message is safe to log: it
    holds Google's error codes at most, never a token, a code or Google's free text. `code` is
    Google's error code when it answered with one (`invalid_grant`, `PERMISSION_DENIED`), and
    `reasons` are the machine-readable reasons Google gave, like `SERVICE_DISABLED`. `status` is
    the HTTP status of an error answer, and `retry_after` the seconds Google asked to wait
    (`Retry-After`), when it said."""

    def __init__(
        self,
        message: str,
        reasons: frozenset[str] = frozenset(),
        code: str | None = None,
        *,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.reasons = reasons
        self.code = code
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True)
class Pending:
    """A sign-in started by `user_id`, waiting for Google's answer."""

    user_id: uuid.UUID
    code_verifier: str

    def __repr__(self) -> str:  # never shows the verifier
        return f"Pending(user_id={self.user_id!s})"


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str | None
    scopes: frozenset[str]

    def __repr__(self) -> str:  # never shows a token
        return f"Tokens(scopes={sorted(self.scopes)})"


def new_code_verifier() -> str:
    """A PKCE code verifier: 86 URL-safe characters (RFC 7636 allows 43 to 128)."""
    return secrets.token_urlsafe(64)


def code_challenge(verifier: str) -> str:
    """The S256 challenge of a verifier: base64url(sha256(verifier)) without padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorization_url(
    *, client_id: str, redirect_uri: str, state: str, verifier: str, login_hint: str | None = None
) -> str:
    """Google's sign-in address. `login_hint` (an address) picks that account on Google's screen,
    for reconnecting it."""
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GMAIL_READONLY,
        "access_type": "offline",
        "prompt": "consent select_account",
        "state": state,
        "code_challenge": code_challenge(verifier),
        "code_challenge_method": "S256",
    } | ({"login_hint": login_hint} if login_hint else {})
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


class PendingStore:
    """Pending sign-ins in Redis, by `state`. Each can be taken once."""

    def __init__(self, client: redis.Redis, ttl_seconds: int = STATE_TTL_SECONDS) -> None:
        self._redis = client
        self._ttl = ttl_seconds

    def begin(self, user_id: uuid.UUID) -> tuple[str, str]:
        """A new `state` and code verifier for `user_id`."""
        state = secrets.token_urlsafe(32)
        verifier = new_code_verifier()
        value = json.dumps({"user_id": str(user_id), "code_verifier": verifier})
        self._redis.set(_STATE_PREFIX + state, value, ex=self._ttl)
        return state, verifier

    def take(self, state: str) -> Pending | None:
        """The sign-in started with `state`, removed so it can't be used again; None if there is
        none (unknown, already used or expired)."""
        if not state or len(state) > 128:
            return None
        raw = self._redis.getdel(_STATE_PREFIX + state)
        if raw is None:
            return None
        data = json.loads(str(raw))  # the client decodes responses (`app.redis_client`)
        return Pending(user_id=uuid.UUID(data["user_id"]), code_verifier=data["code_verifier"])


class Http(Protocol):
    """The two kinds of request made to Google. Tests replace it. `max_bytes` caps the answer
    read; Gmail messages and attachments (S-31.1) are larger than the default."""

    def post_form(self, url: str, form: dict[str, str]) -> dict[str, Any]: ...

    def get_json(
        self, url: str, bearer: str, max_bytes: int = MAX_RESPONSE_BYTES
    ) -> dict[str, Any]: ...


class UrllibHttp:
    """`Http` over the standard library."""

    def post_form(self, url: str, form: dict[str, str]) -> dict[str, Any]:
        body = urllib.parse.urlencode(form).encode("ascii")
        request = urllib.request.Request(  # noqa: S310 - a fixed https address
            url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"}
        )
        return self._send(request)

    def get_json(
        self, url: str, bearer: str, max_bytes: int = MAX_RESPONSE_BYTES
    ) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - a fixed https address
            url, headers={"Authorization": f"Bearer {bearer}"}
        )
        return self._send(request, max_bytes)

    @staticmethod
    def _send(
        request: urllib.request.Request, max_bytes: int = MAX_RESPONSE_BYTES
    ) -> dict[str, Any]:
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
                raw = response.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            code, reasons = _error_codes(exc)
            detail = ", ".join([code, *sorted(reasons)])
            raise GoogleError(
                f"Google answered HTTP {exc.code}: {detail}",
                reasons,
                code=None if code == "unknown" else code,
                status=exc.code,
                retry_after=_retry_after(exc),
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GoogleError(f"Google could not be reached: {type(exc).__name__}") from None
        if len(raw) > max_bytes:
            raise GoogleError(f"Google's answer is larger than {max_bytes} bytes")
        if not raw.strip():  # the revoke endpoint answers 200 with no body
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            raise GoogleError("Google answered something that is not JSON") from None
        if not isinstance(data, dict):
            raise GoogleError("Google answered something unexpected")
        return data


def _safe(value: object) -> str | None:
    """A Google error code if it looks like one (letters, digits, `_`, `.`), else None: free text
    is never kept, as it could quote what was sent."""
    if isinstance(value, str) and value.replace("_", "").replace(".", "").isalnum():
        return value if len(value) <= 64 else None
    return None


def _retry_after(exc: urllib.error.HTTPError) -> float | None:
    """The seconds in a `Retry-After` header, when it holds a number (0 to an hour)."""
    value = exc.headers.get("Retry-After") if exc.headers is not None else None
    try:
        seconds = float(value) if value is not None else None
    except ValueError:
        return None
    return seconds if seconds is not None and 0 <= seconds <= 3600 else None


def _error_codes(exc: urllib.error.HTTPError) -> tuple[str, frozenset[str]]:
    """Google's error code from an error answer (`invalid_grant`, `PERMISSION_DENIED`) and the
    reasons it gives (`SERVICE_DISABLED`), never its other text.

    OAuth errors are `{"error": "invalid_grant"}`. Gmail API errors are
    `{"error": {"status": "PERMISSION_DENIED", "errors": [{"reason": ...}],
    "details": [{"reason": ...}]}}`."""
    try:
        data = json.loads(exc.read(MAX_RESPONSE_BYTES))
    except (ValueError, OSError):
        return "unknown", frozenset()
    error = data.get("error") if isinstance(data, dict) else None
    reasons: set[str] = set()
    if isinstance(error, dict):
        for key in ("errors", "details"):
            items = error.get(key)
            for item in items if isinstance(items, list) else []:
                reason = _safe(item.get("reason")) if isinstance(item, dict) else None
                if reason:
                    reasons.add(reason)
        error = error.get("status")
    return _safe(error) or "unknown", frozenset(reasons)


class GoogleClient:
    def __init__(self, http: Http, *, client_id: str, client_secret: str, redirect_uri: str):
        self._http = http
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri

    def __repr__(self) -> str:  # never shows the secret
        return f"GoogleClient(client_id={self._client_id!r})"

    def exchange_code(self, code: str, verifier: str) -> Tokens:
        data = self._http.post_form(
            TOKEN_URL,
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "redirect_uri": self._redirect_uri,
            },
        )
        access = data.get("access_token")
        refresh = data.get("refresh_token")
        scope = data.get("scope")
        if not isinstance(access, str) or not access:
            raise GoogleError("Google's token answer has no access token")
        return Tokens(
            access_token=access,
            refresh_token=refresh if isinstance(refresh, str) and refresh else None,
            scopes=frozenset(scope.split()) if isinstance(scope, str) else frozenset(),
        )

    def refresh_access_token(self, refresh_token: str) -> str:
        """A fresh access token (valid about an hour) from the stored refresh token. Raises
        `GoogleError` with `code == INVALID_GRANT` when the refresh token no longer works."""
        data = self._http.post_form(
            TOKEN_URL,
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
        )
        access = data.get("access_token")
        if not isinstance(access, str) or not access:
            raise GoogleError("Google's token answer has no access token")
        return access

    def revoke(self, refresh_token: str) -> None:
        """Withdraw the app's access to the account at Google. Revoking the refresh token ends
        every access token made from it too. Raises `GoogleError` with `code == INVALID_TOKEN`
        when it was already revoked or expired."""
        self._http.post_form(REVOKE_URL, {"token": refresh_token})

    def account_email(self, access_token: str) -> str:
        """The Gmail address of the access token, from Gmail's profile (`gmail.readonly`)."""
        data = self._http.get_json(PROFILE_URL, access_token)
        email = data.get("emailAddress")
        if not isinstance(email, str) or "@" not in email or len(email) > 320:
            raise GoogleError("Gmail's profile has no address")
        return email.strip().lower()
