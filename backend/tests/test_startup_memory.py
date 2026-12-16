"""
Tests for lazy startup initialization, embedding provider thread safety,
and low-memory startup behavior.
"""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.core.config import settings
from app.services.embeddings import embedding_service
from app.services.embeddings.local_provider import LocalSentenceTransformersProvider

BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_app_main_startup_avoids_heavy_imports():
    """Importing app.main must not eagerly load ML or browser automation runtimes."""
    probe = (
        "import json, sys; "
        "import app.main; "
        "heavy = [m for m in ('sentence_transformers', 'torch', 'transformers', 'playwright') "
        "if m in sys.modules]; "
        "print(json.dumps(heavy))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(BACKEND_DIR),
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == "[]"


def test_local_provider_instantiation_does_not_load_model():
    """Creating LocalSentenceTransformersProvider keeps _model unloaded until inference."""
    original_model = LocalSentenceTransformersProvider._model
    LocalSentenceTransformersProvider.reset_model()
    try:
        provider = LocalSentenceTransformersProvider()
        assert LocalSentenceTransformersProvider._model is None
        # Empty/whitespace text also returns zero vector without loading ML model
        vec = provider.embed_text("   ")
        assert len(vec) == provider.dimension
        assert LocalSentenceTransformersProvider._model is None
    finally:
        LocalSentenceTransformersProvider.set_model(original_model)


def test_get_embedding_provider_is_thread_safe():
    """Concurrent calls to get_embedding_provider return the exact same singleton."""
    original_provider = embedding_service._provider_instance
    embedding_service.set_embedding_provider(None)
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            instances = list(
                pool.map(lambda _: embedding_service.get_embedding_provider(), range(12))
            )

        first = instances[0]
        assert isinstance(first, LocalSentenceTransformersProvider)
        assert all(inst is first for inst in instances)
    finally:
        embedding_service.set_embedding_provider(original_provider)


def test_local_provider_get_model_concurrency_guard():
    """Concurrent _get_model calls with an injected model safely share the cached singleton."""
    original_model = LocalSentenceTransformersProvider._model
    fake_model = MagicMock()
    LocalSentenceTransformersProvider.set_model(fake_model)
    try:
        provider = LocalSentenceTransformersProvider()
        with ThreadPoolExecutor(max_workers=6) as pool:
            models = list(pool.map(lambda _: provider._get_model(), range(12)))
        assert all(m is fake_model for m in models)
    finally:
        LocalSentenceTransformersProvider.set_model(original_model)


def test_scheduler_not_started_when_disabled(monkeypatch):
    """When SCHEDULER_ENABLED=false, lifespan must not start the connector scheduler."""
    import app.main as main_mod
    import app.services.connectors.scheduler as sched_mod

    called = False

    def _fail_if_called():
        nonlocal called
        called = True
        raise AssertionError("get_connector_scheduler should not be called when disabled")

    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(sched_mod, "get_connector_scheduler", _fail_if_called)

    with TestClient(main_mod.app) as test_client:
        resp = test_client.get("/health")
        assert resp.status_code == 200

    assert called is False
