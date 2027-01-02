"""Assets and warranties tab (S-20.2, architecture §11, §12): the list and its status chips, editing
a warranty, sold or disposed, photos, keeping the user's rows when an invoice is read again, and
the demo invoices' files. No AI is called."""

import datetime as dt
import io
import uuid
from collections.abc import Iterator
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app import demo
from app.assets import service
from app.assets.service import WarrantyStatus, warranty_status
from app.db import user_session
from app.fx import ecb
from app.fx.rates import store_ecb
from app.models import (
    Asset,
    AssetPhoto,
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    User,
)
from app.pipeline.save import save_invoice
from app.registry.admin import system_session
from app.storage import get_storage
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import extract_fixture
from tests.test_demo import PASSWORD as DEMO_PASSWORD
from tests.test_demo import TODAY as DEMO_TODAY
from tests.test_demo import categories as categories
from tests.test_warranties import ECOMMERCE_V2, saved_invoice

TODAY = dt.date(2026, 12, 21)
FX_FIXTURES = Path(__file__).parent / "fixtures" / "fx"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "today", lambda *_: TODAY)


@pytest.fixture
def user(db: Session, categories: None) -> User:
    return make_user(db)


@pytest.fixture
def client(user: User) -> Iterator[TestClient]:
    with signed_in(user.email) as c:
        yield c


def processed_invoice(user_id: uuid.UUID, data: dict[str, Any] = ECOMMERCE_V2) -> uuid.UUID:
    """The ecommerce invoice of the warranty tests (a phone with a printed warranty, a laptop with
    a default one plus an extended warranty line), finished by the pipeline."""
    invoice_id = saved_invoice(user_id, data)
    with user_session(user_id) as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        document = db.get(Document, invoice.document_id)
        assert document is not None
        document.status = DocumentStatus.PROCESSED
        db.commit()
    return invoice_id


def by_item(client: TestClient) -> dict[str, dict[str, Any]]:
    response = client.get("/assets")
    assert response.status_code == 200, response.text
    return {row["item"]: row for row in response.json()["items"]}


def png(width: int = 40, height: int = 30, exif: bool = False) -> bytes:
    image = Image.new("RGB", (width, height), (200, 30, 30))
    out = io.BytesIO()
    if exif:
        meta = Image.Exif()
        meta[0x010F] = "PhoneMaker"  # Make
        image.save(out, "JPEG", exif=meta.tobytes())
    else:
        image.save(out, "PNG")
    return out.getvalue()


# --- status chips ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ends_on", "expected"),
    [
        (None, WarrantyStatus.NONE),
        (dt.date(2026, 12, 20), WarrantyStatus.EXPIRED),
        (dt.date(2026, 12, 21), WarrantyStatus.EXPIRING),
        (dt.date(2027, 2, 19), WarrantyStatus.EXPIRING),  # 60 days away
        (dt.date(2027, 2, 20), WarrantyStatus.ACTIVE),  # 61 days away
    ],
)
def test_warranty_status_from_the_end_date(ends_on: dt.date | None, expected: str) -> None:
    assert warranty_status(ends_on, TODAY) == expected


# --- the list ----------------------------------------------------------------------------------


def test_list_shows_durables_with_the_warranty_that_ends_last(
    user: User, client: TestClient
) -> None:
    processed_invoice(user.id)
    rows = by_item(client)
    assert set(rows) == {"Samsung Galaxy S25", "LENOVO THINKPAD E14"}  # not the extended line

    phone = rows["Samsung Galaxy S25"]
    assert phone["warranty_source"] == "invoice"
    assert phone["warranty_kind"] == "standard"
    assert phone["serial_no"] == "356789012345678"
    assert phone["merchant"] == "Amazon.ae"
    assert Decimal(phone["price_aed"]) == Decimal("3499.00")
    assert phone["status"] == "owned"
    assert phone["paid_with"] == []  # no payment linked (S-28.3)

    laptop = rows["LENOVO THINKPAD E14"]
    assert laptop["warranty_kind"] == "extended"  # outlasts the default 12 months
    ends = dt.date.fromisoformat(laptop["warranty_ends_on"])
    assert ends > dt.date.fromisoformat(phone["warranty_ends_on"])
    assert laptop["warranty_status"] == warranty_status(ends, TODAY)


def test_documents_still_being_read_or_left_out_of_totals_are_not_listed(
    user: User, client: TestClient
) -> None:
    invoice_id = saved_invoice(user.id)  # still `extracting`
    assert by_item(client) == {}
    processed_invoice(user.id, {**ECOMMERCE_V2, "invoice_no": "AE-INV-2"})
    with user_session(user.id) as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        document = db.get(Document, invoice.document_id)
        assert document is not None
        document.status = DocumentStatus.PROCESSED
        invoice.counts_in_totals = False  # e.g. an order screenshot replaced by its invoice
        db.commit()
    assert len(client.get("/assets").json()["items"]) == 2


def test_counts_cover_owned_items_only(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    rows = by_item(client)
    laptop = rows["LENOVO THINKPAD E14"]["id"]
    client.put(f"/assets/{laptop}/status", json={"status": "sold", "on": "2026-12-01"})
    body = client.get("/assets").json()
    assert sum(body["counts"].values()) == 1
    assert body["expiring_days"] == 60


# --- detail and editing ------------------------------------------------------------------------


def test_detail_has_warranties_and_the_invoice_file(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    laptop = by_item(client)["LENOVO THINKPAD E14"]
    detail = client.get(f"/assets/{laptop['id']}").json()
    assert [w["kind"] for w in detail["warranties"]] == ["standard", "extended"]
    # The laptop's own warranty is the category default; the extended one is printed.
    assert [w["source"] for w in detail["warranties"]] == ["default", "invoice"]
    assert detail["document_id"] == laptop["document_id"]
    assert detail["invoice_no"] == "AE-INV-1"
    assert detail["photos"] == []


def test_editing_a_warranty_makes_it_the_users(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]
    response = client.put(
        f"/assets/{phone['id']}/warranties/standard",
        json={
            "period_months": 24,
            "starts_on": "2026-03-12",
            "provider": "  Samsung  Gulf ",
            "serial_no": "R58N12345",
            "return_by": "2026-03-22",
        },
    )
    assert response.status_code == 200, response.text
    [standard] = response.json()["warranties"]
    assert standard["source"] == "user"
    assert standard["ends_on"] == "2028-03-12"
    assert standard["provider"] == "Samsung Gulf"
    assert standard["serial_no"] == "R58N12345"
    assert response.json()["warranty_status"] == "active"

    # The pipeline working the invoice out again never replaces it.
    with user_session(user.id) as db:
        from app.categorise.nature import refresh_invoice_natures

        refresh_invoice_natures(db, user.id, uuid.UUID(phone["invoice_id"]))
        db.commit()
    [again] = client.get(f"/assets/{phone['id']}").json()["warranties"]
    assert (again["source"], again["period_months"]) == ("user", 24)


def test_a_warranty_can_be_added_to_an_item_without_one(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]
    response = client.put(
        f"/assets/{phone['id']}/warranties/extended",
        json={"period_months": 12, "starts_on": "2027-03-12", "provider": "AppleCare"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["warranty_kind"] == "extended"
    assert body["warranty_ends_on"] == "2028-03-12"


@pytest.mark.parametrize(
    "form",
    [
        {"period_months": 0, "starts_on": "2026-01-01"},
        {"period_months": 601, "starts_on": "2026-01-01"},
        {"period_months": 12},
        {"period_months": 12, "starts_on": "2026-01-01", "provider": "x" * 201},
    ],
)
def test_bad_warranty_forms_are_refused(
    user: User, client: TestClient, form: dict[str, Any]
) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]
    response = client.put(f"/assets/{phone['id']}/warranties/standard", json=form)
    assert response.status_code == 422


def test_sold_disposed_and_owned_again(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]["id"]
    sold = client.put(f"/assets/{phone}/status", json={"status": "sold", "on": "2026-11-30"})
    assert (sold.json()["status"], sold.json()["status_on"]) == ("sold", "2026-11-30")
    disposed = client.put(f"/assets/{phone}/status", json={"status": "disposed"})
    assert (disposed.json()["status"], disposed.json()["status_on"]) == ("disposed", None)
    owned = client.put(f"/assets/{phone}/status", json={"status": "owned", "on": "2026-12-01"})
    assert (owned.json()["status"], owned.json()["status_on"]) == ("owned", None)
    with user_session(user.id) as db:
        assert db.scalar(select(Asset)) is None


def test_items_that_are_not_assets_or_not_yours_are_not_found(
    db: Session, user: User, client: TestClient
) -> None:
    invoice_id = processed_invoice(user.id)
    with user_session(user.id) as scoped:
        extended_line = scoped.scalar(
            select(LineItem.id).where(LineItem.invoice_id == invoice_id, LineItem.line_no == 3)
        )
    other = make_user(db, "ben@example.com", "Ben")
    phone = by_item(client)["Samsung Galaxy S25"]["id"]
    with signed_in(other.email) as ben:
        assert ben.get(f"/assets/{phone}").status_code == 404
        assert ben.put(f"/assets/{phone}/status", json={"status": "sold"}).status_code == 404
        assert ben.get("/assets").json()["items"] == []
    assert client.get(f"/assets/{extended_line}").status_code == 404
    assert client.get(f"/assets/{uuid.uuid4()}").status_code == 404


# --- photos ------------------------------------------------------------------------------------


def test_photos_are_stored_as_jpeg_without_metadata(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]
    response = client.post(
        f"/assets/{phone['id']}/photos",
        files={"file": ("card.jpg", png(exif=True), "image/jpeg")},
    )
    assert response.status_code == 201, response.text
    [photo] = response.json()["photos"]
    assert (photo["filename"], photo["width"], photo["height"]) == ("card.jpg", 40, 30)

    got = client.get(f"/assets/{phone['id']}/photos/{photo['id']}")
    assert got.status_code == 200
    assert got.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(got.content)) as image:
        assert image.format == "JPEG"
        assert not image.getexif()  # the phone's metadata is gone
    with user_session(user.id) as db:
        key = db.scalars(select(AssetPhoto.file_key)).one()
    assert key == f"{user.id}/{phone['document_id']}/assets/{photo['id']}.jpg"


def test_large_photos_are_shrunk_and_png_is_accepted(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]["id"]
    response = client.post(
        f"/assets/{phone}/photos", files={"file": ("label.png", png(4000, 1000), "image/png")}
    )
    [photo] = response.json()["photos"]
    assert (photo["width"], photo["height"]) == (2560, 640)


def test_files_that_are_not_photos_are_refused(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]["id"]
    for name, data in (("card.jpg", b"not an image"), ("card.pdf", b"%PDF-1.7\n")):
        response = client.post(f"/assets/{phone}/photos", files={"file": (name, data)})
        assert response.status_code == 422
        assert "JPEG, PNG, WebP or HEIC" in response.json()["detail"]


def test_an_item_has_at_most_ten_photos(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]["id"]
    for _ in range(10):
        client.post(f"/assets/{phone}/photos", files={"file": ("a.png", png())})
    response = client.post(f"/assets/{phone}/photos", files={"file": ("a.png", png())})
    assert response.status_code == 422
    assert "up to 10" in response.json()["detail"]


def test_deleting_a_photo_deletes_its_file(user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]["id"]
    [photo] = client.post(f"/assets/{phone}/photos", files={"file": ("a.png", png())}).json()[
        "photos"
    ]
    with user_session(user.id) as db:
        key = db.scalars(select(AssetPhoto.file_key)).one()
    assert get_storage().exists(key)
    assert client.delete(f"/assets/{phone}/photos/{photo['id']}").status_code == 204
    assert not get_storage().exists(key)
    assert client.get(f"/assets/{phone}/photos/{photo['id']}").status_code == 404
    assert client.get(f"/assets/{phone}").json()["photos"] == []


def test_other_users_cannot_see_a_photo(db: Session, user: User, client: TestClient) -> None:
    processed_invoice(user.id)
    phone = by_item(client)["Samsung Galaxy S25"]["id"]
    [photo] = client.post(f"/assets/{phone}/photos", files={"file": ("a.png", png())}).json()[
        "photos"
    ]
    other = make_user(db, "ben@example.com", "Ben")
    with signed_in(other.email) as ben:
        assert ben.get(f"/assets/{phone}/photos/{photo['id']}").status_code == 404
        assert ben.delete(f"/assets/{phone}/photos/{photo['id']}").status_code == 404


# --- reading the invoice again -----------------------------------------------------------------


def test_reading_the_invoice_again_keeps_what_the_user_said(user: User, client: TestClient) -> None:
    invoice_id = processed_invoice(user.id)
    rows = by_item(client)
    phone, laptop = rows["Samsung Galaxy S25"]["id"], rows["LENOVO THINKPAD E14"]["id"]
    client.put(
        f"/assets/{phone}/warranties/standard",
        json={"period_months": 24, "starts_on": "2026-03-12", "serial_no": "R58N12345"},
    )
    client.put(f"/assets/{laptop}/status", json={"status": "sold", "on": "2026-11-30"})
    client.post(f"/assets/{laptop}/photos", files={"file": ("a.png", png())})

    with user_session(user.id) as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        document = db.get(Document, invoice.document_id)
        assert document is not None
        save_invoice(db, document)  # new line items, new ids
        from app.categorise.nature import refresh_invoice_natures

        refresh_invoice_natures(db, user.id, invoice_id)
        db.commit()

    again = by_item(client)
    new_phone, new_laptop = again["Samsung Galaxy S25"], again["LENOVO THINKPAD E14"]
    assert new_phone["id"] != phone
    assert (new_phone["warranty_source"], new_phone["serial_no"]) == ("user", "R58N12345")
    assert (new_laptop["status"], new_laptop["status_on"]) == ("sold", "2026-11-30")
    [photo] = client.get(f"/assets/{new_laptop['id']}").json()["photos"]
    assert client.get(f"/assets/{new_laptop['id']}/photos/{photo['id']}").status_code == 200


def test_a_line_the_new_reading_lacks_drops_its_rows(user: User, client: TestClient) -> None:
    invoice_id = processed_invoice(user.id)
    laptop = by_item(client)["LENOVO THINKPAD E14"]["id"]
    client.put(f"/assets/{laptop}/status", json={"status": "disposed"})
    shorter = {**ECOMMERCE_V2, "line_items": ECOMMERCE_V2["line_items"][:1]}
    with user_session(user.id) as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        document = db.get(Document, invoice.document_id)
        assert document is not None
        document.extraction = {**(document.extraction or {}), "data": shorter}
        save_invoice(db, document)
        db.commit()
        assert db.scalar(select(Asset)) is None


# --- isolation ---------------------------------------------------------------------------------


def _line(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    document = Document(
        user_id=user_id,
        source_channel="upload",
        original_filename="bill.pdf",
        mime="application/pdf",
        size_bytes=1,
        sha256=uuid.uuid4().hex * 2,
        status=DocumentStatus.PROCESSED,
    )
    db.add(document)
    db.flush()
    invoice = Invoice(user_id=user_id, document_id=document.id, date=TODAY)
    db.add(invoice)
    db.flush()
    item = LineItem(user_id=user_id, invoice_id=invoice.id, line_no=1, description_raw="TV")
    db.add(item)
    db.flush()
    return item.id


def make_asset(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    row = Asset(user_id=user_id, line_item_id=_line(db, user_id), status="sold")
    db.add(row)
    db.flush()
    return row.id


def make_photo(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    row = AssetPhoto(
        user_id=user_id,
        line_item_id=_line(db, user_id),
        file_key=f"{user_id}/x/assets/p.jpg",
        original_filename="p.jpg",
        size_bytes=10,
        width=1,
        height=1,
    )
    db.add(row)
    db.flush()
    return row.id


def test_assets_are_isolated(clean_state: None) -> None:
    assert_isolated("assets", make_asset)


def test_asset_photos_are_isolated(clean_state: None) -> None:
    assert_isolated("asset_photos", make_photo)


# --- demo data ---------------------------------------------------------------------------------


def test_demo_durables_appear_with_status_chips_and_their_invoice_downloads(
    db: Session, categories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "today", lambda *_: DEMO_TODAY)
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    with signed_in(demo.DEMO_USERS[0].email, DEMO_PASSWORD) as client:
        items = client.get("/assets").json()["items"]
        assert items, "the demo user has durables"
        for row in items:
            ends = row["warranty_ends_on"] and dt.date.fromisoformat(row["warranty_ends_on"])
            assert row["warranty_status"] == warranty_status(ends or None, DEMO_TODAY)
            assert row["warranty_source"] in ("default", None)
        by_name = {row["item"]: row for row in items}
        assert by_name["MACBOOK AIR 13 M3 16GB"]["warranty_status"] in ("active", "expiring")

        download = client.get(f"/documents/{items[0]['document_id']}/file")
        assert download.status_code == 200
        assert download.headers["content-type"] == "application/pdf"
        assert download.content.startswith(b"%PDF")


def test_clearing_the_demo_deletes_its_files(
    db: Session, categories: None, owner_engine: Engine
) -> None:
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    with owner_engine.connect() as conn:
        keys = conn.scalars(
            text(
                "SELECT original_key FROM documents d JOIN users u ON u.id = d.user_id "
                "WHERE u.is_demo"
            )
        ).all()
    assert keys and all(get_storage().exists(k) for k in keys)
    demo.clear_demo(db)
    assert not any(get_storage().exists(k) for k in keys)


# --- prices of items bought in India (S-34.3) ----------------------------------------------------


@pytest.fixture
def ecb_rates(db: Session) -> None:
    with system_session() as system:
        store_ecb(system, ecb.parse_csv((FX_FIXTURES / "eurofxref-hist.csv").read_text()))
        system.commit()


def flipkart_order(**more: Any) -> dict[str, Any]:
    """A Flipkart order confirmation as the type the app wrote for it reads it: the item has a
    quantity but no price; only the order's total is printed (synthetic, shaped like the real
    answers)."""
    return {**extract_fixture("flipkart_order_confirmation_in"), **more}


@pytest.mark.usefixtures("ecb_rates")
def test_the_only_item_of_an_order_without_line_prices_costs_the_order_total(
    user: User, client: TestClient
) -> None:
    processed_invoice(user.id, flipkart_order())
    (phone,) = by_item(client).values()
    assert phone["currency"] == "INR"
    assert Decimal(phone["price"]) == Decimal("45502.00")
    with user_session(user.id) as db:
        rate = db.scalars(select(Invoice.fx_rate)).one()
    assert rate is not None
    expected = (Decimal("45502.00") * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    assert Decimal(phone["price_aed"]) == expected
    detail = client.get(f"/assets/{phone['id']}").json()
    assert Decimal(detail["price"]) == Decimal("45502.00")
    assert Decimal(detail["price_aed"]) == expected


def test_without_an_aed_rate_the_item_keeps_its_inr_price(user: User, client: TestClient) -> None:
    processed_invoice(user.id, flipkart_order())  # no ECB rates stored
    (phone,) = by_item(client).values()
    assert Decimal(phone["price"]) == Decimal("45502.00")
    assert phone["price_aed"] is None


@pytest.mark.usefixtures("ecb_rates")
def test_the_order_total_is_never_split_between_several_items(
    user: User, client: TestClient
) -> None:
    order = flipkart_order()
    phone = order["line_items"][0]
    laptop = {**phone, "description": "Example laptop 14 inch"}
    processed_invoice(user.id, {**order, "line_items": [phone, laptop]})
    rows = by_item(client)
    assert len(rows) == 2
    assert all(row["price"] is None and row["price_aed"] is None for row in rows.values())
