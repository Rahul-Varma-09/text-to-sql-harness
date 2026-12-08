"""T1: the Qdrant entry point builds its client from settings, timeout included."""

from pathlib import Path

from adapter_vector_qdrant import qdrant_vectors
from harness.config import load_settings

REPO_ROOT = Path(__file__).resolve().parents[4]


def test_client_waits_as_long_as_settings_allow() -> None:
    settings = load_settings(
        REPO_ROOT / ".env.test",
        environ={"VECTOR_URL": "http://127.0.0.1:1", "VECTOR_TIMEOUT_S": "42"},
    )
    store = qdrant_vectors(settings)
    client = store._client
    assert getattr(client._client, "_timeout") == 42  # noqa: B009 (private, untyped)
