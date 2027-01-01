"""Reading Gmail: search pages, messages and attachments, within the user's quota (S-31.1,
architecture §8.3, §8.4).

- `GmailClient.list_messages` is `messages.list` with 50 results per page; `get_message` reads one
  message in full (headers, MIME parts, small bodies inline); `get_attachment` downloads one part.
  For sync (S-32.3): `list_history` is one page of `history.list` (messages added since a mailbox
  position) and `profile` gives the mailbox's current position (`historyId`).
- **Quota.** Gmail gives each user 6,000 quota units a minute (§8.4). Every call first takes its
  cost from a per-account budget in Redis (`QuotaBudget`); when the minute's budget is spent, it
  waits for the next minute. When Google still answers "rate limit" (429, or 403 with
  `userRateLimitExceeded` / `rateLimitExceeded`) or a passing server error (5xx), the call backs off
  (Google's `Retry-After`, else 1, 2, 4, 8 s plus jitter) and tries again, five tries in all;
  then it raises `GmailRateLimited`.
- `parse_message` turns Gmail's message into what the review screen keeps: sender, subject, date,
  preview text, attachments (name, type, size) and the text body.

Nothing here logs a subject, an address, a body or a token.
"""

import base64
import contextlib
import datetime as dt
import email.utils
import html
import logging
import random
import re
import time
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from html.parser import HTMLParser
from typing import Any

import redis

from app.google.oauth import GoogleError, Http

log = logging.getLogger(__name__)

MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
HISTORY_URL = "https://gmail.googleapis.com/gmail/v1/users/me/history"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
PAGE_SIZE = 50
HISTORY_PAGE_SIZE = 500

# Quota units a call costs (architecture §8.4) and the per-user budget a minute.
QUOTA_PER_MINUTE = 6000
COST_LIST = 20
COST_MESSAGE = 60
COST_ATTACHMENT = 20
COST_HISTORY = 2
COST_PROFILE = 1

MAX_TRIES = 5
RATE_LIMIT_REASONS = frozenset({"userRateLimitExceeded", "rateLimitExceeded"})
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})

MAX_LIST_BYTES = 256 * 1024
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
# A 10 MB PDF is about 13.4 MB in base64, plus the JSON around it.
MAX_ATTACHMENT_BYTES = 14 * 1024 * 1024
MAX_BODY_CHARS = 20_000

_ID = re.compile(r"[A-Za-z0-9_-]{1,512}")

Sleep = Callable[[float], None]
Clock = Callable[[], float]


class GmailRateLimited(GoogleError):
    """Gmail kept refusing for the user's rate limit after every try."""


def _check_id(value: str) -> str:
    if not _ID.fullmatch(value):
        raise GoogleError("Gmail gave an id that doesn't look like one")
    return value


class QuotaBudget:
    """Quota units spent per connected account and minute, in Redis, so every worker shares it."""

    def __init__(
        self,
        client: redis.Redis,
        account_id: uuid.UUID,
        *,
        limit: int = QUOTA_PER_MINUTE,
        sleep: Sleep = time.sleep,
        clock: Clock = time.time,
    ) -> None:
        self._redis = client
        self._prefix = f"gmail:quota:{account_id}:"
        self._limit = limit
        self._sleep = sleep
        self._clock = clock

    def spend(self, units: int) -> None:
        """Take `units` from this minute's budget, waiting for the next minute when it's spent."""
        while True:
            now = self._clock()
            key = f"{self._prefix}{int(now // 60)}"
            used = int(self._redis.incrby(key, units))
            if used == units:
                self._redis.expire(key, 120)
            if used <= self._limit:
                return
            self._redis.decrby(key, units)
            wait = 60 - now % 60 + 0.05
            log.info("Gmail quota budget spent; waiting %.1f s", wait)
            self._sleep(wait)


def _rate_limited(exc: GoogleError) -> bool:
    if exc.status == 403:
        return bool(exc.reasons & RATE_LIMIT_REASONS)
    return exc.status in RETRY_STATUSES


class GmailClient:
    def __init__(
        self,
        http: Http,
        access_token: str,
        budget: QuotaBudget,
        *,
        sleep: Sleep = time.sleep,
    ) -> None:
        self._http = http
        self._token = access_token
        self._budget = budget
        self._sleep = sleep

    def __repr__(self) -> str:  # never shows the token
        return "GmailClient()"

    def _get(self, url: str, cost: int, max_bytes: int) -> dict[str, Any]:
        for attempt in range(MAX_TRIES):
            self._budget.spend(cost)
            try:
                return self._http.get_json(url, self._token, max_bytes)
            except GoogleError as exc:
                if not _rate_limited(exc):
                    raise
                if attempt == MAX_TRIES - 1:
                    raise GmailRateLimited(
                        f"Gmail kept refusing after {MAX_TRIES} tries: {exc}",
                        exc.reasons,
                        exc.code,
                        status=exc.status,
                    ) from None
                wait = exc.retry_after
                if wait is None:
                    wait = 2**attempt + random.uniform(0, 1)  # noqa: S311 - jitter, not secrets
                log.info("Gmail asked to slow down (HTTP %s); retrying in %.1f s", exc.status, wait)
                self._sleep(wait)
        raise AssertionError("unreachable")

    def list_messages(
        self, query: str, page_token: str | None, page_size: int = PAGE_SIZE
    ) -> dict[str, Any]:
        """One page of message ids: `messages`, `nextPageToken`, `resultSizeEstimate`."""
        params = {"q": query, "maxResults": str(page_size)}
        if page_token:
            params["pageToken"] = page_token
        url = f"{MESSAGES_URL}?{urllib.parse.urlencode(params)}"
        return self._get(url, COST_LIST, MAX_LIST_BYTES)

    def list_history(self, start_history_id: str, page_token: str | None) -> dict[str, Any]:
        """One page of the messages added since `start_history_id`: `history` (each with
        `messagesAdded`), `nextPageToken` and the mailbox's current `historyId`. Gmail answers 404
        when the position is too old to read from."""
        params = {
            "startHistoryId": start_history_id,
            "historyTypes": "messageAdded",
            "maxResults": str(HISTORY_PAGE_SIZE),
        }
        if page_token:
            params["pageToken"] = page_token
        url = f"{HISTORY_URL}?{urllib.parse.urlencode(params)}"
        return self._get(url, COST_HISTORY, MAX_LIST_BYTES)

    def profile(self) -> dict[str, Any]:
        """The mailbox's profile; its `historyId` is where a sync starts reading."""
        return self._get(PROFILE_URL, COST_PROFILE, MAX_LIST_BYTES)

    def get_message(self, message_id: str) -> dict[str, Any]:
        url = f"{MESSAGES_URL}/{_check_id(message_id)}?format=full"
        return self._get(url, COST_MESSAGE, MAX_MESSAGE_BYTES)

    def get_attachment(
        self, message_id: str, attachment_id: str, max_bytes: int = MAX_ATTACHMENT_BYTES
    ) -> bytes:
        """One attachment's bytes. `max_bytes` caps Gmail's answer (base64 in JSON)."""
        url = f"{MESSAGES_URL}/{_check_id(message_id)}/attachments/{_check_id(attachment_id)}"
        data = self._get(url, COST_ATTACHMENT, max_bytes).get("data")
        if not isinstance(data, str):
            raise GoogleError("Gmail's attachment has no data")
        return decode_data(data)


# --- Reading a message ---


def decode_data(data: str) -> bytes:
    """Gmail's base64url data (padding optional)."""
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (ValueError, TypeError):
        raise GoogleError("Gmail's data isn't base64") from None


@dataclass
class Attachment:
    filename: str
    mime_type: str
    size: int
    attachment_id: str | None  # None when the data came inline
    data: bytes | None = None  # inline data, for small parts
    encrypted: bool | None = None  # PDFs only: None when not checked
    # The part's Content-ID (without <>) and whether it says `Content-Disposition: attachment`:
    # an image with a Content-ID that isn't an attachment is part of the email's body (a logo).
    content_id: str | None = None
    disposition_attachment: bool = False

    @property
    def is_pdf(self) -> bool:
        return self.mime_type == "application/pdf" or self.filename.lower().endswith(".pdf")

    @property
    def is_body_image(self) -> bool:
        return (
            self.content_id is not None
            and not self.disposition_attachment
            and self.mime_type.startswith("image/")
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "mime_type": self.mime_type,
            "size": self.size,
            "attachment_id": self.attachment_id,
            "encrypted": self.encrypted,
        }


@dataclass
class Message:
    gmail_message_id: str
    thread_id: str
    from_name: str | None
    from_email: str | None
    subject: str | None
    sent_at: dt.datetime | None
    snippet: str | None
    body_text: str | None
    attachments: list[Attachment] = field(default_factory=list)
    # The email's own HTML and plain text, as sent (S-32.1 renders them). Never stored or logged.
    body_html: str | None = field(default=None, repr=False)
    body_plain: str | None = field(default=None, repr=False)
    # Images the HTML shows by Content-ID (`cid:`), such as a logo; some are also attachments.
    body_images: list[Attachment] = field(default_factory=list, repr=False)
    # Gmail's own check found DMARC pass for the From domain (S-36.7, `dmarc_pass`).
    sender_verified: bool = False


def _no_nul(text: str) -> str:
    """`text` without NUL characters, which Postgres can't store in text or JSON (S-36.2)."""
    return text.replace("\x00", "")


def _header(headers: list[dict[str, Any]], name: str) -> str | None:
    for item in headers:
        if isinstance(item, dict) and str(item.get("name", "")).lower() == name:
            value = item.get("value")
            return _no_nul(value) if isinstance(value, str) else None
    return None


GMAIL_AUTHSERV = "mx.google.com"
_DMARC = re.compile(r"(?:^|;)\s*dmarc\s*=\s*([a-z]+)\b([^;]*)", re.IGNORECASE)
_HEADER_FROM = re.compile(r"\bheader\.from\s*=\s*([^\s;()]+)", re.IGNORECASE)


def dmarc_pass(headers: list[dict[str, Any]], from_email: str | None) -> bool:
    """Whether Gmail's own `Authentication-Results` header shows DMARC pass for the From
    domain (S-36.7). Gmail adds its header above every header the sender wrote, so only the first
    one is read, and only if Gmail (`mx.google.com`) wrote it: a sender can put a header of its
    own, with any result, further down."""
    domain = (from_email or "").rpartition("@")[2].strip().lower()
    value = _header(headers, "authentication-results")
    if not domain or value is None:
        return False
    authserv, _, results = value.partition(";")
    if authserv.strip().lower() != GMAIL_AUTHSERV:
        return False
    dmarc = _DMARC.search(";" + results)
    if dmarc is None or dmarc.group(1).lower() != "pass":
        return False
    header_from = _HEADER_FROM.search(dmarc.group(2))
    return header_from is not None and header_from.group(1).strip().lower() == domain


def _decoded(value: str | None) -> str | None:
    """A header value with any RFC 2047 encoded words decoded, on one line."""
    if value is None:
        return None
    with contextlib.suppress(UnicodeError, LookupError, ValueError):
        value = str(make_header(decode_header(value)))
    return " ".join(value.split()) or None


def _charset(part: dict[str, Any]) -> str:
    content_type = _header(part.get("headers") or [], "content-type") or ""
    match = re.search(r'charset="?([A-Za-z0-9_.:-]+)', content_type)
    return match.group(1) if match else "utf-8"


def _text_of(part: dict[str, Any]) -> str | None:
    data = (part.get("body") or {}).get("data")
    if not isinstance(data, str):
        return None
    raw = decode_data(data)
    try:
        return _no_nul(raw.decode(_charset(part), errors="replace"))
    except LookupError:
        return _no_nul(raw.decode("utf-8", errors="replace"))


class _TextOnly(HTMLParser):
    """The visible text of an HTML body: no scripts, styles or tags; block ends as new lines."""

    _SKIP = frozenset({"script", "style", "head", "title"})
    _BREAK = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "table"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1
        elif tag in self._BREAK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.out.append(data)


def html_to_text(markup: str) -> str:
    parser = _TextOnly()
    parser.feed(markup)
    parser.close()
    return "".join(parser.out)


def _tidy(text: str) -> str | None:
    lines = (" ".join(line.split()) for line in text.splitlines())
    tidy = "\n".join(line for line in lines if line)
    return tidy[:MAX_BODY_CHARS] or None


def _walk(part: dict[str, Any]) -> list[dict[str, Any]]:
    out = [part]
    for child in part.get("parts") or []:
        if isinstance(child, dict):
            out.extend(_walk(child))
    return out


def parse_message(raw: dict[str, Any]) -> Message:
    """What the review keeps of a `format=full` message."""
    payload = raw.get("payload") or {}
    headers = payload.get("headers") or []
    name, address = email.utils.parseaddr(_decoded(_header(headers, "from")) or "")
    sent_at: dt.datetime | None = None
    internal = raw.get("internalDate")
    if isinstance(internal, str) and internal.isdigit():
        sent_at = dt.datetime.fromtimestamp(int(internal) / 1000, tz=dt.UTC)
    else:
        try:
            parsed = email.utils.parsedate_to_datetime(_header(headers, "date") or "")
            sent_at = parsed.astimezone(dt.UTC) if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
        except (TypeError, ValueError):
            sent_at = None

    attachments: list[Attachment] = []
    plain: list[str] = []
    rich: list[str] = []
    markup: list[str] = []
    body_images: list[Attachment] = []
    for part in _walk(payload):
        mime = _no_nul(str(part.get("mimeType") or "").lower())
        filename = _no_nul(str(part.get("filename") or ""))
        body = part.get("body") or {}
        part_headers = part.get("headers") or []
        content_id = (_header(part_headers, "content-id") or "").strip().strip("<>") or None
        disposition = (_header(part_headers, "content-disposition") or "").strip().lower()
        inline = body.get("data")
        attachment_id = body.get("attachmentId")
        found = Attachment(
            filename=filename[:255],
            mime_type=mime or "application/octet-stream",
            size=int(body.get("size") or 0),
            attachment_id=_check_id(attachment_id) if isinstance(attachment_id, str) else None,
            data=decode_data(inline) if isinstance(inline, str) else None,
            content_id=content_id[:255] if content_id else None,
            disposition_attachment=disposition.startswith("attachment"),
        )
        if found.is_body_image:
            body_images.append(found)
        if filename:
            attachments.append(found)
        elif mime == "text/plain":
            text = _text_of(part)
            if text:
                plain.append(text)
        elif mime == "text/html":
            text = _text_of(part)
            if text:
                markup.append(text)
                rich.append(html_to_text(text))

    snippet = raw.get("snippet")
    snippet = _no_nul(snippet) if isinstance(snippet, str) else None
    return Message(
        gmail_message_id=_check_id(str(raw.get("id") or "")),
        thread_id=_check_id(str(raw.get("threadId") or raw.get("id") or "")),
        from_name=(name or None) and name[:255],
        from_email=(address.lower() or None) and address.lower()[:320],
        subject=(_decoded(_header(headers, "subject")) or "")[:998] or None,
        sent_at=sent_at,
        snippet=_no_nul(html.unescape(snippet))[:500] if snippet else None,
        body_text=_tidy("\n".join(plain or rich)),
        attachments=attachments,
        body_html="\n".join(markup) or None,
        body_plain="\n".join(plain) or None,
        body_images=body_images,
        sender_verified=dmarc_pass(headers, address.lower() or None),
    )
