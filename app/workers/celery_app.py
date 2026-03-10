from celery import Celery

from app.config import settings

celery_app = Celery(
    "rxassistant",
    broker=settings.celery_broker,
    backend=settings.celery_backend,
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    beat_schedule={
        "sync-all-users": {
            "task": "app.workers.tasks.sync_all_users",
            "schedule": settings.SYNC_INTERVAL_MINUTES * 60,
        },
    },
)
