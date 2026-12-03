"""Celery entry point for workers and Beat (settings from ENV_FILE, default .env):

celery -A app.worker worker --queues ingest,t2s-default
celery -A app.worker beat
"""

from app.jobs import build_worker
from harness.config import load_settings

celery = build_worker(load_settings())
