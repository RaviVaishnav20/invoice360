"""Line-item categorisation with a cache (S-13.2, architecture §11).

The item_category call is always faked (`fake_item_category`); no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.categorise import service
from app.categorise.service import (
    Tree,
    ask_model,
    build_request,
    categorise_invoice,
    load_prompt,
    load_tree,
    match_rule,
    normalise,
    read_answer,
)
from app.config import get_settings
from app.db import user_session
from app.llm.base import LLMProviderError, check_request
from app.llm.schema_adapter import flatten, to_strict
from app.main import app
from app.models import (
    Category,
    Invoice,
    ItemCategoryCache,
    LineItem,
    User,
    UserCategoryOverride,
)
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import (
    FULL_PATH,
    FakeRouter,
    extract_fixture,
    fake_extract,
    fake_item_category,
    fake_triage,
    jpeg,
    path_of,
    triage_fixture,
    upload,
)
from tests.test_categories import load_migration
from tests.test_invoice_edit import form, saved

SCHEMAS = get_settings().schemas_path

DAIRY = ("Groceries", "Dairy")
ACCESSORIES = ("Electronics", "Accessories")
OTHER = ("Other",)


@pytest.fixture
def seeded(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def asha(db: Session, seeded: None) -> User:
    return make_user(db)


@pytest.fixture
def ben(db: Session, seeded: None) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def ben_client(ben: User) -> Iterator[TestClient]:
    with signed_in(ben.email) as client:
        yield client


def tree() -> Tree:
    with system_session() as db:
        return load_tree(db)


def category_id(path: tuple[str, ...]) -> uuid.UUID:
    return tree().by_path()[tuple(p.casefold() for p in path)]


def number_of(path: tuple[str, ...]) -> int:
    """The category's number in the prompt (1-based, tree order)."""
    return [e.id for e in tree().entries].index(category_id(path)) + 1


def answer(*items: tuple[int, tuple[str, ...]]) -> dict[str, Any]:
    """An item_category answer: (item number, category path) pairs."""
    return {"items": [{"item": n, "category": number_of(path)} for n, path in items]}


def invoice_with(user_id: uuid.UUID, *descriptions: str) -> uuid.UUID:
    """A processed invoice whose line items have `descriptions` (categorised as the pipeline
    would only if the caller runs it)."""
    data = extract_fixture("grocery_ae")
    lines = [{**data["line_items"][0], "description": d} for d in descriptions]
    return saved(user_id, {**data, "line_items": lines})


def lines_of(user_id: uuid.UUID, invoice_id: uuid.UUID) -> list[tuple[str, str | None, str | None]]:
    """(description, category label, source) per line, in printed order."""
    with user_session(user_id) as db:
        labels = {e.id: e.label for e in load_tree(db).entries}
        rows = db.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice_id).order_by(LineItem.line_no)
        )
        return [
            (
                r.description_raw,
                labels.get(r.category_id) if r.category_id else None,
                r.category_source,
            )
            for r in rows
        ]


def run(user_id: uuid.UUID, invoice_id: uuid.UUID, **kwargs: Any) -> service.Result:
    with user_session(user_id) as db:
        document_id = db.scalar(select(Invoice.document_id).where(Invoice.id == invoice_id))
        result = categorise_invoice(db, user_id, invoice_id, document_id=document_id, **kwargs)
        db.commit()
    return result


def cache_put(description: str, path: tuple[str, ...]) -> None:
    with system_session() as db:
        db.add(ItemCategoryCache(description=description, category_id=category_id(path)))
        db.commit()


def cached() -> dict[str, uuid.UUID]:
    with system_session() as db:
        return {r.description: r.category_id for r in db.scalars(select(ItemCategoryCache)).all()}


def items_asked(router: FakeRouter) -> list[list[str]]:
    """The item lines of each request sent to the model."""
    out = []
    for request in router.requests:
        content = request["messages"][0]["content"]
        body = content.split("<items>\n", 1)[1].split("\n</items>", 1)[0]
        out.append([line.split(": ", 1)[1] for line in body.splitlines()])
    return out


# --- normalising and rules -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        ("AMUL TAAZA 1L", "amul taaza 1l"),
        ("  Amul  Taaza,  1L. ", "amul taaza 1l"),
        ("Laban_Up (Al-Ain)", "laban up al ain"),
        ("\uff2d\uff29\uff2c\uff2b", "milk"),  # full-width letters
        ("***", ""),
    ],
)
def test_descriptions_are_normalised(raw: str, key: str) -> None:
    assert normalise(raw) == key


def test_long_descriptions_fit_the_key_column() -> None:
    assert len(normalise("word " * 200)) <= service.DESCRIPTION_MAX


def test_rules_match_whole_words_only(seeded: None) -> None:
    rules = load_prompt(SCHEMAS).rules
    by_path = tree().by_path()
    assert match_rule("almarai milk 1l", rules, by_path) == category_id(DAIRY)
    assert match_rule("milkshake powder", rules, by_path) is None
    assert match_rule("super 98 petrol", rules, by_path) == category_id(("Fuel and transport",))
    assert match_rule("amul taaza 1l", rules, by_path) is None  # left to the AI on purpose


def test_a_rule_whose_category_is_gone_is_skipped(seeded: None) -> None:
    rules = load_prompt(SCHEMAS).rules
    by_path = {k: v for k, v in tree().by_path().items() if k != ("groceries", "dairy")}
    assert match_rule("almarai milk 1l", rules, by_path) is None


# --- the AI request ------------------------------------------------------------------------------


def test_the_request_numbers_categories_and_items(seeded: None) -> None:
    system, user, schema = build_request(load_prompt(SCHEMAS), tree(), ["amul taaza 1l", "x"])
    assert f"{number_of(DAIRY)}. Groceries > Dairy" in system
    assert "{categories}" not in system
    assert "<items>\n1: amul taaza 1l\n2: x\n</items>" in user
    assert "2 item(s)" in user
    enum = schema["properties"]["items"]["items"]["properties"]["category"]["enum"]
    assert enum == list(range(1, len(tree().entries) + 1))
    # The file on disk keeps its empty placeholder (the request has a copy).
    assert (
        load_prompt(SCHEMAS).schema["properties"]["items"]["items"]["properties"]["category"][
            "enum"
        ]
        == []
    )


def test_the_schema_is_sendable_to_both_providers(seeded: None) -> None:
    _, user, schema = build_request(load_prompt(SCHEMAS), tree(), ["amul taaza 1l"])
    check_request([{"role": "user", "content": user}], schema, "item_category")
    to_strict(schema)
    assert flatten(schema)["type"] == "object"


def test_answers_with_unknown_numbers_are_ignored(seeded: None) -> None:
    t = tree()
    got = read_answer(
        {
            "items": [
                {"item": 1, "category": number_of(DAIRY)},
                {"item": 1, "category": number_of(OTHER)},  # second answer for item 1
                {"item": 3, "category": 1},  # no item 3
                {"item": 2, "category": len(t.entries) + 1},  # no such category
            ]
        },
        t,
        ["amul taaza 1l", "x"],
    )
    assert got == {"amul taaza 1l": category_id(DAIRY)}


def test_items_are_asked_in_batches_of_100(
    monkeypatch: pytest.MonkeyPatch, seeded: None, db: Session
) -> None:
    router = fake_item_category(monkeypatch)
    user = make_user(db)
    ask_model(tree(), [f"item {n}" for n in range(150)], user_id=user.id, document_id=None)
    assert [len(batch) for batch in items_asked(router)] == [100, 50]
    assert {r["context"].prompt_version for r in router.requests} == {"item_category/v1"}


# --- the order: overrides, rules, cache, AI ------------------------------------------------------


def test_rules_then_cache_then_ai(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    router = fake_item_category(monkeypatch, answer((1, DAIRY)))
    cache_put("usb c cable", ACCESSORIES)
    cache_put("almarai milk 1l", OTHER)  # a rule matches first; the cache isn't used
    invoice_id = invoice_with(asha.id, "ALMARAI MILK 1L", "USB-C cable", "AMUL TAAZA 1L")

    result = run(asha.id, invoice_id)

    assert lines_of(asha.id, invoice_id) == [
        ("ALMARAI MILK 1L", "Groceries > Dairy", "rule"),
        ("USB-C cable", "Electronics > Accessories", "cache"),
        ("AMUL TAAZA 1L", "Groceries > Dairy", "ai"),
    ]
    assert items_asked(router) == [["amul taaza 1l"]]  # only what nothing else knew
    assert result.by_source == {"rule": 1, "cache": 1, "ai": 1}
    assert cached()["amul taaza 1l"] == category_id(DAIRY)  # remembered for everyone


def test_overrides_win_for_their_user_only(
    monkeypatch: pytest.MonkeyPatch, asha: User, ben: User
) -> None:
    router = fake_item_category(monkeypatch)
    cache_put("usb c cable", ACCESSORIES)
    with user_session(asha.id) as db:
        for description in ("almarai milk 1l", "usb c cable"):
            db.add(
                UserCategoryOverride(
                    user_id=asha.id, description=description, category_id=category_id(OTHER)
                )
            )
        db.commit()
    asha_invoice = invoice_with(asha.id, "ALMARAI MILK 1L", "USB-C cable")
    ben_invoice = invoice_with(ben.id, "ALMARAI MILK 1L", "USB-C cable")

    run(asha.id, asha_invoice)
    run(ben.id, ben_invoice)

    assert lines_of(asha.id, asha_invoice) == [
        ("ALMARAI MILK 1L", "Other", "override"),
        ("USB-C cable", "Other", "override"),
    ]
    assert lines_of(ben.id, ben_invoice) == [
        ("ALMARAI MILK 1L", "Groceries > Dairy", "rule"),
        ("USB-C cable", "Electronics > Accessories", "cache"),
    ]
    assert router.requests == []


def test_the_same_description_is_asked_once(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    router = fake_item_category(monkeypatch, answer((1, DAIRY)))
    invoice_id = invoice_with(asha.id, "AMUL TAAZA 1L", "Amul Taaza 1L")
    run(asha.id, invoice_id)
    assert items_asked(router) == [["amul taaza 1l"]]
    assert [c for _, c, _ in lines_of(asha.id, invoice_id)] == ["Groceries > Dairy"] * 2


def test_an_ai_failure_leaves_items_uncategorised(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    fake_item_category(monkeypatch, LLMProviderError("HTTP 503", status_code=503))
    invoice_id = invoice_with(asha.id, "ALMARAI MILK 1L", "AMUL TAAZA 1L")
    result = run(asha.id, invoice_id)
    assert lines_of(asha.id, invoice_id) == [
        ("ALMARAI MILK 1L", "Groceries > Dairy", "rule"),
        ("AMUL TAAZA 1L", None, None),
    ]
    assert result.uncategorised == 1
    assert cached() == {}


def test_running_again_adds_no_rows(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    router = fake_item_category(monkeypatch, answer((1, DAIRY)))
    invoice_id = invoice_with(asha.id, "AMUL TAAZA 1L")
    run(asha.id, invoice_id)
    first = lines_of(asha.id, invoice_id)
    run(asha.id, invoice_id)
    assert lines_of(asha.id, invoice_id) == [("AMUL TAAZA 1L", "Groceries > Dairy", "cache")]
    assert first[0][1] == "Groceries > Dairy"
    assert len(cached()) == 1
    assert len(router.requests) == 1


def test_no_categories_means_no_ai_call(
    monkeypatch: pytest.MonkeyPatch, db: Session
) -> None:  # the tree is empty: `seeded` isn't used
    router = fake_item_category(monkeypatch)
    user = make_user(db)
    invoice_id = invoice_with(user.id, "AMUL TAAZA 1L")
    assert run(user.id, invoice_id).uncategorised == 1
    assert router.requests == []


# --- in the pipeline (the acceptance criterion) --------------------------------------------------


def finished(user_id: uuid.UUID, document_id: uuid.UUID) -> bool:
    """The document went all the way through the pipeline (the one-line receipt's totals don't
    add up, so it ends in review)."""
    path = path_of(user_id, document_id)
    return path[: len(FULL_PATH) - 1] == FULL_PATH[:-1] and path[-1] in {
        ("validating", "processed"),
        ("validating", "needs_review"),
    }


def amul_receipt() -> dict[str, Any]:
    data = extract_fixture("grocery_ae")
    line = {**data["line_items"][1], "description": "AMUL TAAZA 1L"}
    return {**data, "line_items": [line]}


def test_amul_lands_in_dairy_and_a_reupload_uses_the_cache(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, {**triage_fixture("amazon_invoice"), "category": "grocery"})
    fake_extract(monkeypatch, amul_receipt())
    router = fake_item_category(monkeypatch, answer((1, DAIRY)))

    first = upload(asha_client, jpeg())
    assert finished(asha.id, first)
    [request] = router.requests
    assert request["context"].document_id == first
    assert request["context"].user_id == asha.id

    second = upload(asha_client, jpeg())  # a new photo of the same receipt
    assert finished(asha.id, second)
    assert len(router.requests) == 1  # no second AI call

    with user_session(asha.id) as db:
        rows = db.execute(
            select(Invoice.document_id, LineItem.category_id, LineItem.category_source).join(
                LineItem, LineItem.invoice_id == Invoice.id
            )
        ).all()
    assert {(d, c, s) for d, c, s in rows} == {
        (first, category_id(DAIRY), "ai"),
        (second, category_id(DAIRY), "cache"),
    }
    detail = asha_client.get(f"/invoices/{invoice_of(asha.id, second)}").json()
    assert detail["line_items"][0]["category"] == "Groceries > Dairy"
    assert detail["line_items"][0]["category_source"] == "cache"


def test_an_ai_failure_doesnt_fail_the_document(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_extract(monkeypatch, amul_receipt())
    fake_item_category(monkeypatch, LLMProviderError("HTTP 503", status_code=503))
    document_id = upload(asha_client, jpeg())
    assert finished(asha.id, document_id)


def invoice_of(user_id: uuid.UUID, document_id: uuid.UUID) -> uuid.UUID:
    with user_session(user_id) as db:
        return db.scalars(select(Invoice.id).where(Invoice.document_id == document_id)).one()


# --- recategorising from the detail page ---------------------------------------------------------


def put_category(
    client: TestClient, invoice_id: uuid.UUID, line_id: str, category: uuid.UUID | None
) -> Any:
    return client.put(
        f"/invoices/{invoice_id}/lines/{line_id}/category",
        json={"category_id": str(category) if category else None},
    )


def test_a_user_recategorises_an_item_and_it_is_remembered(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_item_category(monkeypatch, answer((1, DAIRY)))
    invoice_id = invoice_with(asha.id, "AMUL TAAZA 1L")
    run(asha.id, invoice_id)
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    line = detail["line_items"][0]

    response = put_category(asha_client, invoice_id, line["id"], category_id(OTHER))

    assert response.status_code == 200, response.text
    out = response.json()["line_items"][0]
    assert (out["category"], out["category_source"]) == ("Other", "user")
    assert response.json()["review_status"] == detail["review_status"]  # not a correction
    assert response.json()["corrections_count"] == 0

    # Running again never changes a hand-picked item.
    run(asha.id, invoice_id)
    assert lines_of(asha.id, invoice_id) == [("AMUL TAAZA 1L", "Other", "user")]

    # The next invoice with the same item uses the override, not the cache.
    later = invoice_with(asha.id, "Amul Taaza 1L")
    run(asha.id, later)
    assert lines_of(asha.id, later) == [("Amul Taaza 1L", "Other", "override")]
    assert len(router.requests) == 1
    assert cached()["amul taaza 1l"] == category_id(DAIRY)  # the global cache is unchanged


def test_changing_the_choice_again_updates_the_override(
    asha: User, asha_client: TestClient
) -> None:
    invoice_id = invoice_with(asha.id, "AMUL TAAZA 1L")
    line_id = asha_client.get(f"/invoices/{invoice_id}").json()["line_items"][0]["id"]
    put_category(asha_client, invoice_id, line_id, category_id(OTHER))
    put_category(asha_client, invoice_id, line_id, category_id(DAIRY))
    with user_session(asha.id) as db:
        rows = db.scalars(select(UserCategoryOverride)).all()
        assert [(r.description, r.category_id) for r in rows] == [
            ("amul taaza 1l", category_id(DAIRY))
        ]


def test_clearing_a_category_forgets_the_override(asha: User, asha_client: TestClient) -> None:
    invoice_id = invoice_with(asha.id, "AMUL TAAZA 1L")
    line_id = asha_client.get(f"/invoices/{invoice_id}").json()["line_items"][0]["id"]
    put_category(asha_client, invoice_id, line_id, category_id(OTHER))
    response = put_category(asha_client, invoice_id, line_id, None)
    assert response.status_code == 200
    assert response.json()["line_items"][0]["category"] is None
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(UserCategoryOverride)) == 0
    # Later runs, and saving the form, don't fill it in again.
    cache_put("amul taaza 1l", DAIRY)
    run(asha.id, invoice_id)
    body = form(asha_client.get(f"/invoices/{invoice_id}").json())
    body["line_items"][0]["qty"] = "3"
    assert asha_client.put(f"/invoices/{invoice_id}", json=body).status_code == 200
    assert lines_of(asha.id, invoice_id) == [("AMUL TAAZA 1L", None, "user")]


def test_recategorising_checks_the_line_and_the_category(
    asha: User, ben: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    invoice_id = invoice_with(asha.id, "AMUL TAAZA 1L")
    line_id = asha_client.get(f"/invoices/{invoice_id}").json()["line_items"][0]["id"]

    assert put_category(ben_client, invoice_id, line_id, category_id(OTHER)).status_code == 404
    assert put_category(asha_client, invoice_id, str(uuid.uuid4()), None).status_code == 404
    assert put_category(asha_client, invoice_id, line_id, uuid.uuid4()).status_code == 422
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(UserCategoryOverride)) == 0


def test_signed_out_users_cant_recategorise(asha: User) -> None:
    invoice_id = invoice_with(asha.id, "AMUL TAAZA 1L")
    with TestClient(app) as client:
        response = put_category(client, invoice_id, str(uuid.uuid4()), None)
    assert response.status_code == 401


def test_a_renamed_or_added_line_is_categorised_again(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_item_category(monkeypatch, answer((1, ACCESSORIES)))
    invoice_id = invoice_with(asha.id, "ALMARAI MILK 1L")
    run(asha.id, invoice_id)
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    body = form(detail)
    body["line_items"][0]["description"] = "KHUBZ ARABIC BREAD"
    body["line_items"].append({**body["line_items"][0], "id": None, "description": "HDMI lead"})

    response = asha_client.put(f"/invoices/{invoice_id}", json=body)

    assert response.status_code == 200, response.text
    # Rules in the request; the AI pass for the rest ran from the queue (eager in tests).
    assert items_asked(router) == [["hdmi lead"]]
    assert lines_of(asha.id, invoice_id) == [
        ("KHUBZ ARABIC BREAD", "Groceries > Bakery", "rule"),
        ("HDMI lead", "Electronics > Accessories", "ai"),
    ]


def test_an_edit_that_keeps_descriptions_keeps_categories(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_item_category(monkeypatch)
    invoice_id = invoice_with(asha.id, "AMUL TAAZA 1L")
    line_id = asha_client.get(f"/invoices/{invoice_id}").json()["line_items"][0]["id"]
    put_category(asha_client, invoice_id, line_id, category_id(OTHER))
    body = form(asha_client.get(f"/invoices/{invoice_id}").json())
    body["line_items"][0]["qty"] = "2"
    assert asha_client.put(f"/invoices/{invoice_id}", json=body).status_code == 200
    assert lines_of(asha.id, invoice_id) == [("AMUL TAAZA 1L", "Other", "user")]
    assert router.requests == []


# --- tables: isolation, write rules, deleting a category -----------------------------------------


def test_user_category_overrides_are_isolated(seeded: None) -> None:
    other = category_id(OTHER)

    def make_override(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        row = UserCategoryOverride(
            user_id=user_id, description=f"item {uuid.uuid4().hex}", category_id=other
        )
        db.add(row)
        db.flush()
        return row.id

    assert_isolated("user_category_overrides", make_override)


def test_users_read_the_cache_but_cant_write_it(asha: User) -> None:
    cache_put("usb c cable", ACCESSORIES)
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(ItemCategoryCache)) == 1
        with pytest.raises(DBAPIError):
            db.execute(
                text("INSERT INTO item_category_cache (description, category_id) VALUES ('x', :c)"),
                {"c": category_id(OTHER)},
            )
        db.rollback()
        db.execute(text("DELETE FROM item_category_cache"))  # sees no row it may delete
        db.commit()
        db.rollback()
    assert len(cached()) == 1


def test_deleting_a_category_uncategorises_its_items(asha: User) -> None:
    invoice_id = invoice_with(asha.id, "HDMI lead")
    cache_put("hdmi lead", ACCESSORIES)
    run(asha.id, invoice_id)
    with user_session(asha.id) as db:
        db.add(
            UserCategoryOverride(
                user_id=asha.id, description="hdmi cable", category_id=category_id(ACCESSORIES)
            )
        )
        db.commit()

    with system_session() as db:
        db.execute(delete(Category).where(Category.id == category_id(ACCESSORIES)))
        db.commit()

    assert lines_of(asha.id, invoice_id) == [("HDMI lead", None, "cache")]
    assert cached() == {}
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(UserCategoryOverride)) == 0
