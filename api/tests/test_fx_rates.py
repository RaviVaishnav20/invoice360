"""Exchange-rate store and conversion (S-12.1, architecture §6.2).

ECB files are small fixtures shaped like the real ones (`tests/fixtures/fx/`); no test calls the
network. In the history fixture, Thursday 2024-03-07 and Friday 2024-03-08 have rates, Saturday
9th and Sunday 10th don't (ECB publishes on business days), Monday 11th does.
"""

import datetime as dt
import io
import zipfile
from decimal import Decimal, localcontext
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.db import user_session
from app.fx import ecb
from app.fx.rates import (
    AED_PER_USD,
    NoRate,
    aed_value,
    latest_ecb_date,
    rate,
    set_manual,
    store_ecb,
)
from app.models import FxRate, FxSource
from app.registry.admin import system_session
from tests.helpers import make_user

FIXTURES = Path(__file__).parent / "fixtures" / "fx"
FRIDAY = dt.date(2024, 3, 8)
SATURDAY = dt.date(2024, 3, 9)
SUNDAY = dt.date(2024, 3, 10)
MONDAY = dt.date(2024, 3, 11)

# ECB, Friday 2024-03-08: 1 EUR = 1.0942 USD = 90.5375 INR.
USD_PER_EUR = Decimal("1.0942")
INR_PER_EUR = Decimal("90.5375")


def history() -> ecb.EcbRates:
    return ecb.parse_csv((FIXTURES / "eurofxref-hist.csv").read_text())


def zipped(name: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, (FIXTURES / name).read_text())
    return buffer.getvalue()


def rounded(value: Decimal, digits: int = 12) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = digits
        return +value


@pytest.fixture
def loaded(db: Session) -> Session:
    with system_session() as system:
        store_ecb(system, history())
        system.commit()
    return db


# --- Reading ECB files ---


def test_parses_the_history_file_and_skips_missing_rates() -> None:
    rates = history()
    assert sorted(rates) == [dt.date(2024, 2, 26), dt.date(2024, 3, 7), FRIDAY, MONDAY]
    assert rates[FRIDAY] == {"USD": USD_PER_EUR, "JPY": Decimal("160.85"), "INR": INR_PER_EUR}
    assert "CYP" not in rates[FRIDAY]  # N/A


def test_parses_the_daily_file_with_its_long_date_and_spaces() -> None:
    rates = ecb.parse_csv(ecb.unzip_csv(zipped("eurofxref.csv")))
    assert rates == {
        MONDAY: {"USD": Decimal("1.0926"), "JPY": Decimal("160.92"), "INR": Decimal("90.3905")}
    }


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "empty"),
        ("Day,USD\n2024-03-08,1.1\n", "Date column"),
        ("Date,USD\n2024-03-08,abc\n", "Unexpected rate"),
        ("Date,USD\n2024-03-08,-1\n", "Unexpected rate"),
        ("Date,USD\n8/3/2024,1.1\n", "Unexpected date"),
    ],
)
def test_refuses_a_malformed_file(content: str, message: str) -> None:
    with pytest.raises(ecb.EcbError, match=message):
        ecb.parse_csv(content)


def test_refuses_a_file_that_is_not_a_zip() -> None:
    with pytest.raises(ecb.EcbError, match="not a zip"):
        ecb.unzip_csv(b"<html>maintenance</html>")


def test_downloads_only_over_https() -> None:
    with pytest.raises(ecb.EcbError, match="https"):
        ecb.download("http://www.ecb.europa.eu/stats/eurofxref/eurofxref.zip")


# --- Storing ---


def test_storing_twice_creates_no_duplicates(db: Session) -> None:
    with system_session() as system:
        first = store_ecb(system, history())
        store_ecb(system, history())
        system.commit()
    assert first == 12  # 4 days x (USD, JPY, INR)
    assert db.scalar(select(func.count()).select_from(FxRate)) == 12


def test_a_corrected_ecb_rate_replaces_the_old_one(loaded: Session) -> None:
    with system_session() as system:
        store_ecb(system, {FRIDAY: {"INR": Decimal("90.6000")}})
        system.commit()
    stored = loaded.scalars(
        select(FxRate.rate).where(FxRate.currency == "INR", FxRate.rate_date == FRIDAY)
    ).all()
    assert stored == [Decimal("90.6000000000")]


def test_storing_from_a_date_skips_older_days(db: Session) -> None:
    with system_session() as system:
        store_ecb(system, history(), since=FRIDAY)
        system.commit()
    assert db.scalar(select(func.min(FxRate.rate_date))) == FRIDAY
    assert latest_ecb_date(db) == MONDAY
    assert latest_ecb_date(db, before=MONDAY) == FRIDAY


def test_a_user_session_can_read_rates_but_never_write_them(loaded: Session) -> None:
    user = make_user(loaded)
    with user_session(user.id) as scoped:
        assert aed_value(scoped, "INR", FRIDAY).rate_date == FRIDAY
        with pytest.raises(ProgrammingError, match="row-level security"):
            store_ecb(scoped, {FRIDAY: {"INR": Decimal(1)}})
            scoped.flush()
        scoped.rollback()
        changed = scoped.execute(text("UPDATE fx_rates SET rate = 1")).rowcount  # type: ignore[attr-defined]
        deleted = scoped.execute(text("DELETE FROM fx_rates")).rowcount  # type: ignore[attr-defined]
        scoped.commit()
    assert (changed, deleted) == (0, 0)
    assert loaded.scalar(select(func.count()).select_from(FxRate)) == 12


# --- Derivation maths ---


def test_inr_to_aed_is_derived_from_the_usd_peg(loaded: Session) -> None:
    found = rate(loaded, FRIDAY, "INR", "AED")
    # 1 INR = (USD per EUR x 3.6725) / INR per EUR AED
    assert found.rate == Decimal("0.0443843655944")
    assert found.rate == rounded(USD_PER_EUR * AED_PER_USD / INR_PER_EUR)
    assert (found.rate_date, found.source) == (FRIDAY, "ecb")


def test_aed_to_inr_is_the_inverse(loaded: Session) -> None:
    found = rate(loaded, FRIDAY, "aed", "inr")
    assert (found.from_currency, found.to_currency) == ("AED", "INR")
    assert found.rate == rounded(INR_PER_EUR / (USD_PER_EUR * AED_PER_USD))


def test_cross_rates_go_through_aed(loaded: Session) -> None:
    assert rate(loaded, FRIDAY, "INR", "USD").rate == rounded(USD_PER_EUR / INR_PER_EUR)
    assert rate(loaded, FRIDAY, "EUR", "INR").rate == rounded(INR_PER_EUR)
    assert rate(loaded, FRIDAY, "EUR", "AED").rate == rounded(USD_PER_EUR * AED_PER_USD)


def test_usd_and_aed_are_pegged_whatever_the_date(db: Session) -> None:
    long_ago = dt.date(1990, 1, 1)
    assert rate(db, long_ago, "USD", "AED").rate == Decimal("3.6725")
    assert rate(db, long_ago, "AED", "AED").rate == Decimal(1)
    assert rate(db, long_ago, "USD", "AED").source == "peg"


# --- Weekend and holiday fallback ---


@pytest.mark.parametrize("day", [SATURDAY, SUNDAY])
def test_weekends_use_fridays_rate(loaded: Session, day: dt.date) -> None:
    found = rate(loaded, day, "INR", "AED")
    assert found.rate == rate(loaded, FRIDAY, "INR", "AED").rate
    assert (found.on, found.rate_date) == (day, FRIDAY)


def test_a_gap_of_business_days_uses_the_closest_earlier_day(loaded: Session) -> None:
    # No rates from 27 Feb to 6 Mar in the fixture: 5 Mar falls back to Monday 26 Feb.
    assert rate(loaded, dt.date(2024, 3, 5), "INR", "AED").rate_date == dt.date(2024, 2, 26)


def test_monday_uses_its_own_rate(loaded: Session) -> None:
    assert rate(loaded, MONDAY, "INR", "AED").rate_date == MONDAY


def test_no_rate_before_the_first_one_or_long_after_the_last(loaded: Session) -> None:
    with pytest.raises(NoRate):
        rate(loaded, dt.date(2024, 2, 25), "INR", "AED")
    with pytest.raises(NoRate):
        rate(loaded, MONDAY + dt.timedelta(days=32), "INR", "AED")  # FX_MAX_AGE_DAYS = 31
    with pytest.raises(NoRate):
        rate(loaded, FRIDAY, "PKR", "AED")  # ECB doesn't quote it


def test_a_bad_currency_code_is_refused(loaded: Session) -> None:
    with pytest.raises(ValueError, match="currency"):
        rate(loaded, FRIDAY, "RUPEES", "AED")


# --- Manual rates ---


def manual(currency: str, on: dt.date, aed_per_unit: str) -> None:
    with system_session() as system:
        set_manual(system, currency, on, Decimal(aed_per_unit))
        system.commit()


def test_a_manual_rate_covers_a_currency_ecb_doesnt(loaded: Session) -> None:
    manual("PKR", dt.date(2024, 3, 1), "0.0132")
    found = rate(loaded, SATURDAY, "PKR", "AED")
    assert (found.rate, found.rate_date, found.source) == (
        Decimal("0.0132"),
        dt.date(2024, 3, 1),
        "manual",
    )
    # Through AED to another currency: both sources are named.
    pkr_inr = rate(loaded, FRIDAY, "PKR", "INR")
    assert pkr_inr.rate == rounded(Decimal("0.0132") / (USD_PER_EUR * AED_PER_USD / INR_PER_EUR))
    assert pkr_inr.source == "ecb+manual"


def test_a_manual_rate_overrides_ecb_on_the_same_date(loaded: Session) -> None:
    manual("INR", FRIDAY, "0.0440")
    assert rate(loaded, FRIDAY, "INR", "AED").rate == Decimal("0.0440")
    assert rate(loaded, SATURDAY, "INR", "AED").source == "manual"
    # A newer ECB rate still wins over an older manual one.
    assert rate(loaded, MONDAY, "INR", "AED").source == "ecb"


def test_a_manual_eur_rate_overrides_ecb_on_the_same_date(loaded: Session) -> None:
    manual("EUR", FRIDAY, "4.0000")
    assert rate(loaded, FRIDAY, "EUR", "AED").rate == Decimal("4.0000")
    assert rate(loaded, MONDAY, "EUR", "AED").source == "ecb"


def test_entering_a_manual_rate_again_replaces_it(loaded: Session) -> None:
    manual("PKR", FRIDAY, "0.0132")
    manual("pkr", FRIDAY, "0.0131")
    rows = loaded.scalars(select(FxRate).where(FxRate.source == FxSource.MANUAL.value)).all()
    assert [(r.currency, r.rate) for r in rows] == [("PKR", Decimal("0.0131000000"))]


@pytest.mark.parametrize(
    ("currency", "value", "message"),
    [("AED", "1", "pegged"), ("USD", "3.67", "pegged"), ("PKR", "0", "more than 0")],
)
def test_manual_rates_refuse_pegged_currencies_and_zero(
    db: Session, currency: str, value: str, message: str
) -> None:
    with system_session() as system, pytest.raises(ValueError, match=message):
        set_manual(system, currency, FRIDAY, Decimal(value))
