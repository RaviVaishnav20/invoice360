"""Purchase type of line items, first pass (S-13.3)."""

import importlib.util
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app.categorise.nature import CategoryNature, purchase_nature
from app.config import get_settings
from app.db import user_session
from app.models import ItemCategoryCache, LineItem, PurchaseNature, User
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import extract_fixture
from tests.test_categories import load_migration
from tests.test_categorise import category_id, run
from tests.test_invoice_edit import form, saved

LAPTOP = ("Electronics", "Laptop")
ACCESSORIES = ("Electronics", "Accessories")
APPLIANCES = ("Appliances",)
FASHION = ("Fashion",)
BACKFILL = (
    Path(__file__).parents[1] / "migrations" / "versions" / "0024_line_item_purchase_nature.py"
)

D, C = PurchaseNature.DURABLE, PurchaseNature.CONSUMABLE


@pytest.fixture
def seeded(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def asha(db: Session, seeded: None) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


# --- the rule ----------------------------------------------------------------------------------

THRESHOLDED = CategoryNature(D, by_threshold=True)
THRESHOLD = Decimal("500")


@pytest.mark.parametrize(
    ("category", "value", "expected"),
    [
        (THRESHOLDED, Decimal("3499.00"), D),  # a laptop
        (THRESHOLDED, Decimal("500.00"), D),  # at the threshold
        (THRESHOLDED, Decimal("499.99"), C),  # a charger
        (THRESHOLDED, None, D),  # value unknown: the category default
        (CategoryNature(D, by_threshold=False), Decimal("40"), D),  # a cheap shirt stays durable
        (CategoryNature(C, by_threshold=False), Decimal("10"), C),  # milk
        (CategoryNature(PurchaseNature.DINING, by_threshold=False), None, PurchaseNature.DINING),
        (None, Decimal("3499"), None),  # uncategorised
    ],
)
def test_purchase_nature_rule(
    category: CategoryNature | None, value: Decimal | None, expected: PurchaseNature | None
) -> None:
    assert purchase_nature(category, value, THRESHOLD) == expected


# --- through categorisation -------------------------------------------------------------------


def line(description: str, total: str) -> dict[str, Any]:
    return {
        "description": description,
        "qty": "1",
        "unit": None,
        "unit_price": total,
        "line_total": total,
        "tax_rate": None,
        "tax_amount": None,
    }


def invoice(user_id: uuid.UUID, currency: str, *lines: dict[str, Any]) -> uuid.UUID:
    total = str(sum(Decimal(item["line_total"]) for item in lines))
    data = {
        **extract_fixture("grocery_ae"),
        "currency": currency,
        "subtotal": total,
        "tax_total": None,
        "grand_total": total,
        "line_items": list(lines),
    }
    return saved(user_id, data)


def cache_put(**paths: tuple[str, ...]) -> None:
    with system_session() as db:
        for description, path in paths.items():
            key = description.replace("_", " ")
            db.add(ItemCategoryCache(description=key, category_id=category_id(path)))
        db.commit()


def natures(user_id: uuid.UUID, invoice_id: uuid.UUID) -> dict[str, str | None]:
    with user_session(user_id) as db:
        rows = db.scalars(select(LineItem).where(LineItem.invoice_id == invoice_id))
        return {r.description_raw: r.purchase_nature for r in rows}


def test_a_laptop_is_durable_and_milk_consumable(asha: User) -> None:
    cache_put(
        dell_xps_13_laptop=LAPTOP,
        usb_c_cable=ACCESSORIES,
        philips_air_fryer=APPLIANCES,
        cotton_shirt=FASHION,
    )
    invoice_id = invoice(
        asha.id,
        "AED",
        line("Dell XPS 13 laptop", "3499.00"),
        line("USB-C cable", "25.00"),
        line("Philips air fryer", "449.00"),
        line("Cotton shirt", "40.00"),
        line("MILK 1L", "6.50"),  # keyword rule: Groceries > Dairy
        line("Mystery item", "12.00"),  # no category without the AI call
    )

    run(asha.id, invoice_id, use_ai=False)

    assert natures(asha.id, invoice_id) == {
        "Dell XPS 13 laptop": "durable",
        "USB-C cable": "consumable",
        "Philips air fryer": "consumable",  # under the AED 500 threshold
        "Cotton shirt": "durable",  # the threshold is for Electronics and Appliances only
        "MILK 1L": "consumable",
        "Mystery item": None,
    }
    run(asha.id, invoice_id, use_ai=False)  # running again changes nothing
    assert natures(asha.id, invoice_id)["Dell XPS 13 laptop"] == "durable"


def test_the_threshold_is_in_aed(asha: User) -> None:
    cache_put(ipad_10th_gen=LAPTOP, airpods=ACCESSORIES)
    # USD is pegged at 3.6725: USD 200 is AED 734.50, and USD 130 is AED 477.43.
    invoice_id = invoice(asha.id, "USD", line("iPad 10th gen", "200.00"), line("AirPods", "130.00"))
    run(asha.id, invoice_id, use_ai=False)
    assert natures(asha.id, invoice_id) == {"iPad 10th gen": "durable", "AirPods": "consumable"}


def test_the_threshold_is_a_setting(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    cache_put(usb_c_cable=ACCESSORIES)
    monkeypatch.setattr(get_settings(), "durable_min_aed", Decimal("20"))
    invoice_id = invoice(asha.id, "AED", line("USB-C cable", "25.00"))
    run(asha.id, invoice_id, use_ai=False)
    assert natures(asha.id, invoice_id) == {"USB-C cable": "durable"}


def test_the_only_item_without_a_price_is_worth_the_invoice_total(asha: User) -> None:
    # S-34.3: an order confirmation prints only the order's total. USD 130 is AED 477.43.
    cache_put(airpods=ACCESSORIES)
    unpriced = {**line("AirPods", "0"), "unit_price": None, "line_total": None}
    data = {**extract_fixture("grocery_ae"), "currency": "USD", "subtotal": None, "tax_total": None}
    invoice_id = saved(asha.id, {**data, "grand_total": "130.00", "line_items": [unpriced]})
    run(asha.id, invoice_id, use_ai=False)
    assert natures(asha.id, invoice_id) == {"AirPods": "consumable"}  # under the AED threshold

    two = [unpriced, {**unpriced, "description": "AirPods case"}]  # the total is never split
    data = {**data, "invoice_no": "INV-2", "grand_total": "130.00", "line_items": two}
    invoice_id = saved(asha.id, data)
    cache_put(airpods_case=ACCESSORIES)
    run(asha.id, invoice_id, use_ai=False)
    assert natures(asha.id, invoice_id) == {"AirPods": "durable", "AirPods case": "durable"}


def test_recategorising_an_item_changes_its_nature(asha: User, asha_client: TestClient) -> None:
    invoice_id = invoice(asha.id, "AED", line("MILK 1L", "1200.00"))
    run(asha.id, invoice_id, use_ai=False)
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    assert detail["line_items"][0]["purchase_nature"] == "consumable"

    response = asha_client.put(
        f"/invoices/{invoice_id}/lines/{detail['line_items'][0]['id']}/category",
        json={"category_id": str(category_id(LAPTOP))},
    )

    assert response.status_code == 200, response.text
    assert response.json()["line_items"][0]["purchase_nature"] == "durable"

    cleared = asha_client.put(
        f"/invoices/{invoice_id}/lines/{detail['line_items'][0]['id']}/category",
        json={"category_id": None},
    )
    assert cleared.json()["line_items"][0]["purchase_nature"] is None


def test_editing_the_amount_moves_an_item_across_the_threshold(
    asha: User, asha_client: TestClient
) -> None:
    cache_put(dell_xps_13_laptop=LAPTOP)
    invoice_id = invoice(asha.id, "AED", line("Dell XPS 13 laptop", "3499.00"))
    run(asha.id, invoice_id, use_ai=False)
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    body = form(detail, subtotal="349.90", grand_total="349.90")
    body["line_items"][0].update(unit_price="349.90", line_total="349.90")

    response = asha_client.put(f"/invoices/{invoice_id}", json=body)

    assert response.status_code == 200, response.text
    assert natures(asha.id, invoice_id) == {"Dell XPS 13 laptop": "consumable"}


def test_the_migration_fills_in_existing_items(owner_engine: Engine, asha: User) -> None:
    cache_put(dell_xps_13_laptop=LAPTOP, usb_c_cable=ACCESSORIES)
    invoice_id = invoice(
        asha.id,
        "AED",
        line("Dell XPS 13 laptop", "3499.00"),
        line("USB-C cable", "25.00"),
        line("MILK 1L", "6.50"),
    )
    run(asha.id, invoice_id, use_ai=False)
    spec = importlib.util.spec_from_file_location("nature_migration", BACKFILL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with owner_engine.begin() as conn:  # as the migration runs: the owner sees every row
        conn.execute(text("UPDATE line_items SET purchase_nature = NULL"))
        conn.execute(text(module._BACKFILL))
    assert natures(asha.id, invoice_id) == {
        "Dell XPS 13 laptop": "durable",
        "USB-C cable": "consumable",
        "MILK 1L": "consumable",
    }
