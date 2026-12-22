"""The type registry tables and `make seed-types` (S-10.1): seeding is idempotent, a saved version
never changes, one version per type is active, and only the system writes the registry."""

import json
import shutil
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.extraction.schema import CATEGORIES, compose_schema, load_base, load_category
from app.llm.schema_adapter import to_strict
from app.models import (
    Activation,
    InvoiceType,
    InvoiceTypeAlias,
    InvoiceTypeVersion,
    TypeProposal,
    User,
)
from app.registry.seed import (
    FALLBACK_ACCOUNT_TYPES,
    FALLBACK_CATEGORIES,
    FALLBACK_COUNTRIES,
    SeedError,
    fallback_key,
    main,
    read_seed_files,
    seed_types,
)
from tests.helpers import make_user

SCHEMAS = get_settings().schemas_path
MERCHANT_TYPES = {
    "amazon.in.tax_invoice",
    "amazon.ae.tax_invoice",
    "flipkart.in.tax_invoice",
    "myntra.in.tax_invoice",
}
FALLBACKS = {fallback_key(c, cat) for c in FALLBACK_COUNTRIES for cat in FALLBACK_CATEGORIES}
STATEMENT_FALLBACKS = {
    fallback_key(c, t) for c in FALLBACK_COUNTRIES for t in FALLBACK_ACCOUNT_TYPES
}
ALL_SEEDED = MERCHANT_TYPES | FALLBACKS | STATEMENT_FALLBACKS


def counts(db: Session) -> dict[str, int]:
    return {
        model.__tablename__: db.scalar(select(func.count()).select_from(model)) or 0
        for model in (InvoiceType, InvoiceTypeVersion, InvoiceTypeAlias)
    }


def active_versions(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(InvoiceType.key, InvoiceTypeVersion.version)
        .join(InvoiceTypeVersion, InvoiceTypeVersion.type_id == InvoiceType.id)
        .where(InvoiceTypeVersion.is_active)
    ).all()
    return {key: version for key, version in rows}


def version_of(db: Session, key: str, number: int) -> InvoiceTypeVersion:
    return db.scalars(
        select(InvoiceTypeVersion)
        .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
        .where(InvoiceType.key == key, InvoiceTypeVersion.version == number)
    ).one()


@pytest.fixture
def schemas_copy(tmp_path: Path) -> Path:
    """A writable copy of the real schemas folder, to add or change version files."""
    target = tmp_path / "schemas"
    shutil.copytree(SCHEMAS, target)
    return target


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


# --- The seed files ---


def test_the_seed_files_hold_the_merchant_types_and_every_fallback() -> None:
    keys = {seed.key for seed in read_seed_files(SCHEMAS)}
    assert keys == ALL_SEEDED
    assert len(FALLBACKS) == 22  # 2 countries x (10 category layers + general)
    assert {
        "generic.ae.bank_account",
        "generic.ae.credit_card",
        "generic.in.bank_account",
        "generic.in.credit_card",
    } == STATEMENT_FALLBACKS


@pytest.mark.parametrize("key", sorted(MERCHANT_TYPES))
def test_each_merchant_extension_composes_and_passes_the_strict_adapter(key: str) -> None:
    [seed] = [s for s in read_seed_files(SCHEMAS) if s.key == key]
    category = seed.hints["category"]
    assert category in CATEGORIES
    assert "{category}" in seed.prompt and "{region_rules}" in seed.prompt
    strict = to_strict(
        compose_schema(load_base(SCHEMAS), load_category(SCHEMAS, category), seed.schema_ext)
    )
    assert strict["properties"]["extras"]["additionalProperties"] is False
    line = strict["properties"]["line_items"]["items"]["properties"]
    assert line["extras"]["properties"]


def test_india_types_capture_gst_and_hsn() -> None:
    for seed in read_seed_files(SCHEMAS):
        if seed.key in MERCHANT_TYPES and ".in." in seed.key:
            assert seed.schema_ext is not None
            extras = seed.schema_ext["properties"]["extras"]["properties"]
            assert {"seller_gstin", "cgst", "sgst", "igst"} <= set(extras)
            line = seed.schema_ext["properties"]["line_items"]["items"]["properties"]
            assert "hsn_code" in line["extras"]["properties"]


def test_a_folder_that_isnt_a_type_key_is_refused(schemas_copy: Path) -> None:
    (schemas_copy / "types" / "Amazon UAE" / "v1").mkdir(parents=True)
    with pytest.raises(SeedError, match="not a type key"):
        read_seed_files(schemas_copy)


def test_bad_hints_are_refused_before_anything_is_written(db: Session, schemas_copy: Path) -> None:
    hints = schemas_copy / "types" / "myntra.in.tax_invoice" / "v1" / "hints.json"
    hints.write_text(json.dumps({"display_name": "Myntra", "category": "shoes"}))
    with pytest.raises(SeedError, match="category must be one of"):
        seed_types(db, schemas_copy)
    db.rollback()
    assert counts(db)["invoice_types"] == 0


def test_a_bank_statement_type_needs_an_account_type(db: Session, schemas_copy: Path) -> None:
    folder = schemas_copy / "types" / "hdfcbank.in.bank_account" / "v1"
    folder.mkdir(parents=True)
    (folder / "prompt.md").write_text("Read an HDFC statement. {region_rules}")
    (folder / "hints.json").write_text(
        json.dumps({"display_name": "HDFC savings", "family": "statement", "account_type": "fd"})
    )
    with pytest.raises(SeedError, match="account_type must be one of"):
        read_seed_files(schemas_copy)
    (folder / "hints.json").write_text(
        json.dumps(
            {"display_name": "HDFC savings", "family": "statement", "account_type": "bank_account"}
        )
    )
    seed_types(db, schemas_copy)
    type_ = db.scalars(
        select(InvoiceType).where(InvoiceType.key == "hdfcbank.in.bank_account")
    ).one()
    assert (type_.family, type_.category_or_account_type, type_.doc_kind) == (
        "statement",
        "bank_account",
        "bank_account",
    )


# --- Seeding ---


def test_seeding_creates_every_type_with_one_active_version(seeded: Session) -> None:
    db = seeded
    assert {t.key for t in db.scalars(select(InvoiceType))} == ALL_SEEDED
    active = active_versions(db)
    assert set(active) == ALL_SEEDED
    assert all(active[k] == 1 for k in MERCHANT_TYPES)
    assert all(active[k] == 4 for k in FALLBACKS)  # generic v4 is the prompt in use

    amazon = db.scalars(select(InvoiceType).where(InvoiceType.key == "amazon.ae.tax_invoice")).one()
    assert (amazon.family, amazon.country, amazon.merchant_or_bank) == ("invoice", "AE", "amazon")
    assert (amazon.doc_kind, amazon.category_or_account_type, amazon.origin) == (
        "tax_invoice",
        "ecommerce",
        "seed",
    )
    v1 = version_of(db, "amazon.ae.tax_invoice", 1)
    assert v1.activation == Activation.SEED and v1.activated_at is not None
    assert v1.source == "types/amazon.ae.tax_invoice/v1"
    assert v1.schema_ext is not None and "seller_trn" in json.dumps(v1.schema_ext)

    grocery = db.scalars(select(InvoiceType).where(InvoiceType.key == "generic.in.grocery")).one()
    assert (grocery.doc_kind, grocery.category_or_account_type) == (None, "grocery")
    assert version_of(db, "generic.in.grocery", 4).source == "types/generic/v4"

    # Statement fallbacks (S-25.1): family statement, keyed by account type.
    for key in STATEMENT_FALLBACKS:
        type_ = db.scalars(select(InvoiceType).where(InvoiceType.key == key)).one()
        assert type_.family == "statement"
        assert type_.doc_kind is None
        assert type_.category_or_account_type == key.rsplit(".", 1)[1]
        assert active[key] == 1
        version = version_of(db, key, 1)
        assert version.source == "types/generic_statement/v1"
        assert "{account_type}" in version.prompt and "{region_rules}" in version.prompt


def test_aliases_are_seeded_with_their_normalised_form(seeded: Session) -> None:
    rows = seeded.execute(
        select(InvoiceTypeAlias.alias, InvoiceTypeAlias.normalised_alias)
        .join(InvoiceType, InvoiceType.id == InvoiceTypeAlias.type_id)
        .where(InvoiceType.key == "amazon.ae.tax_invoice")
    ).all()
    assert ("Amazon UAE", "amazon uae") in rows
    # "Amazon.ae" and "Amazon.ae FZ LLC" are one alias once the legal form is removed.
    assert [n for _, n in rows].count("amazon ae") == 1


def test_seeding_twice_adds_nothing_and_changes_nothing(seeded: Session) -> None:
    db = seeded
    before = counts(db)
    snapshot = {
        (v.type_id, v.version): (v.prompt, v.source_sha256, v.activated_at, v.is_active)
        for v in db.scalars(select(InvoiceTypeVersion))
    }

    report = seed_types(db, SCHEMAS)
    db.commit()

    assert (report.types_added, report.versions_added, report.activated) == ([], [], [])
    assert (report.aliases_added, report.warnings) == (0, [])
    assert counts(db) == before
    db.expire_all()
    assert {
        (v.type_id, v.version): (v.prompt, v.source_sha256, v.activated_at, v.is_active)
        for v in db.scalars(select(InvoiceTypeVersion))
    } == snapshot


def test_a_changed_file_never_changes_the_saved_version(
    seeded: Session, schemas_copy: Path
) -> None:
    db = seeded
    prompt = schemas_copy / "types" / "amazon.in.tax_invoice" / "v1" / "prompt.md"
    prompt.write_text(prompt.read_text() + "\nA change.\n")

    report = seed_types(db, schemas_copy)
    db.commit()

    assert report.versions_added == []
    assert len(report.warnings) == 1 and "changed after it was seeded" in report.warnings[0]
    assert "A change." not in version_of(db, "amazon.in.tax_invoice", 1).prompt


def test_a_new_version_file_is_added_and_switched_on(seeded: Session, schemas_copy: Path) -> None:
    db = seeded
    folder = schemas_copy / "types" / "amazon.in.tax_invoice"
    shutil.copytree(folder / "v1", folder / "v2")
    (folder / "v2" / "prompt.md").write_text((folder / "v1" / "prompt.md").read_text() + "\nv2\n")

    report = seed_types(db, schemas_copy)
    db.commit()

    assert report.versions_added == ["amazon.in.tax_invoice v2"]
    assert report.activated == ["amazon.in.tax_invoice v2"]
    assert active_versions(db)["amazon.in.tax_invoice"] == 2
    assert not version_of(db, "amazon.in.tax_invoice", 1).is_active


def test_seeding_keeps_a_version_the_admin_chose(seeded: Session, schemas_copy: Path) -> None:
    db = seeded
    v1 = version_of(db, "amazon.in.tax_invoice", 1)
    v1.activation = Activation.MANUAL.value
    db.commit()
    folder = schemas_copy / "types" / "amazon.in.tax_invoice"
    shutil.copytree(folder / "v1", folder / "v2")
    (folder / "v2" / "prompt.md").write_text("Another prompt {category} {region_rules}\n")

    report = seed_types(db, schemas_copy)
    db.commit()

    assert report.versions_added == ["amazon.in.tax_invoice v2"]
    assert report.activated == []
    assert active_versions(db)["amazon.in.tax_invoice"] == 1


def test_a_rolled_back_version_is_never_switched_on_again(
    seeded: Session, schemas_copy: Path
) -> None:
    db = seeded
    folder = schemas_copy / "types" / "amazon.in.tax_invoice"
    shutil.copytree(folder / "v1", folder / "v2")
    (folder / "v2" / "prompt.md").write_text("Another prompt {category} {region_rules}\n")
    seed_types(db, schemas_copy)
    db.commit()
    # The admin rolls v2 back to v1 (S-10.3 will do this through the API).
    v2 = version_of(db, "amazon.in.tax_invoice", 2)
    now = db.scalar(select(func.now()))
    v2.is_active, v2.rolled_back_at = False, now
    db.flush()
    v1 = version_of(db, "amazon.in.tax_invoice", 1)
    v1.is_active, v1.activation = True, Activation.ROLLBACK.value
    db.commit()

    report = seed_types(db, schemas_copy)
    db.commit()

    assert report.activated == []
    assert active_versions(db)["amazon.in.tax_invoice"] == 1


def test_main_seeds_and_reports(db: Session, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--schemas", str(SCHEMAS)]) == 0
    out = capsys.readouterr().out
    assert f"Types added: {len(ALL_SEEDED)}" in out
    assert main(["--schemas", str(SCHEMAS)]) == 0
    assert "Types added: 0" in capsys.readouterr().out


def test_main_exits_with_1_on_a_bad_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--schemas", str(tmp_path)]) == 1
    assert "not found" in capsys.readouterr().err


# --- Constraints ---


def test_only_one_version_per_type_can_be_active(seeded: Session, schemas_copy: Path) -> None:
    db = seeded
    folder = schemas_copy / "types" / "amazon.in.tax_invoice"
    shutil.copytree(folder / "v1", folder / "v2")
    (folder / "v2" / "prompt.md").write_text("Another prompt {category} {region_rules}\n")
    version_of(db, "amazon.in.tax_invoice", 1).activation = Activation.MANUAL.value
    db.commit()
    seed_types(db, schemas_copy)  # adds v2, inactive
    db.commit()

    v2 = version_of(db, "amazon.in.tax_invoice", 2)
    now = db.scalar(select(func.now()))
    v2.is_active, v2.activated_at = True, now
    with pytest.raises(IntegrityError, match="uq_invoice_type_versions_one_active"):
        db.flush()


def test_a_saved_version_never_changes(seeded: Session) -> None:
    db = seeded
    version_id = version_of(db, "amazon.ae.tax_invoice", 1).id
    with pytest.raises(DBAPIError, match="never changes"):
        db.execute(
            update(InvoiceTypeVersion)
            .where(InvoiceTypeVersion.id == version_id)
            .values(prompt="Something else")
        )
    db.rollback()
    # Scores, activation and the spreadsheet layouts learned for it (S-25.4) may still change.
    db.execute(
        update(InvoiceTypeVersion)
        .where(InvoiceTypeVersion.id == version_id)
        .values(eval_scores={"header_accuracy": 0.97}, column_mapping={"layouts": []})
    )
    db.commit()
    with pytest.raises(DBAPIError, match="never changes"):
        db.execute(
            update(InvoiceTypeVersion)
            .where(InvoiceTypeVersion.id == version_id)
            .values(few_shots=[{"x": 1}])
        )
    db.rollback()


def test_type_keys_must_look_like_keys(db: Session) -> None:
    db.add(
        InvoiceType(
            key="Amazon UAE",
            family="invoice",
            display_name="x",
            merchant_or_bank="amazon",
            country="AE",
            origin="seed",
        )
    )
    with pytest.raises(IntegrityError, match="ck_invoice_types_key"):
        db.flush()


# --- Only the system writes the registry ---


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


def test_a_user_session_reads_the_registry(seeded: Session, asha: User) -> None:
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(InvoiceType)) == len(ALL_SEEDED)
        assert (db.scalar(select(func.count()).select_from(InvoiceTypeVersion)) or 0) > 0


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE invoice_types SET display_name = 'Hacked'",
        "DELETE FROM invoice_types",
        "UPDATE invoice_type_versions SET is_active = false",
        "DELETE FROM invoice_type_aliases",
        "DELETE FROM type_proposals",
    ],
)
def test_a_user_session_cant_change_the_registry(
    seeded: Session, asha: User, statement: str
) -> None:
    with user_session(asha.id) as db:
        result = db.execute(text(statement))
        assert result.rowcount == 0  # type: ignore[attr-defined]  # row-level security hides every row from writes
        db.commit()
    assert (
        active_versions(seeded)
        and seeded.scalar(
            select(InvoiceType.display_name).where(InvoiceType.key == "amazon.ae.tax_invoice")
        )
        == "Amazon.ae tax invoice"
    )


@pytest.mark.parametrize("table", ["invoice_types", "type_proposals", "invoice_type_aliases"])
def test_a_user_session_cant_add_to_the_registry(seeded: Session, asha: User, table: str) -> None:
    type_id = seeded.scalar(select(InvoiceType.id).limit(1))
    rows = {
        "invoice_types": "(key, family, display_name, merchant_or_bank, country, origin) "
        "VALUES ('evil.ae.tax_invoice', 'invoice', 'x', 'evil', 'AE', 'manual')",
        "type_proposals": "(key) VALUES ('evil.ae.tax_invoice')",
        "invoice_type_aliases": "(type_id, alias, normalised_alias) "
        f"VALUES ('{type_id}', 'x', 'x')",
    }
    with user_session(asha.id) as db, pytest.raises(DBAPIError, match="row-level security"):
        db.execute(text(f"INSERT INTO {table} {rows[table]}"))


def test_the_system_writes_proposals(db: Session) -> None:
    db.add(
        TypeProposal(
            key="noon.ae.tax_invoice",
            merchant="noon",
            country="AE",
            sample_documents=[uuid.uuid4()],
        )
    )
    db.commit()
    proposal = db.scalars(select(TypeProposal)).one()
    assert (proposal.status, proposal.attempts) == ("collecting", 0)
