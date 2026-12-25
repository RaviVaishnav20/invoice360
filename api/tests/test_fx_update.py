"""Daily ECB update, history backfill and the `python -m app.fx` command (S-12.1).

The ECB download is replaced by a fake that serves the fixtures and records which file was asked
for; no test calls the network.
"""

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.fx import __main__ as cli
from app.fx import ecb, tasks
from app.fx.rates import latest_ecb_date, store_ecb
from app.models import FxRate
from app.registry.admin import system_session
from app.worker import celery_app

FIXTURES = Path(__file__).parent / "fixtures" / "fx"
MONDAY = dt.date(2024, 3, 11)


class FakeEcb:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def __call__(self, url: str) -> ecb.EcbRates:
        settings = get_settings()
        self.asked.append(url)
        if url == str(settings.fx_ecb_daily_url):
            name = "eurofxref.csv"
        elif url == str(settings.fx_ecb_history_url):
            name = "eurofxref-hist.csv"
        else:  # pragma: no cover - a test mistake
            raise AssertionError(url)
        return ecb.parse_csv((FIXTURES / name).read_text())


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeEcb:
    fake = FakeEcb()
    monkeypatch.setattr(ecb, "fetch", fake)
    return fake


def stored_dates(db: Session) -> list[dt.date]:
    return list(db.scalars(select(FxRate.rate_date).distinct().order_by(FxRate.rate_date)))


def test_first_run_loads_the_history_from_fx_history_from(db: Session, fake: FakeEcb) -> None:
    result = tasks.update()
    settings = get_settings()
    assert fake.asked == [str(settings.fx_ecb_daily_url), str(settings.fx_ecb_history_url)]
    assert result.latest == MONDAY
    assert result.caught_up_from == settings.fx_history_from == dt.date(2015, 1, 1)
    assert stored_dates(db) == [
        dt.date(2024, 2, 26),
        dt.date(2024, 3, 7),
        dt.date(2024, 3, 8),
        MONDAY,
    ]


def test_a_normal_day_loads_only_the_daily_file(
    db: Session, fake: FakeEcb, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "fx_history_from", dt.date(2024, 3, 8))
    with system_session() as system:  # Friday is already stored: Monday follows a weekend
        store_ecb(system, {dt.date(2024, 3, 8): {"USD": Decimal("1.0942")}})
        system.commit()
    result = tasks.update()
    assert fake.asked == [str(get_settings().fx_ecb_daily_url)]
    assert result.caught_up_from is None
    assert latest_ecb_date(db) == MONDAY


def test_a_gap_catches_up_from_the_last_stored_day(
    db: Session, fake: FakeEcb, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "fx_history_from", dt.date(2024, 2, 26))
    with system_session() as system:
        store_ecb(system, {dt.date(2024, 2, 26): {"USD": Decimal("1.0852")}})
        system.commit()
    result = tasks.update()
    assert result.caught_up_from == dt.date(2024, 2, 26)
    assert dt.date(2024, 3, 7) in stored_dates(db)


def test_an_install_with_only_recent_rates_loads_the_older_history(
    db: Session, fake: FakeEcb, monkeypatch: pytest.MonkeyPatch
) -> None:
    # S-34.3: an install that kept only the last month had no rate for older invoices.
    monkeypatch.setattr(get_settings(), "fx_history_from", dt.date(2024, 2, 21))
    with system_session() as system:
        store_ecb(system, {dt.date(2024, 3, 8): {"USD": Decimal("1.0942")}})
        system.commit()
    assert tasks.update().caught_up_from == dt.date(2024, 2, 21)
    assert dt.date(2024, 2, 26) in stored_dates(db)

    fake.asked.clear()  # the history now starts at FX_HISTORY_FROM: not loaded again
    assert tasks.update().caught_up_from is None
    assert fake.asked == [str(get_settings().fx_ecb_daily_url)]


def test_a_history_date_before_the_ecb_file_starts_counts_from_its_first_day(
    db: Session, fake: FakeEcb, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "fx_history_from", dt.date(1990, 1, 1))
    assert tasks.update().caught_up_from == tasks.ECB_FIRST_DAY


def test_running_the_update_twice_adds_nothing(db: Session, fake: FakeEcb) -> None:
    tasks.update()
    count = db.scalar(select(func.count()).select_from(FxRate))
    tasks.update()
    assert db.scalar(select(func.count()).select_from(FxRate)) == count


def test_backfill_loads_the_history_from_a_date(db: Session, fake: FakeEcb) -> None:
    assert tasks.backfill(dt.date(2024, 3, 1)) == 9  # 3 days x 3 currencies
    assert stored_dates(db) == [dt.date(2024, 3, 7), dt.date(2024, 3, 8), MONDAY]


def test_the_update_runs_daily_on_the_maintenance_queue() -> None:
    assert tasks.TASK_NAME in celery_app.tasks
    entry = celery_app.conf.beat_schedule["fx-update"]
    assert entry["task"] == tasks.TASK_NAME
    assert entry["options"] == {"queue": "maintenance"}


def test_the_update_task_retries_network_errors() -> None:
    task = celery_app.tasks[tasks.TASK_NAME]
    assert OSError in task.autoretry_for  # type: ignore[attr-defined]


def test_cli_backfill_then_rate(
    db: Session, fake: FakeEcb, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["backfill", "--from", "2024-01-01"]) == 0
    assert cli.main(["rate", "2024-03-09", "INR", "AED"]) == 0
    out = capsys.readouterr().out
    assert "Stored 12 ECB rates from 2024-01-01." in out
    assert "1 INR = 0.0443843655944 AED on 2024-03-09 (rate of 2024-03-08, ecb)" in out


def test_cli_reports_a_missing_rate(db: Session, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["rate", "2024-03-09", "INR", "AED"]) == 1
    assert "No INR rate" in capsys.readouterr().err
