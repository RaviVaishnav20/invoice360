"""Merchant names from bank descriptions (S-26.1, architecture §9.4).

Each transaction's printed description is read in two steps.

1. **Parse** (`parse`), by code: how it was paid (`channel`) and the parts the bank adds around the
   merchant, for the formats of UAE and Indian banks:
   - ATM: `ATM`, `ATW`, `NWD`, `EAW`, "CASH WITHDRAWAL". The merchant is "ATM".
   - UPI: `UPI/<ref>/<payee>/<vpa>/<bank>` and the other orders banks print. The VPA
     (`name@handle`), the reference and the payee; bank names, IFSC codes and notes ("Payment from
     Ph") are left out. With no payee, a VPA made only of letters names it (`swiggy@icici`).
   - NEFT, IMPS and RTGS: the reference (UTR) and the payee or sender, without IFSC codes, masked
     account numbers, bank names and markers (`BY TRANSFER`, `MMT`, `INB`, `P2A`, …).
   - POS: a `POS`/`PURCHASE`/`ECOM` prefix, then the card network's "merchant city country":
     the card's digits, dates and times are left out, then a country code at the end and a city
     before it. A description without a prefix that ends the same way (as card statements print
     it) is a POS payment too.
   Anything else keeps its text, without codes, as the merchant text.
2. **Name** (`name_rows`): the merchant text → the merchant's name and location. The first of
   these that knows it wins:
   1. the brand list (`schemas/merchants/v<n>/rules.json`), with its mall and area abbreviations
      ("MOE" is Mall of the Emirates);
   2. the user's cache (`merchant_aliases`), filled from their earlier AI answers. Per user
      (S-36.7): a transfer's text is the name of someone the user paid;
   3. one batched `merchant` AI call (up to `BATCH_SIZE` texts a call), whose answers are written
      to the cache, so each text is asked about once. Only the merchant text (and the city,
      country and channel) is sent, never the whole description, its numbers or the amount;
   4. the text itself, tidied (`MerchantSource.TEXT`), when the AI call failed or wasn't made. A
      later run asks again.

The AI call is best effort: if it fails, the error's class name is logged and the rows keep the
tidied text. Running it again on the same rows sets the same columns and adds no rows. Descriptions
are document content: never log them.
"""

import json
import logging
import re
import string
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Stage, get_settings
from app.llm.base import JsonSchema, LLMConfigError, LLMError
from app.llm.router import CallContext, get_provider
from app.models import Channel, MerchantAlias, MerchantSource, Statement, Transaction

log = logging.getLogger(__name__)

PROMPT_DIR = Path("merchants") / "v1"
PROMPT_VERSION = "merchants/v1"
SCHEMA_NAME = "merchant"
BATCH_SIZE = 100
PATTERN_MAX = 255
TEXT_MAX = 120  # the most of a merchant text sent to the model
NAME_MAX = 255
REF_MAX = 64
ATM_NAME = "ATM"

_NOT_WORD = re.compile(r"[^\w]+")


def normalise(text: str) -> str:
    """The cache key for a merchant text: Unicode-normalised, lower case, punctuation as spaces,
    words with three or more digits (store and terminal numbers) left out, spaces collapsed, cut
    to 255 characters. "CARREFOUR-MOE 0042" → "carrefour moe"; "7-ELEVEN" → "7 eleven"."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = _NOT_WORD.sub(" ", text).replace("_", " ")
    words = [w for w in text.split() if sum(c.isdigit() for c in w) < 3]
    return " ".join(words)[:PATTERN_MAX].strip()


# --- the rules file and the prompt -------------------------------------------------------------


@dataclass(frozen=True)
class Named:
    """A brand, location or city and its keywords, each as its normalised words."""

    name: str
    keywords: tuple[tuple[str, ...], ...]
    country: str | None = None  # cities only


@dataclass(frozen=True)
class Rules:
    brands: tuple[Named, ...]
    locations: tuple[Named, ...]
    cities: tuple[Named, ...]
    countries: dict[str, str]  # a printed code, lower case ("are") → its ISO code ("AE")


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    items: str
    schema: JsonSchema
    rules: Rules


def _named(entries: list[dict[str, Any]]) -> tuple[Named, ...]:
    return tuple(
        Named(
            name=entry["name"],
            keywords=tuple(tuple(normalise(k).split()) for k in entry["keywords"] if normalise(k)),
            country=entry.get("country"),
        )
        for entry in entries
    )


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The merchant prompt files and rules in `<schemas_path>/merchants/v1/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        rules = json.loads((folder / "rules.json").read_text(encoding="utf-8"))
        return Prompt(
            system=(folder / "prompt.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            items=(folder / "items.md").read_text(encoding="utf-8").strip(),
            schema=json.loads((folder / "schema.json").read_text(encoding="utf-8")),
            rules=Rules(
                brands=_named(rules["brands"]),
                locations=_named(rules["locations"]),
                cities=_named(rules["cities"]),
                countries={
                    code.casefold(): iso
                    for iso, codes in rules["countries"].items()
                    for code in codes
                },
            ),
        )
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise LLMConfigError(
            f"could not read the merchant prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def _has_words(words: Sequence[str], keyword: Sequence[str]) -> bool:
    n = len(keyword)
    return any(tuple(words[i : i + n]) == tuple(keyword) for i in range(len(words) - n + 1))


def find(text: str, entries: Sequence[Named]) -> Named | None:
    """The first entry with a keyword among the words of `text` (whole words, in order)."""
    words = normalise(text).split()
    if not words:
        return None
    for entry in entries:
        if any(_has_words(words, keyword) for keyword in entry.keywords):
            return entry
    return None


# --- parsing a description ---------------------------------------------------------------------


@dataclass(frozen=True)
class Parsed:
    """What code reads from a description. `text` is the merchant or payee part, as printed (in
    capitals, codes left out), or None when there is none."""

    channel: Channel | None = None
    text: str | None = None
    city: str | None = None
    country: str | None = None
    vpa: str | None = None
    reference: str | None = None


_ATM = re.compile(r"^(ATM|ATW|NWD|EAW)\b|\bATM\b|\bCASH (WDL|WITHDRAWAL|WITHDRAWL)\b")
_UPI = re.compile(r"\bUPI")
_TRANSFER = re.compile(r"\b(NEFT|IMPS|RTGS)\b")
_POS = re.compile(
    r"^(POS|PUR|PURCHASE|ECOM|CARD PURCHASE|DEBIT CARD PURCHASE|DEBIT CARD)\b|\b(POS|ECOM)\b"
)

_VPA = re.compile(r"\b[A-Za-z0-9][A-Za-z0-9._]{1,}@[A-Za-z][A-Za-z0-9]{1,}\b")
_IFSC = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_MASKED = re.compile(r"^[0-9]*[X*]{2,}[0-9X*]*[0-9][0-9X*]*$|^[0-9]*[X*]{3,}$")
_DATE = re.compile(
    r"^[0-9]{1,4}[/.\-][0-9]{1,2}([/.\-][0-9]{1,4})?$|^[0-9]{1,2}[A-Z]{3}[0-9]{2,4}$"
)
_TIME = re.compile(r"^[0-9]{1,2}:[0-9]{2}(:[0-9]{2})?$")
_CARD_NO = re.compile(r"^NO\.?[0-9X*]")
_SPLIT = re.compile(r"[/\-:|*\\]+")
_CARD_SPLIT = re.compile(r"[\s/*|\\]+|(?<=[A-Za-z])-(?=[A-Za-z])")
# Dates and times inside a description ("15-05-2026", "12:34:56"): taken out before splitting.
_DATES_IN_TEXT = re.compile(
    r"(?<![0-9])[0-9]{1,4}[/.\-][0-9]{1,2}[/.\-][0-9]{1,4}(?![0-9])"
    r"|(?<![0-9])[0-9]{1,2}:[0-9]{2}(:[0-9]{2})?(?![0-9])"
)
_STRIP = ".,;:#()[]{}'\"…"

# An instalment's number ("EPP 03/12", "3 OF 12"): not part of the merchant's name.
_INSTALMENT_NO = re.compile(r"(?<![0-9])[0-9]{1,2} ?(?:/|OF) ?[0-9]{1,3}(?![0-9])", re.IGNORECASE)
# fmt: off
# Words that only say how a payment was made, never who it was to.
_MARKERS = frozenset(
    {
        "UPI", "UPIOUT", "UPIIN", "UPIAR", "NEFT", "IMPS", "RTGS", "CR", "DR", "MMT", "INB",
        "BY", "TO", "FROM", "TRANSFER", "TRF", "TRNSFR", "P2M", "P2A", "P2P", "IB", "BIL", "ONL",
        "INF", "RRN", "UTR", "REF", "NO", "TXN", "IN", "OUT", "FT", "MOB", "MB", "NET",
        "NETBANKING", "BANKING", "INWARD", "OUTWARD", "REMITTANCE",
    }
)
# Prefix words of a card payment, before the merchant.
_POS_MARKERS = frozenset(
    {
        "POS", "PUR", "PURCHASE", "PURCH", "TXN", "TRX", "CARD", "NO", "DEBIT", "CREDIT", "VISA",
        "MASTERCARD", "MC", "RUPAY", "ECOM", "SALE", "AT", "INTL", "INTERNATIONAL",
        "CONTACTLESS", "PRCH",
    }
)
# Bank short names printed in UPI and transfer descriptions (never a payee there).
_BANKS = frozenset(
    {
        "HDFC", "ICICI", "SBI", "SBIN", "AXIS", "UTIB", "KOTAK", "KKBK", "YESB", "YES", "PNB",
        "PUNB", "BOB", "BARB", "IDFC", "IDFB", "IDBI", "INDUSIND", "INDB", "CITI", "CITIBANK",
        "HSBC", "CANARA", "CNRB", "UBIN", "IOBA", "FDRL", "FEDERAL", "AIRP", "RBL", "RATN", "AUBL",
        "ENBD", "ADCB", "FAB", "NBD", "MASHREQ", "DIB", "ADIB", "RAKBANK", "CBD",
    }
)
# fmt: on
# Notes a payer types or a UPI app adds: never the payee.
_NOTE = re.compile(
    r"^(PAYMENT|PAY|PAID|SENT|NA|N A|NIL|NONE|NO REMARKS?|REMARKS?|COLLECT|REQUEST|ORDER|OID|"
    r"TRANSFER|FUND TRANSFER|SELF|UPI INTENT|INTENT|QR|PAYMENT FROM PH.*|PAYMENT FROM .*|"
    r"PAYMENT FOR .*|PAYMENT ON .*|PAY TO .*|SENT USING .*|SENT VIA .*|PAID VIA .*|"
    r"PAID USING .*)$"
)


def _clean(token: str) -> str:
    return token.strip(_STRIP).upper()


def is_code(token: str) -> bool:
    """A reference, card or account number, IFSC code, date or time: never part of a name."""
    t = _clean(token)
    if not t:
        return True
    digits = sum(c.isdigit() for c in t)
    letters = sum(c.isalpha() for c in t)
    return (
        (letters == 0 and digits >= 3)
        or digits >= 6
        or bool(_IFSC.match(t) or _MASKED.match(t) or _DATE.match(t) or _TIME.match(t))
        or bool(_CARD_NO.match(t))
    )


def _reference(tokens: Sequence[str]) -> str | None:
    """The first reference-like token: six or more digits, not a card or account number, an IFSC
    code or a date."""
    for token in tokens:
        t = _clean(token)
        if _IFSC.match(t) or _MASKED.match(t) or _DATE.match(t):
            continue
        if sum(c.isdigit() for c in t) >= 6:
            return t[:REF_MAX]
    return None


def _tail(
    words: list[str], raw: str, rules: Rules, *, any_country: bool
) -> tuple[list[str], str | None, str | None, bool]:
    """Take a country code and a city off the end of `words`. A country code counts when
    `any_country` (the description said it's a card payment), or a known city is printed before
    it, or the bank padded it with spaces (card networks print fixed-width fields). Returns the
    words left, the city's name, the country's ISO code and whether a country code was taken."""
    country: str | None = None
    took_country = False
    if len(words) >= 2:
        last = _clean(words[-1]).casefold()
        iso = rules.countries.get(last)
        if iso is not None:
            city_before = _city_at_end(words[:-1], rules) is not None
            padded = re.search(r"\s{2,}" + re.escape(words[-1]) + r"\s*$", raw) is not None
            if any_country or city_before or padded:
                country, took_country = iso, True
                words = words[:-1]
    city: str | None = None
    found = _city_at_end(words, rules)
    if found is not None:
        entry, size = found
        if len(words) > size:  # a city alone is the merchant's name, not its city
            city = entry.name
            country = country or entry.country
            words = words[:-size]
    return words, city, country, took_country


def _city_at_end(words: Sequence[str], rules: Rules) -> tuple[Named, int] | None:
    for size in (3, 2, 1):
        if len(words) < size:
            continue
        tail = tuple(normalise(" ".join(words[-size:])).split())
        if len(tail) != size:
            continue
        for entry in rules.cities:
            if tail in entry.keywords:
                return entry, size
    return None


def _segments(text: str) -> list[str]:
    return [s.strip() for s in _SPLIT.split(text) if s.strip()]


def _payee(segments: Sequence[str]) -> str | None:
    """The first segment that names someone: not a code, a marker, a bank or a note."""
    for segment in segments:
        if _NOTE.match(" ".join(_clean(w) for w in segment.split())):
            continue
        words = [w for w in segment.split() if not is_code(w)]
        words = [w for w in words if _clean(w) not in _MARKERS] if len(words) > 1 else words
        if not words or all(_clean(w) in _MARKERS for w in words):
            continue
        text = " ".join(_clean(w) for w in words)
        if sum(c.isalpha() for c in text) < 2:
            continue
        if text in _BANKS or "BANK" in text.split() or _NOTE.match(text):
            continue
        return text
    return None


def _from_vpa(vpa: str) -> str | None:
    """A VPA's name part, when it is only letters (`swiggy.in@axisbank` → "SWIGGY IN"); a phone
    number or a QR code's id names no one."""
    local = vpa.split("@", 1)[0]
    words = [w for w in re.split(r"[._]+", local) if w]
    if not words or not all(w.isalpha() for w in words):
        return None
    return " ".join(words).upper()


def _transfer(raw: str, channel: Channel) -> Parsed:
    """UPI, NEFT, IMPS and RTGS: the payee (or sender), the reference and, for UPI, the VPA."""
    vpa_match = _VPA.search(raw) if channel == Channel.UPI else None
    vpa = vpa_match.group(0).lower() if vpa_match else None
    rest = raw.replace(vpa_match.group(0), "/") if vpa_match else raw
    segments = _segments(rest)
    tokens = [w for s in segments for w in s.split()]
    text = _payee(segments)
    if text is None and vpa is not None:
        text = _from_vpa(vpa)
    return Parsed(
        channel=channel,
        text=text,
        vpa=vpa[:NAME_MAX] if vpa else None,
        reference=_reference(tokens),
    )


def _card(raw: str, rules: Rules, *, prefixed: bool) -> Parsed:
    """A card payment ("POS 4821 CARREFOUR MOE DUBAI AE"), or any other description: its codes
    left out, and a country and city taken off the end."""
    raw = _INSTALMENT_NO.sub(" ", raw)
    words = [w for w in _CARD_SPLIT.split(raw) if w and not is_code(w)]
    if prefixed:
        while words and _clean(words[0]) in _POS_MARKERS:
            words = words[1:]
    words, city, country, took_country = _tail(words, raw, rules, any_country=prefixed)
    text = " ".join(_clean(w) for w in words if _clean(w)) or None
    channel = Channel.POS if prefixed or took_country else None
    return Parsed(channel=channel, text=text, city=city, country=country)


def parse(description: str | None, rules: Rules) -> Parsed:
    """Read a description's channel and merchant parts (see the module's docstring)."""
    if not description or not description.strip():
        return Parsed()
    raw = _DATES_IN_TEXT.sub(" ", unicodedata.normalize("NFKC", description))
    upper = raw.upper()
    if _ATM.search(upper):
        card = _card(raw.replace("-", " "), rules, prefixed=True)  # "NWD-…-SPCNA123-MUMBAI"
        return Parsed(channel=Channel.ATM, city=card.city, country=card.country)
    if _UPI.search(upper):
        return _transfer(raw, Channel.UPI)
    transfer = _TRANSFER.search(upper)
    if transfer is not None:
        return _transfer(raw, Channel(transfer.group(1).lower()))
    return _card(raw, rules, prefixed=_POS.search(upper) is not None)


# --- naming the merchant -----------------------------------------------------------------------


@dataclass(frozen=True)
class Found:
    merchant: str | None
    location: str | None
    source: MerchantSource


def tidy(text: str) -> str:
    """The text as a name, when nothing knows the merchant: "CARREFOUR MOE" → "Carrefour Moe"."""
    return string.capwords(text.casefold())[:NAME_MAX]


def without(text: str, location: Named | None) -> str:
    """`text` without the words of the location found in it, so a tidied name doesn't repeat it:
    "CAFE NERO JBR" → "CAFE NERO" (Jumeirah Beach Residence is shown as its location)."""
    if location is None:
        return text
    words = text.split()
    normal = [normalise(w) for w in words]
    for keyword in location.keywords:
        n = len(keyword)
        for i in range(len(words) - n + 1):
            if tuple(normal[i : i + n]) == keyword and len(words) > n:
                return " ".join(words[:i] + words[i + n :])
    return text


def by_rule(parsed: Parsed, rules: Rules) -> Found | None:
    """The merchant from the rules alone: an ATM, or a brand on the list."""
    location = find(parsed.text, rules.locations) if parsed.text else None
    place = location.name if location is not None else None
    if parsed.channel == Channel.ATM:
        return Found(ATM_NAME, None, MerchantSource.RULE)
    if not parsed.text:
        return Found(None, None, MerchantSource.NONE)
    # The city too: "FLY DUBAI" loses "DUBAI" to the city, but is still flydubai.
    brand = find(parsed.text, rules.brands) or (
        find(f"{parsed.text} {parsed.city}", rules.brands) if parsed.city else None
    )
    if brand is not None:
        return Found(brand.name, place, MerchantSource.RULE)
    if not normalise(parsed.text):
        return Found(None, None, MerchantSource.NONE)
    return None


def item_line(parsed: Parsed) -> str:
    """One item for the model: the merchant text, with the city, country and channel if known."""
    text = " ".join((parsed.text or "").split())[:TEXT_MAX]
    hints = [h for h in (parsed.city, parsed.country, parsed.channel) if h]
    return f"{text} | {', '.join(str(h) for h in hints)}" if hints else text


def build_request(prompt: Prompt, items: Sequence[str]) -> tuple[str, str, JsonSchema]:
    """System prompt, user message and schema for one batch; items are numbered from 1."""
    lines = "\n".join(f"{n}: {item}" for n, item in enumerate(items, start=1))
    user = (
        prompt.user.replace("{count}", str(len(items)))
        + "\n\n"
        + prompt.items.replace("{items}", lines)
    )
    return prompt.system, user, json.loads(json.dumps(prompt.schema))


def _name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())[:NAME_MAX]
    return value or None


def read_answer(answer: dict[str, Any], patterns: Sequence[str]) -> dict[str, Found]:
    """Pattern → the model's merchant and location. Unknown item numbers are ignored; the first
    answer for an item wins."""
    out: dict[str, Found] = {}
    for entry in answer.get("items", []):
        item = entry.get("item")
        if not isinstance(item, int) or not 1 <= item <= len(patterns):
            continue
        merchant = _name(entry.get("name"))
        location = _name(entry.get("location")) if merchant is not None else None
        source = MerchantSource.AI if merchant is not None else MerchantSource.NONE
        out.setdefault(patterns[item - 1], Found(merchant, location, source))
    return out


def ask_model(
    asks: dict[str, Parsed],
    *,
    user_id: uuid.UUID,
    document_id: uuid.UUID | None,
) -> dict[str, Found]:
    """Ask the merchant stage about each pattern (one item per pattern) in batches of
    `BATCH_SIZE`; a batch that fails is skipped (its rows keep the tidied text)."""
    prompt = load_prompt(get_settings().schemas_path)
    context = CallContext(user_id=user_id, document_id=document_id, prompt_version=PROMPT_VERSION)
    patterns = sorted(asks)
    out: dict[str, Found] = {}
    for start in range(0, len(patterns), BATCH_SIZE):
        batch = patterns[start : start + BATCH_SIZE]
        system, user, schema = build_request(prompt, [item_line(asks[p]) for p in batch])
        try:
            answer, _ = get_provider(Stage.MERCHANT).complete_structured(
                system,
                [{"role": "user", "content": user}],
                [],
                schema,
                SCHEMA_NAME,
                context=context,
            )
        except LLMError as exc:
            log.warning(
                "merchants: AI call for %d text(s) failed (%s); kept as printed",
                len(batch),
                type(exc).__name__,
            )
            continue
        out.update(read_answer(answer, batch))
    return out


def remember(db: Session, user_id: uuid.UUID, answers: dict[str, Found]) -> None:
    """Write AI answers to the user's cache, in `db` (scoped to the user). A pattern already
    cached keeps its first answer."""
    if not answers:
        return
    rows = [
        {
            "user_id": user_id,
            "pattern": pattern,
            "merchant": found.merchant,
            "location": found.location,
            "prompt_version": PROMPT_VERSION,
        }
        for pattern, found in answers.items()
    ]
    db.execute(insert(MerchantAlias).values(rows).on_conflict_do_nothing())


# --- rows --------------------------------------------------------------------------------------


@dataclass
class Result:
    """How many rows got their merchant from each source."""

    by_source: dict[str, int] = field(default_factory=dict)
    asked: int = 0  # distinct texts sent to the model


def _set(row: Transaction, parsed: Parsed, found: Found, rule_location: str | None) -> None:
    row.channel = parsed.channel.value if parsed.channel is not None else None
    row.merchant = found.merchant
    row.merchant_location = (rule_location or found.location) if found.merchant else None
    row.merchant_city = parsed.city
    row.merchant_country = parsed.country
    row.merchant_source = found.source.value
    row.upi_vpa = parsed.vpa
    row.channel_ref = parsed.reference


def name_rows(
    db: Session,
    user_id: uuid.UUID,
    rows: Sequence[Transaction],
    *,
    document_id: uuid.UUID | None = None,
    use_ai: bool = True,
) -> Result:
    """Set the channel and merchant columns of `rows` (of `user_id`, in `db`, a session scoped
    to that user) from their descriptions. The caller commits."""
    result = Result()
    if not rows:
        return result
    rules = load_prompt(get_settings().schemas_path).rules
    parsed = {row.id: parse(row.description_raw, rules) for row in rows}
    found: dict[uuid.UUID, Found] = {}
    patterns: dict[uuid.UUID, str] = {}
    for row in rows:
        hit = by_rule(parsed[row.id], rules)
        if hit is not None:
            found[row.id] = hit
        else:
            patterns[row.id] = normalise(parsed[row.id].text or "")

    known: dict[str, Found] = {}
    wanted = set(patterns.values())
    if wanted:
        aliases = select(MerchantAlias).where(
            MerchantAlias.user_id == user_id, MerchantAlias.pattern.in_(wanted)
        )
        for alias in db.scalars(aliases):
            source = MerchantSource.ALIAS if alias.merchant else MerchantSource.NONE
            known[alias.pattern] = Found(alias.merchant, alias.location, source)
    asks = {pattern: parsed[row_id] for row_id, pattern in patterns.items() if pattern not in known}
    if asks and use_ai:
        result.asked = len(asks)
        answers = ask_model(asks, user_id=user_id, document_id=document_id)
        remember(db, user_id, answers)
        known.update(answers)

    for row in rows:
        p = parsed[row.id]
        hit = found.get(row.id)
        location = find(p.text, rules.locations) if p.text else None
        if hit is None:
            hit = known.get(patterns[row.id]) or Found(
                tidy(without(p.text or "", location)), None, MerchantSource.TEXT
            )
        _set(row, p, hit, location.name if location is not None else None)
        result.by_source[hit.source.value] = result.by_source.get(hit.source.value, 0) + 1
    db.flush()
    return result


def name_statement(
    db: Session,
    statement: Statement,
    *,
    document_id: uuid.UUID | None = None,
    use_ai: bool = True,
    only_missing: bool = False,
) -> Result:
    """Name the merchants of a statement's transactions (only those not named yet, or named from
    their text alone, if `only_missing`)."""
    query = select(Transaction).where(
        Transaction.statement_id == statement.id, Transaction.user_id == statement.user_id
    )
    if only_missing:
        query = query.where(
            or_(
                Transaction.merchant_source.is_(None),
                Transaction.merchant_source == MerchantSource.TEXT.value,
            )
        )
    rows = db.scalars(query.order_by(Transaction.row_no)).all()
    result = name_rows(
        db, statement.user_id, rows, document_id=document_id or statement.document_id, use_ai=use_ai
    )
    log.info("merchants: statement %s: %s, %d asked", statement.id, result.by_source, result.asked)
    return result
