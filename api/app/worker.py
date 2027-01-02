"""The Celery app the worker runs (S-5.1, architecture §3).

    celery -A app.worker worker -Q pipeline,llm,maintenance

docker compose runs one worker per queue (`worker`, `worker-llm`, `worker-maintenance`), each with
its own concurrency from `WORKER_<QUEUE>_CONCURRENCY` (S-17.2).

Redis is the broker. Results aren't kept: tasks record their outcome in the database. Queues:
`pipeline` (local document work), `llm` (stages that call a model) and `maintenance` (scheduled
jobs). Celery beat (`celery -A app.worker beat`, its own container) sends the scheduled jobs in
`beat_schedule`: the hourly type watchdog (S-11.4), the daily ECB rate update (S-12.1), the
nightly recurring-purchase detection (S-19.2), the nightly trip grouping (S-22.3), the daily
warranty and return reminders (S-20.3), the hourly Google token check (S-30.3), the Gmail sync
every 5 minutes (S-32.3), the resume of documents paused by the AI budget every 10 minutes
(S-33.2), the hourly check for a due backup (S-33.3, S-36.9) and the requeue of documents stuck in
the pipeline every 15 minutes (REVIEW H2) and the hourly retyping of statement rows a failed AI
call left untyped (S-36.5). Messages are acknowledged after
the task finishes, so a worker that dies mid-task leaves the message to be delivered again; stages
are idempotent.
"""

from celery import Celery
from celery.schedules import crontab
from kombu import Exchange, Queue

from app.config import get_settings

QUEUES = ("pipeline", "llm", "maintenance")


def create_celery() -> Celery:
    broker = get_settings().secret("redis_url").get_secret_value()
    tasks = [
        "app.pipeline.tasks",
        "app.pipeline.stuck",
        "app.registry.testing",
        "app.registry.generator",
        "app.registry.shadow",
        "app.registry.watchdog",
        "app.registry.improve",
        "app.registry.gate",
        "app.fx.tasks",
        "app.categorise.tasks",
        "app.products.tasks",
        "app.statements.tasks",
        "app.assets.tasks",
        "app.trips.tasks",
        "app.google.tasks",
        "app.budget.tasks",
        "app.backup.tasks",
    ]
    app = Celery("invoice360", broker=broker, include=tasks)
    app.conf.update(
        # Each queue its own exchange and routing key, so a message reaches exactly one queue.
        task_queues=[
            Queue(name, Exchange(name, type="direct"), routing_key=name) for name in QUEUES
        ],
        task_default_exchange="pipeline",
        task_default_routing_key="pipeline",
        task_default_queue="pipeline",
        task_ignore_result=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_serializer="json",
        accept_content=["json"],
        broker_connection_retry_on_startup=True,
        enable_utc=True,
        timezone="UTC",
        beat_schedule={
            "type-watchdog": {
                "task": "registry.watchdog",
                "schedule": crontab(minute=7),  # hourly, off the top of the hour
                "options": {"queue": "maintenance"},
            },
            "fx-update": {
                "task": "fx.update",
                # ECB publishes around 16:00 CET on business days; this runs after, Mon to Fri.
                "schedule": crontab(hour=16, minute=30, day_of_week="1-5"),
                "options": {"queue": "maintenance"},
            },
            "detect-recurring": {
                "task": "products.detect_recurring",
                "schedule": crontab(hour=22, minute=15),  # nightly: 02:15 in the UAE
                "options": {"queue": "maintenance"},
            },
            "group-trips": {
                "task": "trips.group",
                "schedule": crontab(hour=22, minute=45),  # nightly: 02:45 in the UAE
                "options": {"queue": "maintenance"},
            },
            "send-reminders": {
                "task": "assets.send_reminders",
                "schedule": crontab(hour=4, minute=0),  # daily: 08:00 in the UAE
                "options": {"queue": "maintenance"},
            },
            "check-google-tokens": {
                "task": "google.check_tokens",
                "schedule": crontab(minute=37),  # hourly, off the top of the hour
                "options": {"queue": "maintenance"},
            },
            "sync-gmail": {
                "task": "google.sync",
                "schedule": crontab(minute="*/5"),
                "options": {"queue": "maintenance"},
            },
            "resume-paused": {
                "task": "budget.resume_paused",
                "schedule": crontab(minute="3-59/10"),  # every 10 minutes, off the sync's
                "options": {"queue": "maintenance"},
            },
            "backup": {
                "task": "backup.scheduled",
                # Hourly check; backs up only when the last backup is BACKUP_INTERVAL_DAYS old.
                "schedule": crontab(minute=52),
                "options": {"queue": "maintenance"},
            },
            "type-untyped-rows": {
                "task": "statements.type_untyped",
                "schedule": crontab(minute=27),  # hourly, off the others
                "options": {"queue": "maintenance"},
            },
            "requeue-stuck-documents": {
                "task": "pipeline.requeue_stuck",
                "schedule": crontab(minute="11-59/15"),  # every 15 minutes, off the others
                "options": {"queue": "maintenance"},
            },
        },
    )
    return app


celery_app = create_celery()
