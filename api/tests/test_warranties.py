"""Warranty data (S-20.1, architecture §11): reading printed warranties, category defaults and
extended warranty lines. No AI is called."""

import datetime as dt
import uuid
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import jsonschema
import pytest
from sqlalchemy import Engine, delete, select, text, update
from sqlalchemy.orm import Session

from app import demo
from app.categorise.nature import refresh_invoice_natures
from app.config import get_settings
from app.db import user_session
from app.extraction.schema import CATEGORY_VERSIONS, compose_schema, load_base, load_category
from app.llm.schema_adapter import to_strict
from app.models import Category, Document, DocumentStatus, Invoice, LineItem, User, Warranty
from app.models.warranty import WarrantyKind, WarrantySource
from app.pipeline.save import save_invoice
from app.warranties.service import (
    PlanInvoice,
    PlanLine,
    add_months,
    default_months,
    parse_months,
    plan_warranties,
    refresh_invoice_warranties,
)
from tests.helpers import make_user
from tests.isolation import assert_isolated
from tests.pipeline_helpers import make_document
from tests.test_demo import PASSWORD, TODAY
from tests.test_demo import categories as categories

DEFAULTS = {"Electronics": 12, "Appliances": 12}
ON = dt.date(2026, 3, 10)
INVOICE = PlanInvoice(ON, {})
SCHEMAS = get_settings().schemas_path


def line(
    line_no: int,
    description: str = "Item",
    *,
    nature: str | None = "durable",
    path: tuple[str, ...] = ("Electronics", "Laptop"),
    **fields: Any,
) -> PlanLine:
    return PlanLine(line_no, description, nature, path, fields)


def only(invoice: PlanInvoice, *lines: PlanLine) -> Mapping[tuple[int, str], Any]:
    plan = plan_warranties(invoice, lines, DEFAULTS)
    return {(w.line_no, w.kind.value): w for w in plan.warranties}


# --- reading the printed warranty --------------------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "months"),
    [
        ("1 Year Manufacturer Warranty", 12),
        ("2 years warranty", 24),
        ("6 Months Seller Warranty", 6),
        ("Warranty: 18 months", 18),
        ("one year brand warranty", 12),
        ("Two-Year Warranty", 24),
        ("3 Yrs", 36),
        ("1-year", 12),
        ("12 mths", 12),
        ("Lifetime warranty", None),
        ("No warranty", None),
        ("USB cable 2 m", None),
        ("0 months", None),
        ("", None),
        (None, None),
    ],
)
def test_warranty_text_gives_months(printed: str | None, months: int | None) -> None:
    assert parse_months(printed) == months


def test_add_months_keeps_the_day_or_takes_the_months_last() -> None:
    assert add_months(dt.date(2026, 3, 10), 12) == dt.date(2027, 3, 10)
    assert add_months(dt.date(2026, 1, 31), 1) == dt.date(2026, 2, 28)
    assert add_months(dt.date(2027, 11, 30), 3) == dt.date(2028, 2, 29)
    assert add_months(dt.date(2026, 12, 15), 25) == dt.date(2029, 1, 15)


def test_printed_warranty_is_stored_with_source_invoice() -> None:
    [warranty] = only(
        INVOICE, line(1, "Sony WH-1000XM5", warranty="1 Year Manufacturer Warranty")
    ).values()
    assert warranty.kind == WarrantyKind.STANDARD
    assert warranty.source == WarrantySource.INVOICE
    assert warranty.period_months == 12
    assert (warranty.starts_on, warranty.ends_on) == (ON, dt.date(2027, 3, 10))
    assert warranty.provider == "Manufacturer"


def test_the_models_months_win_over_the_text_and_its_provider_is_kept() -> None:
    [warranty] = only(
        INVOICE,
        line(1, warranty="Brand warranty", warranty_months=24, warranty_provider="Samsung"),
    ).values()
    assert (warranty.period_months, warranty.provider) == (24, "Samsung")


def test_a_printed_warranty_counts_even_on_an_item_that_is_not_durable() -> None:
    [warranty] = only(INVOICE, line(1, nature="consumable", warranty="6 months")).values()
    assert warranty.period_months == 6


def test_serial_number_or_imei_and_return_window() -> None:
    invoice = PlanInvoice(ON, {"delivery_date": "2026-03-12", "return_days": 10})
    phone, laptop = only(
        invoice,
        line(1, "iPhone 16", imei="356789012345678", warranty="1 year"),
        line(2, "MacBook Air", serial_no="C02XYZ", warranty="1 year"),
    ).values()
    assert phone.serial_no == "356789012345678"
    assert laptop.serial_no == "C02XYZ"
    # Starts on the delivery date; the return window counts from it too.
    assert phone.starts_on == dt.date(2026, 3, 12)
    assert phone.return_by == dt.date(2026, 3, 22)


def test_a_printed_return_date_wins() -> None:
    invoice = PlanInvoice(ON, {"return_by": "2026-03-20", "return_days": 30})
    [warranty] = only(invoice, line(1)).values()
    assert warranty.return_by == dt.date(2026, 3, 20)
    assert warranty.starts_on == ON


def test_an_ecommerce_v1_invoice_warranty_covers_its_durable_items() -> None:
    invoice = PlanInvoice(ON, {"warranty": "2 year seller warranty", "imei": "000000000000000"})
    found = only(
        invoice,
        line(1, "Phone", path=("Electronics", "Phone")),
        line(2, "Case", nature="consumable", path=("Electronics", "Accessories")),
    )
    assert set(found) == {(1, "standard")}
    phone = found[(1, "standard")]
    assert (phone.source, phone.period_months, phone.provider) == ("invoice", 24, "Seller")
    assert phone.serial_no is None  # two items: the invoice's IMEI can't be placed

    [single] = only(invoice, line(1, "Phone", nature=None, path=())).values()
    assert (single.period_months, single.serial_no) == (24, "000000000000000")


def test_without_any_date_there_is_no_warranty() -> None:
    assert only(PlanInvoice(None, {}), line(1, warranty="1 year")) == {}


# --- defaults ----------------------------------------------------------------------------------


def test_unstated_laptop_warranty_uses_the_default() -> None:
    [warranty] = only(INVOICE, line(1, "LENOVO THINKPAD E14")).values()
    assert warranty.source == WarrantySource.DEFAULT
    assert warranty.period_months == 12
    assert warranty.provider is None


def test_no_default_for_items_that_are_not_durable_or_have_no_default() -> None:
    assert only(INVOICE, line(1, "USB cable", nature="consumable")) == {}
    assert only(INVOICE, line(1, "Sofa", path=("Home",))) == {}
    assert only(INVOICE, line(1, "Uncategorised", nature=None, path=())) == {}


def test_the_deepest_category_with_a_default_wins() -> None:
    defaults = {"Electronics": 12, "phone": 24}
    assert default_months(("Electronics", "Phone"), defaults) == 24
    assert default_months(("Electronics", "Laptop"), defaults) == 12
    assert default_months(("Home",), defaults) is None
    assert default_months((), defaults) is None


def test_default_setting_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WARRANTY_DEFAULT_MONTHS", '{"Electronics": 24}')
    get_settings.cache_clear()
    try:
        assert get_settings().warranty_default_months == {"Electronics": 24}
    finally:
        get_settings.cache_clear()


# --- extended warranties -----------------------------------------------------------------------


def test_extended_warranty_line_links_to_the_line_it_names() -> None:
    plan = plan_warranties(
        INVOICE,
        [
            line(1, "Samsung 55in QLED TV", path=("Electronics", "TV")),
            line(2, "HDMI cable", nature="consumable"),
            line(
                3,
                "Xtra Protect 2 years",
                nature="service",
                path=("Other",),
                extended_warranty_for=1,
                warranty_months=24,
                warranty_provider="Sharaf DG",
            ),
        ],
        DEFAULTS,
    )
    assert plan.parents == {3: 1}
    found = {(w.line_no, w.kind.value): w for w in plan.warranties}
    assert set(found) == {(1, "standard"), (1, "extended")}
    standard, extended = found[(1, "standard")], found[(1, "extended")]
    assert standard.source == WarrantySource.DEFAULT
    # The extended cover starts when the TV's own warranty ends.
    assert extended.source == WarrantySource.INVOICE
    assert (extended.starts_on, extended.ends_on) == (standard.ends_on, dt.date(2029, 3, 10))
    assert extended.provider == "Sharaf DG"


def test_extended_warranty_found_by_its_description_covers_the_item_before_it() -> None:
    plan = plan_warranties(
        INVOICE,
        [
            line(1, "MacBook Air 13", warranty="1 year"),
            line(2, "AppleCare+ for Mac (3 years)", nature="service", path=("Other",)),
            line(3, "iPhone 16", path=("Electronics", "Phone")),
            line(4, "Extended Warranty 1 Year", nature="service", path=("Other",)),
        ],
        DEFAULTS,
    )
    assert plan.parents == {2: 1, 4: 3}
    found = {(w.line_no, w.kind.value): w.period_months for w in plan.warranties}
    assert found == {
        (1, "standard"): 12,
        (1, "extended"): 36,
        (3, "standard"): 12,
        (3, "extended"): 12,
    }


def test_a_wrong_line_number_falls_back_to_the_item_before() -> None:
    plan = plan_warranties(
        INVOICE,
        [
            line(1, "Fridge", path=("Appliances",)),
            line(2, "Protection plan", nature="service", extended_warranty_for=2),
            line(3, "Another plan", nature="service", extended_warranty_for=9),
        ],
        DEFAULTS,
    )
    assert plan.parents == {2: 1, 3: 1}
    # No period printed on either plan: only the fridge's own default warranty.
    assert [(w.line_no, w.kind.value) for w in plan.warranties] == [(1, "standard")]


def test_an_extended_warranty_line_gets_no_warranty_of_its_own() -> None:
    plan = plan_warranties(
        INVOICE, [line(1, "Extended warranty 2 years", path=("Electronics",))], DEFAULTS
    )
    assert plan.parents == {}
    assert plan.warranties == []


# --- the category layers -----------------------------------------------------------------------


@pytest.mark.parametrize("category", ["ecommerce", "retail"])
def test_warranty_fields_in_the_category_layer(category: str) -> None:
    assert CATEGORY_VERSIONS[category] == 2
    layer = load_category(SCHEMAS, category)
    to_strict(compose_schema(load_base(SCHEMAS), layer))  # GPT's strict mode accepts it
    schema = compose_schema(layer)  # just the category layer: the base needs every field
    answer = {
        "merchant": "Shop",
        "line_items": [
            {
                "description": "TV",
                "warranty": "1 Year Manufacturer Warranty",
                "warranty_months": 12,
                "warranty_provider": "Samsung",
                "serial_no": "ABC123",
                "imei": None,
                "extended_warranty_for": None,
            },
            {"description": "Extended warranty", "extended_warranty_for": 1},
        ],
        "category_fields": {"delivery_date": "2026-03-12", "return_days": 10},
    }
    jsonschema.validate(answer, schema)
    bad = {"line_items": [{"description": "Phone", "imei": "12345"}]}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, schema)


# --- on the database ---------------------------------------------------------------------------


@pytest.fixture
def asha(db: Session, categories: None) -> User:
    return make_user(db)


def category_id(db: Session, name: str) -> uuid.UUID:
    found = db.scalar(select(Category.id).where(Category.name == name))
    assert found is not None
    return found


ECOMMERCE_V2: dict[str, Any] = {
    "merchant": "Amazon.ae",
    "invoice_no": "AE-INV-1",
    "date": "2026-03-10",
    "currency": "AED",
    "grand_total": "6599.00",
    "line_items": [
        {
            "description": "Samsung Galaxy S25",
            "qty": "1",
            "line_total": "3499.00",
            "warranty": "1 Year Manufacturer Warranty",
            "imei": "356789012345678",
        },
        {"description": "LENOVO THINKPAD E14", "qty": "1", "line_total": "2900.00"},
        {
            "description": "Extended Warranty 1 Year",
            "qty": "1",
            "line_total": "200.00",
            "extended_warranty_for": 2,
        },
    ],
    "category_fields": {"seller": "Example Trading LLC", "delivery_date": "2026-03-12"},
}


def saved_invoice(user_id: uuid.UUID, data: dict[str, Any] = ECOMMERCE_V2) -> uuid.UUID:
    """An ecommerce v2 extraction saved, with its items categorised as the pipeline would."""
    document = make_document(user_id, DocumentStatus.EXTRACTING)
    with user_session(user_id) as db:
        row = db.get(Document, document.id)
        assert row is not None
        row.doc_kind = "tax_invoice"
        row.extraction = {
            "data": data,
            "schema": {"base": 1, "category": "ecommerce", "category_version": 2},
            "provisional": True,
        }
        db.flush()
        invoice_id = save_invoice(db, row)
        lines = db.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice_id).order_by(LineItem.line_no)
        ).all()
        names = ("Phone", "Laptop", "Other")
        for item, name in zip(lines, names, strict=False):
            item.category_id = category_id(db, name)
        db.flush()
        refresh_invoice_natures(db, user_id, invoice_id)  # also works out the warranties
        db.commit()
    return invoice_id


def warranties_of(user_id: uuid.UUID, invoice_id: uuid.UUID) -> list[tuple[Any, ...]]:
    with user_session(user_id) as db:
        rows = db.execute(
            select(
                LineItem.line_no,
                Warranty.kind,
                Warranty.source,
                Warranty.period_months,
                Warranty.starts_on,
                Warranty.ends_on,
                Warranty.provider,
                Warranty.serial_no,
            )
            .join(LineItem, LineItem.id == Warranty.line_item_id)
            .where(Warranty.invoice_id == invoice_id)
            .order_by(LineItem.line_no, Warranty.kind)
        )
        return [tuple(row) for row in rows]


def test_extraction_is_mapped_to_warranties(asha: User) -> None:
    invoice_id = saved_invoice(asha.id)
    delivered = dt.date(2026, 3, 12)
    assert warranties_of(asha.id, invoice_id) == [
        (1, "standard", "invoice", 12, delivered, dt.date(2027, 3, 12), "Manufacturer",
         "356789012345678"),
        (2, "extended", "invoice", 12, dt.date(2027, 3, 12), dt.date(2028, 3, 12), None, None),
        (2, "standard", "default", 12, delivered, dt.date(2027, 3, 12), None, None),
    ]  # fmt: skip
    with user_session(asha.id) as db:
        lines = db.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice_id).order_by(LineItem.line_no)
        ).all()
        assert [item.parent_line_id for item in lines] == [None, None, lines[1].id]
        assert lines[1].purchase_nature == "durable"


def test_refreshing_again_writes_the_same_rows(asha: User) -> None:
    invoice_id = saved_invoice(asha.id)
    before = warranties_of(asha.id, invoice_id)
    with user_session(asha.id) as db:
        assert refresh_invoice_warranties(db, asha.id, invoice_id) == 3
        assert refresh_invoice_warranties(db, asha.id, invoice_id) == 3
        db.commit()
    assert warranties_of(asha.id, invoice_id) == before


def test_a_users_warranty_is_kept_and_not_doubled(asha: User) -> None:
    invoice_id = saved_invoice(asha.id)
    with user_session(asha.id) as db:
        laptop = db.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice_id, LineItem.line_no == 2)
        ).one()
        db.execute(
            update(Warranty)
            .where(Warranty.line_item_id == laptop.id, Warranty.kind == "standard")
            .values(source="user", period_months=36, ends_on=dt.date(2029, 3, 12))
        )
        refresh_invoice_warranties(db, asha.id, invoice_id)
        db.commit()
    laptop_rows = [row for row in warranties_of(asha.id, invoice_id) if row[0] == 2]
    assert [(r[1], r[2], r[3]) for r in laptop_rows] == [
        ("extended", "invoice", 12),
        ("standard", "user", 36),
    ]


def test_warranties_go_with_their_line_items(asha: User) -> None:
    invoice_id = saved_invoice(asha.id)
    with user_session(asha.id) as db:
        db.execute(delete(LineItem).where(LineItem.invoice_id == invoice_id))
        db.commit()
    assert warranties_of(asha.id, invoice_id) == []


def make_warranty(db: Session, user_id: uuid.UUID) -> uuid.UUID:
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
    invoice = Invoice(user_id=user_id, document_id=document.id, date=ON)
    db.add(invoice)
    db.flush()
    item = LineItem(
        user_id=user_id, invoice_id=invoice.id, line_no=1, description_raw="TV", qty=Decimal(1)
    )
    db.add(item)
    db.flush()
    row = Warranty(
        user_id=user_id,
        invoice_id=invoice.id,
        line_item_id=item.id,
        kind="standard",
        source="default",
        period_months=12,
        starts_on=ON,
        ends_on=add_months(ON, 12),
    )
    db.add(row)
    db.flush()
    return row.id


def test_warranties_are_isolated(clean_state: None) -> None:
    assert_isolated("warranties", make_warranty)


# --- demo data ---------------------------------------------------------------------------------


def test_demo_laptops_and_tv_get_default_warranties(
    db: Session, categories: None, owner_engine: Engine
) -> None:
    seeded = demo.seed_demo(db, PASSWORD, TODAY)
    assert seeded.warranties > 0
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT l.description_raw, w.source, w.period_months, w.starts_on = i.date "
                "FROM warranties w JOIN line_items l ON l.id = w.line_item_id "
                "JOIN invoices i ON i.id = w.invoice_id"
            )
        ).all()
    described = {description: (source, months, same) for description, source, months, same in rows}
    for name in ("MACBOOK AIR 13 M3 16GB", 'SAMSUNG 55" QLED TV', "LENOVO THINKPAD E14"):
        assert described.get(name) == ("default", 12, True), name
    assert all(source == "default" for source, _, _ in described.values())
