"""Daily ECB rate update and the history backfill (S-12.1, architecture §6.2).

- `update_rates` (Celery task `fx.update`, `maintenance` queue) runs each day after the ECB
  publishes (`app.worker` beat_schedule). It loads the latest day's file. If the newest rates stored
  before that day are more than `CATCH_UP_AFTER_DAYS` older (the worker was down), it also loads the
  history file from that date, so no business day is missed. On a fresh install, or when the stored
  rates start more than `CATCH_UP_AFTER_DAYS` after `FX_HISTORY_FROM` (an install that kept only
  the last month, S-34.3), it loads the history from `FX_HISTORY_FROM`, so invoices older than the
  install get an AED amount too. Network errors are retried with backoff.
- `backfill(since)` loads the history file from `since` (`make fx-backfill FROM=2015-01-01`).

Both are safe to repeat: rates are upserted on (currency, date, source). After loading, both
reconvert to AED what had no rate before (`app.fx.convert.recompute_all`); an admin's manual rate
does the same through `recompute_amounts` (Celery task `fx.recompute`).
"""

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.config import get_settings
from app.fx import ecb
from app.fx.convert import recompute_all
from app.fx.ecb import EcbRates
from app.fx.rates import latest_ecb_date, oldest_ecb_date, store_ecb
from app.registry.admin import system_session
from app.worker import celery_app

log = logging.getLogger(__name__)

QUEUE = "maintenance"
TASK_NAME = "fx.update"  # scheduled in `app.worker` (beat_schedule)
RECOMPUTE_TASK_NAME = "fx.recompute"
# Longest normal gap between two ECB days (e.g. Thursday to Tuesday over Easter is 5).
CATCH_UP_AFTER_DAYS = 5
# The first day of the ECB history file: an earlier FX_HISTORY_FROM means this day, so the history
# is not loaded again every day for days that can't exist.
ECB_FIRST_DAY = dt.date(1999, 1, 4)

FetchFn = Callable[[str], EcbRates]  # url -> rates; tests pass a fake


@dataclass(frozen=True)
class UpdateResult:
    latest: dt.date | None  # the newest ECB date in the daily file
    stored: int  # rates written (new or refreshed)
    caught_up_from: dt.date | None  # set when the history file was loaded too


def update(fetch: FetchFn | None = None) -> UpdateResult:
    """Load the latest ECB day, catching up from the history file after a gap."""
    settings = get_settings()
    get = fetch or ecb.fetch
    daily = get(str(settings.fx_ecb_daily_url))
    if not daily:
        return UpdateResult(latest=None, stored=0, caught_up_from=None)
    newest = max(daily)
    with system_session() as db:
        since = _catch_up_from(db, newest, settings.fx_history_from)
        stored = 0
        if since is not None:
            history = get(str(settings.fx_ecb_history_url))
            stored += store_ecb(db, {d: v for d, v in history.items() if d < newest}, since=since)
        stored += store_ecb(db, daily)
        db.commit()
    log.info("fx: ECB rates for %s stored (%d rates)", newest, stored)
    recompute_all()
    return UpdateResult(latest=newest, stored=stored, caught_up_from=since)


def _catch_up_from(db: Session, newest: dt.date, history_from: dt.date) -> dt.date | None:
    """The date to load the history file from before storing `newest`, or None when the stored
    rates already cover every business day from `history_from`."""
    history_from = max(history_from, ECB_FIRST_DAY)
    oldest = oldest_ecb_date(db)
    if oldest is None or (oldest - history_from).days > CATCH_UP_AFTER_DAYS:
        return history_from
    previous = latest_ecb_date(db, before=newest)
    if previous is None or (newest - previous).days > CATCH_UP_AFTER_DAYS:
        return previous or history_from
    return None


def backfill(since: dt.date, fetch: FetchFn | None = None) -> int:
    """Load the ECB history file from `since`. Returns how many rates were written."""
    get = fetch or ecb.fetch
    history = get(str(get_settings().fx_ecb_history_url))
    with system_session() as db:
        stored = store_ecb(db, history, since=since)
        db.commit()
    log.info("fx: ECB history from %s stored (%d rates)", since, stored)
    recompute_all()
    return stored


@celery_app.task(
    name=TASK_NAME,
    autoretry_for=(OSError,),
    retry_backoff=60,
    retry_backoff_max=3600,
    max_retries=5,
)
def update_rates() -> None:
    update()


@celery_app.task(name=RECOMPUTE_TASK_NAME)
def recompute_amounts() -> None:
    """Reconvert to AED after an admin changed a manual rate."""
    recompute_all()


def queue_recompute() -> None:
    """Queue `recompute_amounts`. Never fails the caller: the rate is already saved, and the next
    rate load or `make recompute-fx` reconverts too."""
    try:
        recompute_amounts.apply_async(queue=QUEUE)
    except Exception as exc:  # noqa: BLE001 - the rate is already saved
        log.error("fx: could not queue the recompute (%s)", type(exc).__name__)
