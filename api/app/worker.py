"""The Celery app the worker runs (S-5.1, architecture §3).

    celery -A app.worker worker -Q pipeline,llm,maintenance

Redis is the broker. Results aren't kept: tasks record their outcome in the database. Queues:
`pipeline` (local document work), `llm` (stages that call a model) and `maintenance` (scheduled
jobs, later). Messages are acknowledged after the task finishes, so a worker that dies mid-task
leaves the message to be delivered again; stages are idempotent.
"""

from celery import Celery
from kombu import Exchange, Queue

from app.config import get_settings

QUEUES = ("pipeline", "llm", "maintenance")


def create_celery() -> Celery:
    broker = get_settings().redis_url.get_secret_value()
    tasks = [
        "app.pipeline.tasks",
        "app.registry.testing",
        "app.registry.generator",
        "app.registry.shadow",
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
    )
    return app


celery_app = create_celery()
