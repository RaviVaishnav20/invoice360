"""Tax paid: GST and VAT by month and country (S-23.2).

Invoices are inserted directly as rows; no pipeline or AI service is involved. The demo test seeds
the demo data and checks every total against plain SQL run as app_owner (acceptance: totals equal
the sum of the invoices' tax fields).
"""

import csv
import datetime as dt
import io
import uuid
from collections import defaultdict
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app import demo
from app.admin.spending import as_app_admin
from app.db import user_session
from app.insights.tax import KINDS, split
from app.main import app
from app.models import Document, DocumentStatus, Invoice, User
from app.overview import service as overview
from tests.helpers import make_user, signed_in
from tests.test_demo import TODAY as DEMO_TODAY
from tests.test_demo import categories as categories
from tests.test_insights import merchant
from tests.test_view_as import (  # noqa: F401 - fixtures
    _CTES,
    _RELATION,
    admin,
    admin_client,
    inr_display,
    statements,
)

TODAY = dt.date(2026, 12, 15)
DEMO_PASSWORD = "demo password for tests"  # noqa: S105 - test value
INR_RATE = Decimal("0.044")
GSTIN = "29ABCDE1234F1Z5"


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def bill(
    user_id: uuid.UUID,
    on: dt.date,
    total: str,
    tax: str | None,
    *,
    country: str = "AE",
    currency: str = "AED",
    gst: dict[str, str] | None = None,
    counts: bool = True,
    status: DocumentStatus = DocumentStatus.PROCESSED,
) -> uuid.UUID:
    """One invoice with its printed tax total and GST parts; INR at `INR_RATE`."""
    amount = Decimal(total)
    rate = INR_RATE if currency == "INR" else Decimal(1)
    extras: dict[str, Any] = {"category": "retail"}
    if gst:
        extras["type_fields"] = gst
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="bill.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status=status,
        )
        db.add(document)
        db.flush()
        invoice = Invoice(
            user_id=user_id,
            document_id=document.id,
            merchant_id=merchant("Shop", country),
            date=on,
            country=country,
            currency=currency,
            tax_total=Decimal(tax) if tax is not None else None,
            grand_total=amount,
            fx_rate=rate,
            grand_total_aed=(amount * rate).quantize(Decimal("0.01")),
            extras=extras,
            counts_in_totals=counts,
        )
        db.add(invoice)
        db.commit()
        return invoice.id


def get_tax(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/insights/tax", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def amounts(totals: dict[str, Any]) -> dict[str, tuple[Decimal, Decimal]]:
    """Kind -> (as printed, AED), and "total"."""
    found = {
        kind: (Decimal(a["original"]), Decimal(a["aed"])) for kind, a in totals["by_kind"].items()
    }
    total = totals["total"]
    found["total"] = (Decimal(total["original"]), Decimal(total["aed"]))
    return found


def group(body: dict[str, Any], country: str, currency: str) -> dict[str, Any]:
    groups: list[dict[str, Any]] = body["groups"]
    return next(g for g in groups if (g["country"], g["currency"]) == (country, currency))


# --- How an invoice's tax is shared out -------------------------------------------------------

D = Decimal


def test_printed_gst_parts_are_kept_apart() -> None:
    parts = {"cgst": "9.00", "sgst": "9.00", "igst": None, "cess": "0.00"}
    assert split("IN", D("18.00"), D("118.00"), parts) == {"cgst": D(9), "sgst": D(9)}
    assert split("IN", D("18.00"), D("118.00"), {"igst": "18.00"}) == {"igst": D(18)}


def test_tax_not_printed_as_parts_is_gst_vat_or_tax_by_country() -> None:
    assert split("IN", D("18.00"), D("118.00"), {}) == {"gst": D(18)}
    assert split("AE", D("5.00"), D("105.00"), {}) == {"vat": D(5)}
    assert split("GB", D("20.00"), D("120.00"), {}) == {"tax": D(20)}
    assert split(None, D("1.00"), D("10.00"), {}) == {"tax": D(1)}
    assert split("AE", None, D("105.00"), {}) == {}
    assert split("AE", D("0.00"), D("105.00"), {}) == {}


def test_the_parts_always_add_up_to_the_printed_tax() -> None:
    # Cess printed apart, but not every GST part: the rest is GST, not split.
    assert split("IN", D("20.00"), D("120.00"), {"cgst": "9.00", "sgst": "9.00"}) == {
        "cgst": D(9),
        "sgst": D(9),
        "gst": D(2),
    }
    # No tax total printed: the parts are the tax. Unreadable parts are left out.
    assert split("IN", None, D("118.00"), {"cgst": "9.00", "sgst": "n/a"}) == {"cgst": D(9)}


def test_a_refunds_parts_take_the_sign_of_its_tax() -> None:
    parts = {"cgst": "9.00", "sgst": "9.00"}
    assert split("IN", D("-18.00"), D("-118.00"), parts) == {"cgst": D(-9), "sgst": D(-9)}
    assert split("IN", None, D("-118.00"), parts) == {"cgst": D(-9), "sgst": D(-9)}
    assert split("AE", D("-5.00"), D("-105.00"), {}) == {"vat": D(-5)}


# --- The API ------------------------------------------------------------------------------------


def test_tax_by_country_and_month_in_the_original_currency_and_aed(
    client: TestClient, asha: User
) -> None:
    bill(asha.id, dt.date(2026, 11, 3), "105.00", "5.00")
    bill(asha.id, dt.date(2026, 12, 2), "210.00", "10.00")
    bill(asha.id, dt.date(2026, 12, 9), "-52.50", "-2.50")  # a refund lowers tax paid
    bill(
        asha.id,
        dt.date(2026, 12, 4),
        "1180.00",
        "180.00",
        country="IN",
        currency="INR",
        gst={"cgst": "90.00", "sgst": "90.00", "seller_gstin": GSTIN},
    )
    bill(
        asha.id,
        dt.date(2026, 12, 5),
        "2360.00",
        "360.00",
        country="IN",
        currency="INR",
        gst={"igst": "360.00"},
    )
    bill(asha.id, dt.date(2026, 11, 6), "590.00", "90.00", country="IN", currency="INR")
    # No tax printed, not counted, failed, or outside the range: left out.
    bill(asha.id, dt.date(2026, 12, 1), "50.00", None)
    bill(asha.id, dt.date(2026, 12, 1), "105.00", "5.00", counts=False)
    bill(asha.id, dt.date(2026, 12, 1), "105.00", "5.00", status=DocumentStatus.FAILED)
    bill(asha.id, dt.date(2025, 12, 31), "105.00", "5.00")

    body = get_tax(client)
    assert body["date_from"] == "2026-01-01" and body["date_to"] == "2026-12-15"
    # Most tax first.
    assert [(g["country"], g["currency"]) for g in body["groups"]] == [
        ("IN", "INR"),
        ("AE", "AED"),
    ]
    # 12.50 AED + 630 INR at 0.044 (27.72 AED)
    assert Decimal(body["total_aed"]) == Decimal("40.22")

    ae = group(body, "AE", "AED")
    assert ae["kinds"] == ["vat"] and ae["invoices"] == 3
    assert amounts(ae) == {"vat": (D("12.50"), D("12.50")), "total": (D("12.50"), D("12.50"))}
    assert [(m["month"], amounts(m)["vat"]) for m in ae["months"]] == [
        ("2026-11-01", (D("5.00"), D("5.00"))),
        ("2026-12-01", (D("7.50"), D("7.50"))),
    ]

    india = group(body, "IN", "INR")
    assert india["kinds"] == ["cgst", "sgst", "igst", "gst"]
    assert amounts(india) == {
        "cgst": (D("90.00"), D("3.96")),
        "sgst": (D("90.00"), D("3.96")),
        "igst": (D("360.00"), D("15.84")),
        "gst": (D("90.00"), D("3.96")),
        "total": (D("630.00"), D("27.72")),
    }
    november, december = india["months"]
    assert november["month"] == "2026-11-01" and amounts(november)["gst"][0] == D("90.00")
    assert december["invoices"] == 2 and "gst" not in december["by_kind"]


def test_tax_in_a_chosen_range(client: TestClient, asha: User) -> None:
    bill(asha.id, dt.date(2026, 3, 5), "105.00", "5.00")
    bill(asha.id, dt.date(2026, 4, 5), "210.00", "10.00")
    body = get_tax(client, date_from="2026-03-01", date_to="2026-03-31")
    (ae,) = body["groups"]
    assert amounts(ae)["total"] == (D("5.00"), D("5.00"))
    assert [m["month"] for m in ae["months"]] == ["2026-03-01"]


def test_no_tax_shows_nothing(client: TestClient) -> None:
    body = get_tax(client)
    assert body["groups"] == [] and Decimal(body["total_aed"]) == 0


def test_a_backwards_range_is_refused(client: TestClient) -> None:
    for path in ("tax", "tax.csv"):
        response = client.get(
            f"/insights/{path}", params={"date_from": "2026-05-01", "date_to": "2026-04-01"}
        )
        assert response.status_code == 400


def test_csv_export_has_a_row_per_country_currency_and_month(
    client: TestClient, asha: User
) -> None:
    bill(asha.id, dt.date(2026, 11, 3), "105.00", "5.00")
    bill(
        asha.id,
        dt.date(2026, 12, 4),
        "1180.00",
        "180.00",
        country="IN",
        currency="INR",
        gst={"cgst": "90.00", "sgst": "90.00"},
    )
    response = client.get("/insights/tax.csv", params={"date_from": "2026-11-01"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == (
        'attachment; filename="tax-paid-2026-11-01-to-2026-12-15.csv"'
    )
    rows = list(csv.DictReader(io.StringIO(response.text)))
    header = ["month", "country", "currency", "invoices"]
    header += [name for kind in (*KINDS, "total") for name in (kind, f"{kind}_aed")]
    assert list(rows[0]) == header
    assert [(r["month"], r["country"], r["currency"], r["invoices"]) for r in rows] == [
        ("2026-11", "AE", "AED", "1"),
        ("2026-12", "IN", "INR", "1"),
    ]
    assert (rows[0]["vat"], rows[0]["vat_aed"], rows[0]["cgst"]) == ("5.00", "5.00", "0.00")
    assert (rows[1]["cgst"], rows[1]["cgst_aed"], rows[1]["sgst"]) == ("90.00", "3.96", "90.00")
    assert (rows[1]["total"], rows[1]["total_aed"]) == ("180.00", "7.92")
    # The CSV and the view agree.
    body = get_tax(client, date_from="2026-11-01")
    assert amounts(group(body, "IN", "INR"))["total"] == (D("180.00"), D("7.92"))


# --- Isolation and "view as" -------------------------------------------------------------------


def test_another_users_tax_never_shows(client: TestClient, db: Session) -> None:
    bob = make_user(db, email="bob@example.com", name="Bob")
    bill(bob.id, dt.date(2026, 12, 1), "105.00", "5.00")
    assert get_tax(client)["groups"] == []
    rows = list(csv.reader(io.StringIO(client.get("/insights/tax.csv").text)))
    assert len(rows) == 1  # the header only


def test_signed_out() -> None:
    with TestClient(app) as anonymous:
        for path in ("tax", "tax.csv"):
            assert anonymous.get(f"/insights/{path}").status_code == 401


def test_the_admin_view_shows_gst_parts_but_no_other_type_fields(asha: User, db: Session) -> None:
    bill(
        asha.id,
        dt.date(2026, 12, 4),
        "1180.00",
        "180.00",
        country="IN",
        currency="INR",
        gst={"cgst": "90.00", "sgst": "90.00", "seller_gstin": GSTIN},
    )
    with as_app_admin(db):
        row = db.execute(
            text("SELECT gst_cgst, gst_sgst, gst_igst, gst_cess FROM admin_spending_invoices")
        ).one()
        columns = db.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'admin_spending_invoices'"
            )
        ).scalars()
        names = set(columns)
    assert tuple(row) == ("90.00", "90.00", None, None)
    assert "extras" not in names and not any("gstin" in name for name in names)


@pytest.fixture
def viewing(admin_client: TestClient, asha: User) -> TestClient:  # noqa: F811
    response = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert response.status_code == 200, response.text
    return admin_client


def test_view_as_shows_the_same_tax_from_the_views(
    asha: User,
    inr_display: None,  # noqa: F811
    client: TestClient,
    viewing: TestClient,
    statements: list[str],  # noqa: F811
) -> None:
    bill(asha.id, dt.date(2026, 11, 3), "105.00", "5.00")
    bill(
        asha.id,
        dt.date(2026, 12, 4),
        "1180.00",
        "180.00",
        country="IN",
        currency="INR",
        gst={"cgst": "90.00", "sgst": "90.00"},
    )
    bill(asha.id, dt.date(2026, 12, 5), "590.00", "90.00", country="IN", currency="INR")

    for path in ("tax", "tax.csv"):
        own = client.get(f"/insights/{path}")
        statements.clear()
        seen = viewing.get(f"/insights/{path}")
        assert seen.status_code == 200 and seen.text == own.text, path
        read = {name for s in statements for name in _RELATION.findall(s)}
        outside = read - _CTES - {"users"}
        assert outside and all(name.startswith("admin_spending_") for name in outside), outside
    india = group(get_tax(client), "IN", "INR")
    assert india["kinds"] == ["cgst", "sgst", "gst"]


# --- Demo data (acceptance) --------------------------------------------------------------------

TAX_SQL = """
    SELECT date_trunc('month', coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date))::date
               AS month,
           i.country, i.currency, i.fx_rate, i.tax_total,
           i.extras -> 'type_fields' ->> 'cgst' AS cgst,
           i.extras -> 'type_fields' ->> 'sgst' AS sgst,
           i.extras -> 'type_fields' ->> 'igst' AS igst
    FROM invoices i JOIN documents d ON d.id = i.document_id
    JOIN users u ON u.id = i.user_id
    WHERE u.email = :email AND d.status IN ('processed', 'needs_review')
      AND i.counts_in_totals AND i.grand_total_aed IS NOT NULL AND i.tax_total IS NOT NULL
      AND coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date) BETWEEN :start AND :end
"""


def test_demo_totals_equal_the_invoices_tax_fields(
    db: Session,
    categories: None,
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: DEMO_TODAY)
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    window = {"start": dt.date(2026, 1, 1), "end": DEMO_TODAY}

    kinds_seen: set[str] = set()
    for spec in demo.DEMO_USERS:
        with owner_engine.connect() as conn:
            invoices = list(conn.execute(text(TAX_SQL), window | {"email": spec.email}))
        assert invoices
        expected: dict[tuple[str, str, str], list[Decimal]] = defaultdict(
            lambda: [Decimal(0), Decimal(0)]
        )
        parts: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for inv in invoices:
            month = inv.month.isoformat()
            for key in ((month, inv.country, inv.currency), ("all", inv.country, inv.currency)):
                expected[key][0] += inv.tax_total
                expected[key][1] += inv.tax_total * inv.fx_rate
            for name in ("cgst", "sgst", "igst"):
                if getattr(inv, name):
                    parts[(inv.country, name)] += Decimal(getattr(inv, name))

        with signed_in(spec.email, DEMO_PASSWORD) as c:
            body = get_tax(c)
        found = {}
        for g in body["groups"]:
            kinds_seen.update(g["kinds"])
            found[("all", g["country"], g["currency"])] = amounts(g)["total"]
            for kind in ("cgst", "sgst", "igst"):
                if kind in g["by_kind"]:
                    assert amounts(g)[kind][0] == parts[(g["country"], kind)]
            for m in g["months"]:
                found[(m["month"], g["country"], g["currency"])] = amounts(m)["total"]
        assert found == {
            key: (original, round(aed, 2)) for key, (original, aed) in expected.items()
        }
    # The demo shows every kind an AE and IN user meets.
    assert {"vat", "cgst", "sgst", "igst", "gst"} <= kinds_seen
