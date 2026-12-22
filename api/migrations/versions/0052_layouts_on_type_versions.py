"""Spreadsheet layouts on statement type versions (S-25.4, architecture §9.3, §16).

`invoice_type_versions.column_mapping` is no longer one of a version's frozen columns. It holds
the CSV and Excel layouts learned for the type (`{"layouts": [...]}`): which column is which in a
bank's export, how its dates and amounts are written. They are facts about the bank's files, not
what the version tells the AI, and each is checked against the whole file before it is saved, so
they are added to the active version as banks' files arrive. Everything that decides how a version
reads a document (prompt, schema extension, detection hints, few-shots, model) stays frozen.

The trigger function is replaced with the same check, less `column_mapping`.

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FROZEN = (
    "type_id",
    "version",
    "prompt",
    "schema_ext",
    "detection_hints",
    "few_shots",
    "model_pref",
    "source",
    "source_sha256",
)


def _replace_function(columns: Sequence[str]) -> None:
    changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION invoice_type_versions_frozen() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF {changed} THEN
                RAISE EXCEPTION 'a saved type version never changes: add a new version'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )


def upgrade() -> None:
    _replace_function(_FROZEN)


def downgrade() -> None:
    _replace_function((*_FROZEN[:6], "column_mapping", *_FROZEN[6:]))
