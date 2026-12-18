"""Hourly watchdog: automatic rollback of a bad type version (S-11.4, architecture §5.4 step 6).

Celery beat runs `run_watchdog` every hour on the `maintenance` queue. For each **active version
that the background test switched on** (`activation = auto`, S-11.3), it asks the database for
three counts (`type_version_health`, a SECURITY DEFINER function, because the watchdog runs as the
system and row-level security hides every user's invoices): how many invoices were read with it,
and how many of the latest `TYPE_WATCHDOG_WINDOW` (20) need review or failed a validator. With at
least `TYPE_WATCHDOG_MIN_DOCS` (10) invoices and more than `TYPE_WATCHDOG_MAX_BAD_PCT` (20 %) bad,
the version is rolled back (`app.registry.admin.rollback`): to the newest earlier version never
rolled back, or to the generic extractor when there is none.

Versions the admin activated, seeded ones and ones reached by a rollback are left alone: someone
chose those on purpose, and the watchdog guards only what was switched on without a person.

- **Recorded:** the version gets `rolled_back_at` and `rollback_reason` (`{"by": "watchdog", "bad",
  "window"}`), and a system audit entry (`type.auto_rollback`, no actor) is written in the same
  transaction. Then every admin is notified, best effort.
- **Safe to repeat:** the type's row is locked and the version re-checked (still active, still
  `auto`) before the rollback, so two runs, or a run racing the admin's own rollback, roll back
  once. A rolled-back version is never switched on again automatically.
- **Counts only:** no document id, user, field or value leaves the function or reaches the log.
- **Documents already read** with the bad version are not read again (backlog).
"""

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.audit import record
from app.config import get_settings
from app.models import Activation, AuditAction, InvoiceType, InvoiceTypeVersion
from app.notifications.service import notify_admins
from app.registry.admin import RegistryError, get_type, rollback, system_session
from app.registry.proposals import type_label
from app.registry.shadow import type_link
from app.worker import celery_app

log = logging.getLogger(__name__)

QUEUE = "maintenance"
TASK_NAME = "registry.watchdog"  # scheduled in `app.worker` (beat_schedule)


@dataclass(frozen=True)
class Health:
    """A version's recent results: invoices read with it, how many of the latest were looked at,
    and how many of those need review or failed a validator."""

    total: int
    recent: int
    bad: int


@dataclass(frozen=True)
class RolledBack:
    key: str
    name: str
    from_version: int
    to_version: int | None  # None: the type's documents use the generic extractor
    health: Health


def health(db: Session, version_id: uuid.UUID, window: int) -> Health:
    row = db.execute(
        text("SELECT total, recent, bad FROM type_version_health(:version, :window)"),
        {"version": version_id, "window": window},
    ).one()
    return Health(total=int(row.total), recent=int(row.recent), bad=int(row.bad))


def is_unhealthy(h: Health) -> bool:
    """At least MIN_DOCS invoices, and more than MAX_BAD_PCT % of the latest WINDOW bad."""
    settings = get_settings()
    return (
        h.total >= settings.type_watchdog_min_docs
        and h.recent > 0
        and h.bad * 100 > settings.type_watchdog_max_bad_pct * h.recent
    )


def watched_versions() -> list[tuple[str, uuid.UUID]]:
    """(type key, version id) of every active version the background test switched on."""
    with system_session() as db:
        rows = db.execute(
            select(InvoiceType.key, InvoiceTypeVersion.id)
            .join(InvoiceTypeVersion, InvoiceTypeVersion.type_id == InvoiceType.id)
            .where(
                InvoiceTypeVersion.is_active,
                InvoiceTypeVersion.activation == Activation.AUTO.value,
            )
            .order_by(InvoiceType.key)
        ).all()
    return [(key, version_id) for key, version_id in rows]


def check_version(key: str, version_id: uuid.UUID) -> RolledBack | None:
    """Roll the version back if it is still the type's automatic, active version and unhealthy.
    The rollback and its audit entry are committed together; the admins are notified after."""
    window = get_settings().type_watchdog_window
    with system_session() as db:
        try:
            type_ = get_type(db, key, lock=True)
        except RegistryError:
            return None
        version = db.get(InvoiceTypeVersion, version_id)
        if (
            version is None
            or version.type_id != type_.id
            or not version.is_active
            or version.activation != Activation.AUTO.value
        ):
            return None
        h = health(db, version_id, window)
        if not is_unhealthy(h):
            return None
        try:
            switch = rollback(db, key, {"by": "watchdog", "bad": h.bad, "window": h.recent})
        except RegistryError as exc:  # a generic type with nothing earlier keeps its version
            log.warning("watchdog: %s v%d can't be rolled back (%s)", key, version.version, exc)
            return None
        record(
            db,
            None,
            AuditAction.TYPE_AUTO_ROLLBACK,
            details={
                "key": key,
                "from_version": switch.previous,
                "to_version": switch.current,
                "bad": h.bad,
                "window": h.recent,
            },
        )
        result = RolledBack(
            key=key,
            name=type_label(type_.display_name, type_.country),
            from_version=version.version,
            to_version=switch.current,
            health=h,
        )
        db.commit()
    log.info(
        "watchdog: rolled back %s v%d to %s (%d of %d bad)",
        key,
        result.from_version,
        f"v{result.to_version}" if result.to_version is not None else "generic",
        h.bad,
        h.recent,
    )
    _notify(result)
    return result


def _notify(r: RolledBack) -> None:
    to = f"v{r.to_version}" if r.to_version is not None else "the generic extractor"
    try:
        notify_admins(
            f"Invoice type rolled back: {r.name} (v{r.from_version})"[:200],
            body=(
                f"{r.health.bad} of its last {r.health.recent} documents needed review or failed "
                f"a check. New documents now use {to}."
            ),
            link=type_link(r.key),
            type="warning",
        )
    except Exception as exc:  # noqa: BLE001 - the rollback is saved; the notice is best effort
        log.error("watchdog: could not notify admins about %s (%s)", r.key, type(exc).__name__)


def check_all() -> list[RolledBack]:
    """One watchdog pass over every watched version. A version that errors is skipped (logged by
    class name), so one bad row never stops the others."""
    rolled: list[RolledBack] = []
    for key, version_id in watched_versions():
        try:
            if (result := check_version(key, version_id)) is not None:
                rolled.append(result)
        except Exception as exc:  # noqa: BLE001 - next hour tries again
            log.error("watchdog: could not check %s (%s)", key, type(exc).__name__)
    return rolled


@celery_app.task(name=TASK_NAME)
def run_watchdog() -> int:
    """The hourly task. Returns how many versions were rolled back."""
    return len(check_all())
