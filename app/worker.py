"""Celery entry point for workers and Beat (settings from ENV_FILE, default .env):

celery -A app.worker worker --queues ingest,t2s-default
celery -A app.worker beat
"""

from app.jobs import build_worker
from harness.config import load_settings
from harness.observability import install_log_masking

install_log_masking()  # no personal data in any log line (P10.6, S2)
celery = build_worker(load_settings())
