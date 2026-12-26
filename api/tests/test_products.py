"""Product names (S-19.1, architecture §11).

The product_match call is always faked (`fake_product_match`); no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from rapidfuzz import fuzz
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.llm.base import LLMProviderError, check_request
from app.llm.schema_adapter import flatten, to_strict
from app.models import Invoice, LineItem, Product, ProductAlias, ProductUnit, User
from app.products import normalise as normalise_module
from app.products import service
from app.products.__main__ import main as products_cli
from app.products.normalise import parse
from app.products.service import (
    Known,
    Question,
    ask_model,
    build_request,
    candidates,
    load_prompt,
    match_invoice,
    read_answer,
)
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FakeRouter,
    extract_fixture,
    fake_extract,
    fake_product_match,
    jpeg,
    upload,
)
from tests.test_invoice_edit import form, saved

SCHEMAS = get_settings().schemas_path
L, KG, PCS = ProductUnit.LITRE, ProductUnit.KILOGRAM, ProductUnit.PIECE


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


def invoice_with(user_id: uuid.UUID, *descriptions: str) -> uuid.UUID:
    data = extract_fixture("grocery_ae")
    lines = [{**data["line_items"][0], "description": d} for d in descriptions]
    return saved(user_id, {**data, "line_items": lines})


def run(user_id: uuid.UUID, invoice_id: uuid.UUID, **kwargs: Any) -> service.Result:
    with user_session(user_id) as db:
        result = match_invoice(db, user_id, invoice_id, **kwargs)
        db.commit()
    return result


Line = tuple[str, str | None, Decimal | None, str | None]


def lines_of(user_id: uuid.UUID, invoice_id: uuid.UUID) -> list[Line]:
    """(description, product name, pack size, pack unit) per line, in printed order."""
    with user_session(user_id) as db:
        rows = db.execute(
            select(LineItem.description_raw, Product.name, LineItem.pack_size, LineItem.pack_unit)
            .outerjoin(Product, Product.id == LineItem.product_id)
            .where(LineItem.invoice_id == invoice_id)
            .order_by(LineItem.line_no)
        ).all()
    return [tuple(r) for r in rows]  # type: ignore[misc]


def product_ids(user_id: uuid.UUID, invoice_id: uuid.UUID) -> list[uuid.UUID | None]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(LineItem.product_id)
                .where(LineItem.invoice_id == invoice_id)
                .order_by(LineItem.line_no)
            )
        )


def products() -> list[tuple[str, str, str | None]]:
    with system_session() as db:
        rows = db.execute(select(Product.key, Product.name, Product.unit).order_by(Product.key))
        return [tuple(r) for r in rows]  # type: ignore[misc]


def aliases() -> dict[str, tuple[str, str, str | None]]:
    """alias → (product key, method, prompt version)."""
    with system_session() as db:
        rows = db.execute(
            select(
                ProductAlias.alias, Product.key, ProductAlias.method, ProductAlias.prompt_version
            ).join(Product, Product.id == ProductAlias.product_id)
        )
        return {r.alias: (r.key, r.method, r.prompt_version) for r in rows}


def names_asked(router: FakeRouter) -> list[list[str]]:
    """The numbered names (not their options) of each request sent to the model."""
    out = []
    for request in router.requests:
        body = request["messages"][0]["content"].split("<items>\n", 1)[1].split("\n</items>")[0]
        out.append([line.split(": ", 1)[1] for line in body.splitlines() if ": " in line])
    return out


def matches(*pairs: tuple[int, int]) -> dict[str, Any]:
    return {"items": [{"item": item, "match": match} for item, match in pairs]}


# --- normalising --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "key", "name", "size", "unit"),
    [
        ("Amul Taaza 1L", "amul taaza", "Amul Taaza", "1", L),
        ("AMUL TONED MILK 1 LTR", "amul toned milk", "Amul Toned Milk", "1", L),
        ("Amul Taaza Toned Milk 1 L", "amul taaza toned milk", "Amul Taaza Toned Milk", "1", L),
        ("Almarai Laban 6 x 200ml", "almarai laban", "Almarai Laban", "1.2", L),
        ("PEPSI CAN 330ML X 6", "pepsi", "Pepsi", "1.98", L),
        ("Al Ain Water 1,5L btl", "al ain water", "Al Ain Water", "1.5", L),
        ("Sunflower Oil 1,000 ml", "sunflower oil", "Sunflower Oil", "1", L),
        ("India Gate Basmati Rice 5kg", "india gate basmati rice", "India Gate Basmati Rice", "5", KG),  # noqa: E501
        ("Britannia Marie 250 g pkt", "britannia mary", "Britannia Marie", "0.25", KG),
        ("Nescafe Classic Jar 200gm", "nescafe classic", "Nescafe Classic", "0.2", KG),
        ("Eggs pack of 30", "egg", "Eggs", "30", PCS),
        ("Farm eggs 30 pcs", "farm egg", "Farm eggs", "30", PCS),
        ("Tomato 1kg", "tomato", "Tomato", "1", KG),
        ("Tomatoes - 1 kg", "tomato", "Tomatoes", "1", KG),
        ("Pampers Baby Dry Diapers Size 4, 9-14 kg, 44 pcs", "pamper baby dry diaper size 4 9 14 kg", "Pampers Baby Dry Diapers Size 4 9-14 kg", "44", PCS),  # noqa: E501
        ("Huggies Diaper Size 5 12 - 22 kg 40 pcs", "huggy diaper size 5 12 22 kg", "Huggies Diaper Size 5 12 22 kg", "40", PCS),  # noqa: E501
        ("Fine tissue box x6", "fine tissue", "Fine tissue", "6", PCS),
        ("Lipton Yellow Label tea", "lipton yellow label tea", "Lipton Yellow Label tea", None, None),  # noqa: E501
        ("Samsung Galaxy S24 256GB", "samsung galaxy s24 256gb", "Samsung Galaxy S24 256GB", None, None),  # noqa: E501
        ("1L", "", "", "1", L),
        ("", "", "", None, None),
    ],
)  # fmt: skip
def test_names_are_read_into_key_name_and_pack_size(
    raw: str, key: str, name: str, size: str | None, unit: ProductUnit | None
) -> None:
    parsed = parse(raw)
    assert (parsed.key, parsed.name, parsed.unit) == (key, name, unit)
    assert parsed.pack_size == (Decimal(size) if size else None)


@pytest.mark.parametrize(
    ("words", "stem"),
    [
        (("tomato", "tomatoes"), "tomato"),
        (("diaper", "diapers"), "diaper"),
        (("berry", "berries"), "berry"),
        (("cookie", "cookies"), "cooky"),
        (("peach", "peaches"), "peach"),
        (("box", "boxes"), "box"),
        (("glass", "glasses"), "glass"),
        (("egg", "eggs"), "egg"),
        (("hummus",), "hummus"),
        (("honey",), "honey"),
        (("galaxy",), "galaxy"),
        (("pie", "pies"), "pie"),
        (("s24",), "s24"),
        (("gas",), "gas"),
    ],
)
def test_singular_and_plural_words_have_one_stem(words: tuple[str, ...], stem: str) -> None:
    assert {normalise_module.stem(w) for w in words} == {stem}


def test_sizes_inside_words_are_not_read() -> None:
    assert parse("Super 98 petrol").pack_size is None
    assert parse("Galaxy S24 5G phone").pack_size is None  # 5G isn't 5 grams
    assert parse("Galaxy S24 5G phone").key == "galaxy s24 5g phone"


def test_candidates_need_a_compatible_unit() -> None:
    pool = [
        Known(uuid.uuid4(), "almarai laban up", "Almarai Laban Up", L),
        Known(uuid.uuid4(), "almarai laban powder", "Almarai Laban Powder", KG),
        Known(uuid.uuid4(), "almarai laban", "Almarai Laban", None),
        Known(uuid.uuid4(), "pepsi", "Pepsi", L),
    ]
    found = [k.key for k, _ in candidates(parse("Almarai Laban Up 500ml"), pool)]
    assert found == ["almarai laban up", "almarai laban"]  # best first; kg and Pepsi left out


# --- the AI request ------------------------------------------------------------------------------


def questions() -> list[Question]:
    taaza = Known(uuid.uuid4(), "amul taaza", "Amul Taaza", L)
    gold = Known(uuid.uuid4(), "amul gold", "Amul Gold", L)
    return [
        Question("amul toned milk 1 ltr", parse("AMUL TONED MILK 1 LTR"), (taaza, gold)),
        Question("amul butter 500g", parse("Amul Butter 500g"), (taaza,)),
    ]


def test_the_request_numbers_names_and_options() -> None:
    system, user = build_request(load_prompt(SCHEMAS), questions())
    assert "answer with the number of the known product" in system
    assert "2 name(s)" in user
    assert (
        "<items>\n1: Amul Toned Milk (1 L)\n   1. Amul Taaza (L)\n   2. Amul Gold (L)\n"
        "2: Amul Butter (0.5 kg)\n   1. Amul Taaza (L)\n</items>"
    ) in user


def test_the_schema_is_sendable_to_both_providers() -> None:
    _, user = build_request(load_prompt(SCHEMAS), questions())
    schema = load_prompt(SCHEMAS).schema
    check_request([{"role": "user", "content": user}], schema, "product_match")
    to_strict(schema)
    assert flatten(schema)["type"] == "object"


def test_answers_with_unknown_numbers_are_ignored() -> None:
    qs = questions()
    got = read_answer(
        {
            "items": [
                {"item": 1, "match": 2},
                {"item": 1, "match": 1},  # second answer for name 1
                {"item": 2, "match": 2},  # name 2 has one option
                {"item": 3, "match": 0},  # no name 3
            ]
        },
        qs,
    )
    assert got == {"amul toned milk 1 ltr": qs[0].options[1]}
    assert read_answer(matches((2, 0)), qs) == {"amul butter 500g": None}  # 0: a new product


def test_names_are_asked_in_batches_of_50(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    router = fake_product_match(monkeypatch)
    option = (Known(uuid.uuid4(), "amul taaza", "Amul Taaza", L),)
    batch = [Question(f"amul {n}", parse(f"Amul variant {n}"), option) for n in range(60)]
    ask_model(batch, user_id=asha.id, document_id=None)
    assert [len(names) for names in names_asked(router)] == [50, 10]
    assert {r["context"].prompt_version for r in router.requests} == {"product_match/v1"}
    assert {r["schema_name"] for r in router.requests} == {"product_match"}


# --- matching (the acceptance criterion) ---------------------------------------------------------

AMUL = ("Amul Taaza 1L", "AMUL TONED MILK 1 LTR", "Amul Taaza Toned Milk 1 L")


def test_three_amul_names_are_one_product_with_unit_l_and_size_1(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    # Sorted, "amul taaza 1l" comes first and is new. The other two look like it without being
    # near-identical, so both are asked in one call, each with Amul Taaza as option 1.
    router = fake_product_match(monkeypatch, matches((1, 1), (2, 1)))
    invoice_id = invoice_with(asha.id, *AMUL)

    result = run(asha.id, invoice_id)

    assert names_asked(router) == [["Amul Taaza Toned Milk (1 L)", "Amul Toned Milk (1 L)"]]
    assert products() == [("amul taaza", "Amul Taaza", "L")]
    assert len(set(product_ids(asha.id, invoice_id))) == 1
    assert lines_of(asha.id, invoice_id) == [
        (raw, "Amul Taaza", Decimal("1.000"), "L") for raw in AMUL
    ]
    assert result.by_method == {"new": 1, "ai": 2}
    assert aliases() == {
        "amul taaza 1l": ("amul taaza", "new", None),
        "amul taaza toned milk 1 l": ("amul taaza", "ai", "product_match/v1"),
        "amul toned milk 1 ltr": ("amul taaza", "ai", "product_match/v1"),
    }


def test_aliases_are_reused_for_any_user_without_asking_again(
    monkeypatch: pytest.MonkeyPatch, asha: User, ben: User
) -> None:
    router = fake_product_match(monkeypatch, matches((1, 1), (2, 1)))
    run(asha.id, invoice_with(asha.id, *AMUL))
    assert len(router.requests) == 1

    ben_invoice = invoice_with(ben.id, "amul toned milk, 1 ltr", "AMUL TAAZA 1L")
    result = run(ben.id, ben_invoice)

    assert len(router.requests) == 1  # no second call
    assert result.by_method == {"alias": 2}
    assert [name for _, name, _, _ in lines_of(ben.id, ben_invoice)] == ["Amul Taaza"] * 2
    assert len(products()) == 1
    assert len(aliases()) == 3


def test_running_again_adds_no_rows(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    fake_product_match(monkeypatch, matches((1, 1), (2, 1)))
    invoice_id = invoice_with(asha.id, *AMUL)
    run(asha.id, invoice_id)
    first = (lines_of(asha.id, invoice_id), products(), aliases())
    run(asha.id, invoice_id)
    assert (lines_of(asha.id, invoice_id), products(), aliases()) == first


def test_exact_keys_and_near_identical_names_need_no_ai(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    router = fake_product_match(monkeypatch)
    first = invoice_with(asha.id, "Almarai Fresh Milk 2L", "Pepsi 330ml")
    run(asha.id, first)
    second = invoice_with(asha.id, "ALMARAI FRESH MILK 1 LTR", "Almarai Fersh Milk 1L", "Lays")

    result = run(asha.id, second)

    assert router.requests == []
    assert result.by_method == {"exact": 1, "fuzzy": 1, "new": 1}
    assert [(name, size) for _, name, size, _ in lines_of(asha.id, second)] == [
        ("Almarai Fresh Milk", Decimal("1.000")),
        ("Almarai Fresh Milk", Decimal("1.000")),
        ("Lays", None),
    ]


def test_tomato_and_tomatoes_are_one_product(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    # S-34.16 acceptance: "Tomato 1kg" and "Tomatoes - 1 kg" group, without asking the AI, in one
    # invoice and across invoices.
    router = fake_product_match(monkeypatch)
    first = invoice_with(asha.id, "Tomato 1kg", "Tomatoes - 1 kg")
    run(asha.id, first)
    second = invoice_with(asha.id, "TOMATOES 500G")
    run(asha.id, second)

    assert router.requests == []
    assert products() == [("tomato", "Tomato", "kg")]
    assert len({*product_ids(asha.id, first), *product_ids(asha.id, second)}) == 1


def test_a_plural_key_saved_before_stems_still_matches(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    router = fake_product_match(monkeypatch)
    with system_session() as db:
        db.add(Product(key="tomatoes", name="Tomatoes", unit="kg"))
        db.commit()
    invoice_id = invoice_with(asha.id, "Tomato 1kg")

    result = run(asha.id, invoice_id)

    assert router.requests == []
    assert result.by_method == {"exact": 1}
    assert products() == [("tomatoes", "Tomatoes", "kg")]


def test_a_new_product_by_ai_answer(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    fake_product_match(monkeypatch, matches((1, 0)))
    run(asha.id, invoice_with(asha.id, "Amul Taaza 1L"))
    run(asha.id, invoice_with(asha.id, "Amul Gold 1L"))  # like Amul Taaza, so it was asked
    assert products() == [("amul gold", "Amul Gold", "L"), ("amul taaza", "Amul Taaza", "L")]
    assert aliases()["amul gold 1l"] == ("amul gold", "new", "product_match/v1")


def test_an_ai_failure_leaves_names_to_try_again(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    fake_product_match(monkeypatch, LLMProviderError("HTTP 503", status_code=503))
    invoice_id = invoice_with(asha.id, *AMUL)

    result = run(asha.id, invoice_id)

    assert result.unmatched == 2
    assert [name for _, name, _, _ in lines_of(asha.id, invoice_id)] == ["Amul Taaza", None, None]
    assert set(aliases()) == {"amul taaza 1l"}  # nothing remembered for the two asked about

    router = fake_product_match(monkeypatch, matches((1, 1), (2, 1)))
    assert run(asha.id, invoice_id, only_missing=True).by_method == {"ai": 2}
    assert len(router.requests) == 1
    assert len(set(product_ids(asha.id, invoice_id))) == 1


def test_without_ai_unclear_names_wait(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    router = fake_product_match(monkeypatch)
    invoice_id = invoice_with(asha.id, *AMUL)
    assert run(asha.id, invoice_id, use_ai=False).unmatched == 2
    assert router.requests == []


def test_fees_services_dining_and_travel_get_no_product(asha: User) -> None:
    invoice_id = invoice_with(asha.id, "Delivery charge", "Haircut", "Chicken biryani", "Pepsi")
    with user_session(asha.id) as db:
        rows = db.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice_id).order_by(LineItem.line_no)
        ).all()
        for row, nature in zip(rows, ("fee", "service", "dining", "consumable"), strict=True):
            row.purchase_nature = nature
        db.commit()
    result = run(asha.id, invoice_id)
    assert result.skipped == 3
    assert [name for _, name, _, _ in lines_of(asha.id, invoice_id)] == [None, None, None, "Pepsi"]


# --- global tables ------------------------------------------------------------------------------


def test_users_read_products_but_cant_write_them(asha: User) -> None:
    run(asha.id, invoice_with(asha.id, "Pepsi 330ml"))
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(Product)) == 1
        assert db.scalar(select(func.count()).select_from(ProductAlias)) == 1
        product_id = db.scalar(select(Product.id))
        with pytest.raises(DBAPIError):
            db.execute(text("INSERT INTO products (key, name) VALUES ('x', 'X')"))
        db.rollback()
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "INSERT INTO product_aliases (alias, product_id, method) "
                    "VALUES ('x', :p, 'new')"
                ),
                {"p": product_id},
            )
        db.rollback()
        db.execute(text("UPDATE products SET name = 'Hacked'"))  # sees no row it may change
        db.execute(text("DELETE FROM product_aliases"))
        db.commit()
    assert products() == [("pepsi", "Pepsi", "L")]
    assert len(aliases()) == 1


# --- in the pipeline, editing and the backfill ---------------------------------------------------


def test_uploads_get_products_and_a_reupload_uses_the_alias(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    data = extract_fixture("grocery_ae")
    fake_extract(
        monkeypatch,
        {**data, "line_items": [{**data["line_items"][0], "description": "Amul Taaza 1L"}]},
    )
    router = fake_product_match(monkeypatch)
    first, second = upload(asha_client, jpeg()), upload(asha_client, jpeg())
    with user_session(asha.id) as db:
        rows = db.execute(
            select(Invoice.document_id, Product.name, LineItem.pack_size)
            .join(LineItem, LineItem.invoice_id == Invoice.id)
            .join(Product, Product.id == LineItem.product_id)
        ).all()
    assert {tuple(r) for r in rows} == {
        (first, "Amul Taaza", Decimal("1.000")),
        (second, "Amul Taaza", Decimal("1.000")),
    }
    assert router.requests == []
    assert len(aliases()) == 1


def test_a_renamed_line_gets_its_new_product(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_product_match(monkeypatch)
    invoice_id = invoice_with(asha.id, "Pepsi 330ml")
    run(asha.id, invoice_id)
    body = form(asha_client.get(f"/invoices/{invoice_id}").json())
    body["line_items"][0]["description"] = "Lays Classic 170g"

    response = asha_client.put(f"/invoices/{invoice_id}", json=body)

    assert response.status_code == 200, response.text
    # Matched by the background task (eager in tests).
    assert lines_of(asha.id, invoice_id) == [
        ("Lays Classic 170g", "Lays Classic", Decimal("0.170"), "kg")
    ]


def test_match_products_fills_in_older_line_items(
    monkeypatch: pytest.MonkeyPatch, asha: User, ben: User, capsys: pytest.CaptureFixture[str]
) -> None:
    router = fake_product_match(monkeypatch, matches((1, 1), (2, 1)))
    asha_invoice = invoice_with(asha.id, *AMUL)
    ben_invoice = invoice_with(ben.id, "Pepsi 330ml")

    assert products_cli(["match"]) == 0

    assert len(set(product_ids(asha.id, asha_invoice))) == 1
    assert product_ids(ben.id, ben_invoice) != [None]
    assert len(router.requests) == 1
    out = capsys.readouterr().out
    assert "2 invoice(s) of 2 user(s): 2 ai, 2 new; 0 left without a product" in out

    assert products_cli(["match", "--no-ai"]) == 0  # nothing left to do
    assert "0 invoice(s)" in capsys.readouterr().out


# --- variants are never merged without asking (REVIEW H10) ---------------------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Samsung Galaxy S23 Ultra 256GB", "Samsung Galaxy S24 Ultra 256GB"),
        ("Lurpak Butter Salted 200g", "Lurpak Butter Unsalted 200g"),
        ("Pampers Baby Dry Diapers Size 4", "Pampers Baby Dry Diapers Size 5"),
        ("Almarai Full Fat Milk With Vitamins 1L", "Almarai Full Fat Milk Without Vitamins 1L"),
    ],
)
def test_near_identical_variants_are_asked_not_merged(
    monkeypatch: pytest.MonkeyPatch, asha: User, first: str, second: str
) -> None:
    # The names score 92 or more, but differ in a number or an opposite word: the AI decides.
    assert fuzz.token_sort_ratio(parse(first).key, parse(second).key) >= service.SURE_SCORE
    router = fake_product_match(monkeypatch, matches((1, 0)))
    run(asha.id, invoice_with(asha.id, first))

    result = run(asha.id, invoice_with(asha.id, second))

    assert len(router.requests) == 1
    assert result.by_method == {"new": 1}
    assert len(products()) == 2


def test_near_identical_spellings_are_still_merged_without_asking() -> None:
    assert not service.differs_in_variant("almarai fresh milk", "almarai fersh milk")
    assert not service.differs_in_variant("galaxy s24 ultra", "galaxy ultra s24")
    assert service.differs_in_variant("galaxy s23", "galaxy s24")
    assert service.differs_in_variant("lurpak salted", "lurpak unsalted")
    assert service.differs_in_variant("pampers size 4", "pampers size 5")
    assert service.differs_in_variant("milk with vitamins", "milk without vitamins")


def test_split_products_undoes_variant_merges_made_before_the_guard(
    monkeypatch: pytest.MonkeyPatch, asha: User, ben: User, capsys: pytest.CaptureFixture[str]
) -> None:
    # Before the guard, S24 was merged into S23 by name similarity alone, for both users.
    fake_product_match(monkeypatch)
    monkeypatch.setattr(service, "differs_in_variant", lambda a, b: False)
    s23 = invoice_with(asha.id, "Samsung Galaxy S23 Ultra 256GB")
    run(asha.id, s23)
    s24 = invoice_with(asha.id, "Samsung Galaxy S24 Ultra 256GB", "Almarai Fersh Milk 1L")
    ben_s24 = invoice_with(ben.id, "SAMSUNG GALAXY S24 ULTRA 256GB")
    run(asha.id, invoice_with(asha.id, "Almarai Fresh Milk 2L"))
    run(asha.id, s24)
    run(ben.id, ben_s24)
    assert product_ids(asha.id, s24)[0] == product_ids(asha.id, s23)[0]
    milk = product_ids(asha.id, s24)[1]
    monkeypatch.undo()

    router = fake_product_match(monkeypatch, matches((1, 0)))
    assert products_cli(["split"]) == 0

    assert len(router.requests) == 1  # one name, asked once for both users
    assert product_ids(asha.id, s24)[0] not in (None, product_ids(asha.id, s23)[0])
    assert product_ids(ben.id, ben_s24) == [product_ids(asha.id, s24)[0]]
    assert product_ids(asha.id, s24)[1] == milk  # a spelling merge stays
    assert aliases()["samsung galaxy s24 ultra 256gb"][1] == "new"
    assert "Split 1 merged name(s) off their product; 2 line item(s) matched again" in (
        capsys.readouterr().out
    )

    assert products_cli(["split"]) == 0  # nothing left to split
    assert "Split 0 merged name(s)" in capsys.readouterr().out
