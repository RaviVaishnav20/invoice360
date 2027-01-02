"""The invoice list API: filters, search, sorting, pagination, the review count, isolation (S-8.1),
the documents that stopped before an invoice was made (S-34.6), and categories named as the
Overview names them (S-35.8).

Invoices are inserted directly as rows; no pipeline or AI service is involved.
"""

import datetime as dt
import time
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import (
    Category,
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    Merchant,
    Statement,
    User,
)
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in

S = DocumentStatus


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def merchant(db: Session, name: str, country: str | None = "AE") -> uuid.UUID:
    row = Merchant(name=name, normalised_name=name.lower(), country=country)
    db.add(row)
    db.commit()
    return row.id


def category(name: str, parent: uuid.UUID | None = None) -> uuid.UUID:
    """The category `name` under `parent` (top level when None), added once."""
    with system_session() as system:
        found = system.query(Category).filter_by(name=name, parent_id=parent).one_or_none()
        if found is None:
            found = Category(parent_id=parent, name=name, default_purchase_nature="consumable")
            system.add(found)
            system.commit()
        return found.id


def add_invoices(user_id: uuid.UUID, rows: list[dict[str, Any]]) -> list[uuid.UUID]:
    """One document + invoice per row, inserted as the user in one transaction. A row's
    `category` is a top-level category holding its one line; `lines` gives (category id,
    amount) pairs instead."""
    lines_of = [
        row.get("lines")
        or ([(category(row["category"]), row.get("total") or 1)] if row.get("category") else [])
        for row in rows
    ]
    ids: list[uuid.UUID] = []
    with user_session(user_id) as db:
        for row in rows:
            document = Document(
                user_id=user_id,
                source_channel=row.get("source", "upload"),
                original_filename="bill.jpg",
                mime="image/jpeg",
                size_bytes=1,
                sha256=uuid.uuid4().hex * 2,
                status=row.get("status", S.PROCESSED),
            )
            db.add(document)
            db.flush()
            invoice = Invoice(
                user_id=user_id,
                document_id=document.id,
                merchant_id=row.get("merchant_id"),
                date=row.get("date"),
                country=row.get("country", "AE"),
                currency=row.get("currency", "AED"),
                grand_total=row.get("total"),
                # As the save stage stores it (S-12.2): an AED total is its own AED amount.
                grand_total_aed=row.get(
                    "total_aed",
                    row.get("total") if row.get("currency", "AED") == "AED" else None,
                ),
                invoice_no=row.get("invoice_no"),
                order_no=row.get("order_no"),
            )
            db.add(invoice)
            db.flush()
            for line_no, (category_id, amount) in enumerate(lines_of[len(ids)], start=1):
                db.add(
                    LineItem(
                        user_id=user_id,
                        invoice_id=invoice.id,
                        line_no=line_no,
                        description_raw=f"item {line_no}",
                        line_total=Decimal(amount),
                        category_id=category_id,
                    )
                )
            ids.append(invoice.id)
        db.commit()
    return ids


@pytest.fixture
def sample(db: Session, asha: User) -> dict[str, uuid.UUID]:
    """Five invoices across merchants, countries, categories and statuses."""
    carrefour = merchant(db, "Carrefour")
    lulu = merchant(db, "Lulu Hypermarket")
    bigbasket = merchant(db, "BigBasket", "IN")
    ids = add_invoices(
        asha.id,
        [
            {
                "merchant_id": carrefour,
                "date": dt.date(2026, 1, 5),
                "total": Decimal("120.50"),
                "category": "grocery",
                "invoice_no": "INV-100",
            },
            {
                "merchant_id": carrefour,
                "date": dt.date(2026, 2, 10),
                "total": Decimal("80.00"),
                "category": "grocery",
                "status": S.NEEDS_REVIEW,
            },
            {
                "merchant_id": lulu,
                "date": dt.date(2026, 3, 1),
                "total": Decimal("999.99"),
                "category": "electronics",
                "order_no": "ORD-7_7",
            },
            {
                "merchant_id": bigbasket,
                "date": dt.date(2026, 2, 20),
                "total": Decimal("1500.00"),
                "total_aed": Decimal("66.15"),
                "country": "IN",
                "currency": "INR",
                "category": "grocery",
                "status": S.NEEDS_REVIEW,
            },
            {"date": None, "total": None, "category": None},
        ],
    )
    return {
        "carrefour": carrefour,
        "lulu": lulu,
        "bigbasket": bigbasket,
        "jan": ids[0],
        "feb": ids[1],
        "mar": ids[2],
        "inr": ids[3],
        "blank": ids[4],
    }


def ids_of(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def test_lists_newest_date_first_with_columns(
    client: TestClient, sample: dict[str, uuid.UUID]
) -> None:
    response = client.get("/invoices")
    body = response.json()
    assert ids_of(response) == [
        str(sample[k]) for k in ("mar", "inr", "feb", "jan", "blank")
    ]  # no date: last
    assert body["total"] == 5
    assert body["needs_review_count"] == 2
    first = body["items"][0]
    assert first["merchant"] == "Lulu Hypermarket"
    assert first["country"] == "AE"
    assert first["category"] == "electronics"
    assert first["currency"] == "AED"
    assert first["grand_total"] == "999.99"  # a string, never a float
    assert first["status"] == "processed"
    assert first["source"] == "upload"


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"date_from": "2026-02-01"}, ["mar", "inr", "feb"]),
        ({"date_to": "2026-02-10"}, ["feb", "jan"]),
        ({"date_from": "2026-02-01", "date_to": "2026-02-28"}, ["inr", "feb"]),
        ({"country": "in"}, ["inr"]),
        ({"category": "grocery"}, ["inr", "feb", "jan"]),
        ({"category": ["grocery", "electronics"]}, ["mar", "inr", "feb", "jan"]),
        ({"status": "needs_review"}, ["inr", "feb"]),
        ({"q": "carre"}, ["feb", "jan"]),
        ({"q": "inv-100"}, ["jan"]),
        ({"q": "7_7"}, ["mar"]),
        ({"q": "7%7"}, []),  # wildcards are literal
        ({"q": "   "}, ["mar", "inr", "feb", "jan", "blank"]),
        # Filters combine with AND.
        ({"category": "grocery", "status": "needs_review", "country": "AE"}, ["feb"]),
        ({"q": "carrefour", "date_from": "2026-02-01"}, ["feb"]),
        ({"category": "electronics", "status": "needs_review"}, []),
    ],
)
def test_filters(
    client: TestClient,
    sample: dict[str, uuid.UUID],
    params: dict[str, Any],
    expected: list[str],
) -> None:
    response = client.get("/invoices", params=params)
    assert ids_of(response) == [str(sample[k]) for k in expected]
    assert response.json()["total"] == len(expected)
    assert response.json()["needs_review_count"] == 2  # not narrowed by filters


def test_merchant_filter(client: TestClient, sample: dict[str, uuid.UUID]) -> None:
    one = client.get("/invoices", params={"merchant_id": str(sample["carrefour"])})
    assert ids_of(one) == [str(sample["feb"]), str(sample["jan"])]
    two = client.get(
        "/invoices",
        params={"merchant_id": [str(sample["carrefour"]), str(sample["bigbasket"])]},
    )
    assert ids_of(two) == [str(sample[k]) for k in ("inr", "feb", "jan")]


@pytest.mark.parametrize(
    ("sort", "order", "expected"),
    [
        ("date", "asc", ["jan", "feb", "inr", "mar", "blank"]),
        # By the AED amount: INR 1,500 is AED 66.15, the smallest.
        ("total", "desc", ["mar", "jan", "feb", "inr", "blank"]),
        ("total", "asc", ["inr", "feb", "jan", "mar", "blank"]),
        ("merchant", "asc", ["inr", "feb", "jan", "mar", "blank"]),
    ],
)
def test_sorting(
    client: TestClient,
    sample: dict[str, uuid.UUID],
    sort: str,
    order: str,
    expected: list[str],
) -> None:
    response = client.get("/invoices", params={"sort": sort, "order": order})
    ids = ids_of(response)
    # Ties (same merchant) fall back to newest saved; compare the deterministic part.
    if sort == "merchant":
        assert ids[0] == str(sample["inr"])
        assert set(ids[1:3]) == {str(sample["feb"]), str(sample["jan"])}
        assert ids[3:] == [str(sample["mar"]), str(sample["blank"])]
    else:
        assert ids == [str(sample[k]) for k in expected]


def test_pagination(client: TestClient, sample: dict[str, uuid.UUID]) -> None:
    page1 = client.get("/invoices", params={"limit": 2, "offset": 0}).json()
    page2 = client.get("/invoices", params={"limit": 2, "offset": 2}).json()
    page3 = client.get("/invoices", params={"limit": 2, "offset": 4}).json()
    assert page1["total"] == page2["total"] == page3["total"] == 5
    seen = [i["id"] for p in (page1, page2, page3) for i in p["items"]]
    assert len(seen) == 5 and len(set(seen)) == 5


def in_order(values: list[Any], order: str) -> bool:
    """True when `values` run in `order` with the blanks last (S-34.13)."""
    filled = [v for v in values if v is not None]
    if values != filled + [None] * (len(values) - len(filled)):
        return False
    return filled == sorted(filled, reverse=order == "desc")


SORT_FIELDS: dict[str, tuple[str, Any]] = {
    "date": ("date", str),
    "merchant": ("merchant", str.lower),
    "country": ("country", str),
    "category": ("category", str),
    "total": ("grand_total_aed", Decimal),
    "status": ("status", str),
    "source": ("source", str),
}


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", list(SORT_FIELDS))
def test_every_allowed_column_sorts_both_ways(
    client: TestClient, sample: dict[str, uuid.UUID], sort: str, order: str
) -> None:
    response = client.get("/invoices", params={"sort": sort, "order": order})
    assert response.status_code == 200
    field, read = SORT_FIELDS[sort]
    values = [None if i[field] is None else read(i[field]) for i in response.json()["items"]]
    assert len(values) == 5 and in_order(values, order)


def test_the_sort_runs_across_pages(client: TestClient, sample: dict[str, uuid.UUID]) -> None:
    pages = [
        client.get(
            "/invoices", params={"sort": "total", "order": "desc", "limit": 2, "offset": offset}
        ).json()["items"]
        for offset in (0, 2, 4)
    ]
    totals = [
        None if i["grand_total_aed"] is None else Decimal(i["grand_total_aed"])
        for p in pages
        for i in p
    ]
    assert len(totals) == 5 and in_order(totals, "desc")


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 101}, {"status": "nope"}, {"date_from": "x"}],
)
def test_rejects_bad_parameters(client: TestClient, params: dict[str, Any]) -> None:
    assert client.get("/invoices", params=params).status_code == 422


@pytest.mark.parametrize("params", [{"sort": "secret"}, {"sort": "total", "order": "up"}])
def test_an_unknown_sort_is_a_400(client: TestClient, params: dict[str, Any]) -> None:
    assert client.get("/invoices", params=params).status_code == 400


def test_facets(client: TestClient, sample: dict[str, uuid.UUID]) -> None:
    body = client.get("/invoices/facets").json()
    assert [m["name"] for m in body["merchants"]] == ["BigBasket", "Carrefour", "Lulu Hypermarket"]
    assert body["countries"] == ["AE", "IN"]
    assert body["categories"] == ["electronics", "grocery"]  # top-level category names


def test_category_is_the_top_level_one_holding_most_of_the_lines(
    client: TestClient, asha: User
) -> None:
    """S-35.8: the list names the Overview's top-level categories, rolled up from the lines."""
    food = category("Food")
    groceries = category("Groceries", food)
    home = category("Home")
    [mixed, rolled, blank] = add_invoices(
        asha.id,
        [
            {
                "date": dt.date(2026, 4, 1),
                "total": Decimal("100"),
                "lines": [(home, "30.00"), (groceries, "50.00"), (food, "20.00")],
            },
            {"date": dt.date(2026, 4, 2), "total": Decimal("10"), "lines": [(groceries, "10")]},
            {"date": dt.date(2026, 4, 3), "total": Decimal("5"), "lines": [(None, "5")]},
        ],
    )
    items = {i["id"]: i["category"] for i in client.get("/invoices").json()["items"]}
    # Food holds 70 of 100 across its sub-category and itself; Home only 30.
    assert items[str(mixed)] == "Food"
    assert items[str(rolled)] == "Food"
    assert items[str(blank)] is None
    assert client.get(f"/invoices/{mixed}").json()["category"] == "Food"

    # Found under every top-level category it has a line in, as the Overview counts it.
    assert ids_of(client.get("/invoices", params={"category": "Home"})) == [str(mixed)]
    assert set(ids_of(client.get("/invoices", params={"category": "Food"}))) == {
        str(mixed),
        str(rolled),
    }
    # Only top-level names are offered, never a sub-category or the reader's own labels.
    assert client.get("/invoices/facets").json()["categories"] == ["Food", "Home"]


def test_requires_sign_in() -> None:
    from app.main import app

    with TestClient(app) as anonymous:
        assert anonymous.get("/invoices").status_code == 401
        assert anonymous.get("/invoices/facets").status_code == 401


def test_another_users_invoices_are_invisible(
    db: Session, client: TestClient, sample: dict[str, uuid.UUID]
) -> None:
    bilal = make_user(db, email="bilal@example.com", name="Bilal")
    spar = merchant(db, "Spar")
    add_invoices(
        bilal.id,
        [{"merchant_id": spar, "date": dt.date(2026, 1, 1), "status": S.NEEDS_REVIEW}],
    )
    body = client.get("/invoices").json()
    assert body["total"] == 5
    assert body["needs_review_count"] == 2
    assert "Spar" not in [m["name"] for m in client.get("/invoices/facets").json()["merchants"]]
    assert client.get("/invoices", params={"merchant_id": str(spar)}).json()["total"] == 0
    with signed_in(bilal.email) as bilal_client:
        theirs = bilal_client.get("/invoices").json()
        assert theirs["total"] == 1
        assert theirs["items"][0]["merchant"] == "Spar"


def test_500_invoices_load_fast(db: Session, asha: User, client: TestClient) -> None:
    merchants = [merchant(db, f"Shop {n}") for n in range(25)]
    add_invoices(
        asha.id,
        [
            {
                "merchant_id": merchants[n % 25],
                "date": dt.date(2026, 1, 1) + dt.timedelta(days=n % 365),
                "total": Decimal(n) + Decimal("0.99"),
                "category": ("grocery", "dining", "fuel")[n % 3],
                "status": S.NEEDS_REVIEW if n % 10 == 0 else S.PROCESSED,
            }
            for n in range(500)
        ],
    )
    client.get("/invoices")  # warm up
    started = time.perf_counter()
    response = client.get(
        "/invoices", params={"category": "grocery", "q": "shop", "sort": "total", "limit": 100}
    )
    elapsed = time.perf_counter() - started
    assert response.status_code == 200
    assert response.json()["total"] == 167
    assert response.json()["needs_review_count"] == 50
    assert elapsed < 1.0, f"took {elapsed:.3f}s"


# --- Stopped documents (S-34.6) ---


def add_document(
    user_id: uuid.UUID,
    status: DocumentStatus,
    filename: str = "scan.pdf",
    *,
    created: dt.datetime | None = None,
    source_email: dict[str, Any] | None = None,
    statement: bool = False,
    merged_into: uuid.UUID | None = None,
) -> uuid.UUID:
    """A document with no invoice, as the user."""
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="gmail" if source_email else "upload",
            original_filename=filename,
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status=status,
            source_email=source_email,
            paused_stage="triage" if status == S.PAUSED else None,
            merged_into=merged_into,
        )
        if created is not None:
            document.created_at = created
        db.add(document)
        db.flush()
        if statement:
            db.add(
                Statement(
                    user_id=user_id,
                    document_id=document.id,
                    account_type="bank_account",
                    page_count=1,
                )
            )
        db.commit()
        return document.id


@pytest.fixture
def stopped(asha: User, sample: dict[str, uuid.UUID]) -> dict[str, uuid.UUID]:
    """Next to the five invoices: stopped documents, and documents the list leaves out."""
    at = dt.datetime(2026, 2, 15, 23, 30, tzinfo=dt.UTC)
    failed = add_document(asha.id, S.FAILED, "receipt-feb.jpg", created=at)
    return {
        "failed": failed,
        "locked": add_document(
            asha.id,
            S.PASSWORD_NEEDED,
            "estatement.pdf",
            created=at + dt.timedelta(days=30),
            source_email={"from_name": "Emirates NBD", "subject": "Your card statement"},
        ),
        "unclear": add_document(asha.id, S.UNCLEAR_IMAGE, created=at - dt.timedelta(days=60)),
        "not_a_bill": add_document(asha.id, S.NOT_A_BILL, created=at - dt.timedelta(days=61)),
        "paused": add_document(asha.id, S.PAUSED, created=at - dt.timedelta(days=62)),
        # Left out: still working, merged into another, or a statement's document.
        "queued": add_document(asha.id, S.QUEUED),
        "merged": add_document(asha.id, S.MERGED, merged_into=failed),
        "statement": add_document(asha.id, S.PASSWORD_NEEDED, statement=True),
    }


def test_stopped_documents_are_listed(
    client: TestClient, sample: dict[str, uuid.UUID], stopped: dict[str, uuid.UUID]
) -> None:
    body = client.get("/invoices").json()
    assert body["total"] == 10
    assert body["needs_review_count"] == 2  # invoices only
    by_id = {row["id"]: row for row in body["items"]}
    for left_out in ("queued", "merged", "statement"):
        assert str(stopped[left_out]) not in by_id
    locked = by_id[str(stopped["locked"])]
    assert locked["kind"] == "document"
    assert locked["document_id"] == locked["id"]
    assert locked["status"] == "password_needed"
    assert locked["date"] == "2026-03-17"  # the upload's date in UTC
    assert locked["label"] == "Emirates NBD"
    assert locked["label_note"] == "Your card statement"
    assert locked["merchant"] is None
    assert locked["grand_total"] is None
    assert locked["source"] == "gmail"
    failed = by_id[str(stopped["failed"])]
    assert (failed["label"], failed["label_note"]) == ("receipt-feb.jpg", None)
    invoice = by_id[str(sample["mar"])]
    assert (invoice["kind"], invoice["label"]) == ("invoice", None)


def test_newest_first_mixes_invoices_and_documents(
    client: TestClient, sample: dict[str, uuid.UUID], stopped: dict[str, uuid.UUID]
) -> None:
    names = {str(v): k for k, v in (sample | stopped).items()}
    assert [names[i] for i in ids_of(client.get("/invoices"))] == [
        "locked",
        "mar",
        "inr",
        "failed",
        "feb",
        "jan",
        "unclear",
        "not_a_bill",
        "paused",
        "blank",
    ]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"status": "failed"}, ["failed"]),
        ({"status": "password_needed"}, ["locked"]),
        (
            {"status": ["unclear_image", "not_a_bill", "paused"]},
            ["unclear", "not_a_bill", "paused"],
        ),
        ({"status": ["failed", "needs_review"]}, ["inr", "failed", "feb"]),
        ({"status": "queued"}, []),
        ({"status": "merged"}, []),
        ({"q": "emirates"}, ["locked"]),
        ({"q": "card statement"}, ["locked"]),
        ({"q": "receipt-feb"}, ["failed"]),
        ({"date_from": "2026-02-15", "date_to": "2026-02-28"}, ["inr", "failed"]),
        # Merchant, country and category belong to invoices: documents drop out.
        ({"country": "AE", "status": "failed"}, []),
        ({"category": "grocery"}, ["inr", "feb", "jan"]),
    ],
)
def test_filters_with_stopped_documents(
    client: TestClient,
    sample: dict[str, uuid.UUID],
    stopped: dict[str, uuid.UUID],
    params: dict[str, Any],
    expected: list[str],
) -> None:
    names = {str(v): k for k, v in (sample | stopped).items()}
    assert [names[i] for i in ids_of(client.get("/invoices", params=params))] == expected


def test_merchant_filter_leaves_documents_out(
    client: TestClient, sample: dict[str, uuid.UUID], stopped: dict[str, uuid.UUID]
) -> None:
    response = client.get("/invoices", params={"merchant_id": str(sample["carrefour"])})
    assert ids_of(response) == [str(sample["feb"]), str(sample["jan"])]


def test_sorting_puts_empty_totals_last(
    client: TestClient, sample: dict[str, uuid.UUID], stopped: dict[str, uuid.UUID]
) -> None:
    for order in ("asc", "desc"):
        items = client.get("/invoices", params={"sort": "total", "order": order}).json()["items"]
        totals = [row["grand_total_aed"] for row in items]
        assert totals[:4] == sorted(totals[:4], key=Decimal, reverse=order == "desc")
        assert totals[4:] == [None] * 6
    by_name = client.get("/invoices", params={"sort": "merchant", "order": "asc"}).json()
    # A document sorts by its label among the merchants.
    labels = [row["merchant"] or row["label"] for row in by_name["items"]]
    assert labels[0] == "BigBasket"
    assert labels.index("Emirates NBD") < labels.index("Lulu Hypermarket")


def test_another_users_stopped_documents_are_invisible(
    db: Session, client: TestClient, asha: User
) -> None:
    bilal = make_user(db, email="bilal@example.com", name="Bilal")
    theirs = add_document(bilal.id, S.FAILED)
    mine = add_document(asha.id, S.FAILED)
    assert ids_of(client.get("/invoices")) == [str(mine)]
    with signed_in(bilal.email) as bilal_client:
        assert ids_of(bilal_client.get("/invoices")) == [str(theirs)]
