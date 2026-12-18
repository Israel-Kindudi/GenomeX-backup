# vps/api/workers/celery_app.py
from celery import Celery
from ..config import settings

celery_app = Celery(
    "quant",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer='json',
    accept_content=['json'],
    result_serializer='json',
    timezone='UTC',
    enable_utc=True,
    task_track_started=True,
    task_time_limit=7200,       # 2h hard limit
    task_soft_time_limit=6900,  # 115min soft limit
    worker_prefetch_multiplier=1,
    worker_max_tasks_per_child=20,  # avoid memory leaks
)