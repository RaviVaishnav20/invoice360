"""What the user says a file is (S-34.21, architecture §4.1).

The user picks it on the Upload screen, for the whole batch, or later with "Read again as…" in the
document's panel. It is saved on the document as `user_kind`; None is "Detect automatically".

- A **statement** or a **contract** skips the triage call: the user's word is taken, and the
  document goes straight to its own reading (`SKIPS_TRIAGE`).
- Any other kind is passed to triage, which follows it unless the file clearly isn't that kind.
  When triage's `doc_kind` doesn't `fit` the kind, the document goes to `needs_review` with
  `mismatch_reason`, and the user picks: read it as what it looks like (`family_of` its
  `doc_kind`), or keep their kind.

`investment` is stored and accepted by the database, but not offered (`OFFERED`) until its reading
is built (S-34.22).
"""

from enum import StrEnum

# Triage's kinds of document that record spending (`schemas/triage/v7/schema.json`).
SPENDING_KINDS = frozenset(
    {
        "tax_invoice",
        "receipt",
        "order_confirmation",
        "order_screenshot",
        "payment_proof",
        "flight_ticket",
        "hotel_booking",
        "refund",
        "subscription",
    }
)
STATEMENT_KINDS = frozenset({"bank_statement", "card_statement"})
CONTRACT = "contract"
TRAVEL_RECORD = "travel_record"
NOT_A_BILL = "not_a_bill"

# Set in a document's stored triage: read as the user said, with no call (`skipped`), or its kind
# doesn't fit what the user said (`kind_mismatch`).
SKIPPED = "skipped"
KIND_MISMATCH = "kind_mismatch"


class UserKind(StrEnum):
    INVOICE = "invoice"
    STATEMENT = "statement"
    INVESTMENT = "investment"
    TRAVEL = "travel"
    CONTRACT = "contract"
    OTHER = "other"


# The kinds the user can pick, in the order they are shown. Investment joins with S-34.22.
OFFERED: tuple[UserKind, ...] = (
    UserKind.INVOICE,
    UserKind.STATEMENT,
    UserKind.TRAVEL,
    UserKind.CONTRACT,
    UserKind.OTHER,
)

# How each kind is named in a sentence (sentence case, with its article).
IN_A_SENTENCE: dict[UserKind, str] = {
    UserKind.INVOICE: "an invoice or receipt",
    UserKind.STATEMENT: "a bank or card statement",
    UserKind.INVESTMENT: "an investment statement",
    UserKind.TRAVEL: "a flight or travel document",
    UserKind.CONTRACT: "a contract",
    UserKind.OTHER: "something other than a bill",
}

# The doc_kind a kind that skips triage is read as. A statement starts as a bank statement and
# becomes a card statement once its account turns out to be a credit card's
# (`app.pipeline.statement`).
SKIPS_TRIAGE: dict[UserKind, str] = {
    UserKind.STATEMENT: "bank_statement",
    UserKind.CONTRACT: CONTRACT,
}

# The doc_kinds triage may answer for each kind it is told, without it being a mismatch.
_FITS: dict[UserKind, frozenset[str]] = {
    UserKind.INVOICE: SPENDING_KINDS,
    UserKind.TRAVEL: SPENDING_KINDS | {TRAVEL_RECORD},
    UserKind.OTHER: frozenset({NOT_A_BILL}),
}

# What a doc_kind looks like, in a sentence.
_LOOKS_LIKE: dict[str, str] = {
    "bank_statement": "a bank statement",
    "card_statement": "a card statement",
    CONTRACT: "a contract",
    TRAVEL_RECORD: "a travel document with no price",
}


def offered(kind: str | None) -> UserKind | None:
    """`kind` as a UserKind the user may pick; None for "Detect automatically" (None or "auto").
    Raises ValueError for anything else."""
    if kind is None or kind == "auto":
        return None
    value = UserKind(kind)
    if value not in OFFERED:
        raise ValueError(kind)
    return value


def fits(kind: UserKind, doc_kind: str) -> bool:
    """True when triage's `doc_kind` agrees with what the user said the file is."""
    if kind in SKIPS_TRIAGE:
        return True  # never asked
    return doc_kind in _FITS.get(kind, frozenset())


def family_of(doc_kind: str | None) -> UserKind | None:
    """The kind the user would pick for a document of `doc_kind`; None when unknown."""
    if doc_kind in STATEMENT_KINDS:
        return UserKind.STATEMENT
    if doc_kind == CONTRACT:
        return UserKind.CONTRACT
    if doc_kind == TRAVEL_RECORD or doc_kind in ("flight_ticket", "hotel_booking"):
        return UserKind.TRAVEL
    if doc_kind in SPENDING_KINDS:
        return UserKind.INVOICE
    if doc_kind == NOT_A_BILL:
        return UserKind.OTHER
    return None


def mismatch_reason(kind: UserKind, doc_kind: str, not_a_bill_reason: str | None) -> str:
    """What the review screen says when triage's `doc_kind` doesn't fit the user's kind."""
    said = f"You said this is {IN_A_SENTENCE[kind]}"
    if doc_kind == NOT_A_BILL:
        what = (not_a_bill_reason or "").strip().rstrip(".")
        return f"{said}, but it doesn't look like one" + (f": {what}." if what else ".")
    if kind == UserKind.OTHER:
        return f"{said}, but it looks like a bill."
    return f"{said}, but it looks like {_LOOKS_LIKE.get(doc_kind, 'something else')}."
