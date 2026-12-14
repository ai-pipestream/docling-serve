"""service.instance.id for the RQ worker meter provider.

opentelemetry-sdk >= 1.46 puts a random service.instance.id into every
Resource.create() result, which hid the worker-name fallback.
"""

from __future__ import annotations

import pytest
from opentelemetry.sdk.resources import SERVICE_INSTANCE_ID

from docling_serve.rq_instrumentation import setup_rq_worker_metrics


def _instance_id(monkeypatch, resource_attributes: str | None) -> str:
    for key in ("OTEL_RESOURCE_ATTRIBUTES", "OTEL_SERVICE_NAME"):
        monkeypatch.delenv(key, raising=False)
    if resource_attributes is not None:
        monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", resource_attributes)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setenv("OTEL_METRIC_EXPORT_INTERVAL", "3600000")
    provider = setup_rq_worker_metrics(
        service_name="queue-test-worker",
        service_instance_id="worker-abc",
        enable_metrics=True,
        enable_otlp_metrics=True,
    )
    assert provider is not None
    try:
        return provider._sdk_config.resource.attributes[SERVICE_INSTANCE_ID]
    finally:
        provider.shutdown(timeout_millis=200)


def test_worker_name_is_the_default_instance_id(monkeypatch):
    assert _instance_id(monkeypatch, None) == "worker-abc"


@pytest.mark.parametrize(
    "attrs",
    [
        "service.instance.id=configured-worker",
        "a=b,service.instance.id=configured-worker",
    ],
)
def test_configured_instance_id_wins(monkeypatch, attrs):
    assert _instance_id(monkeypatch, attrs) == "configured-worker"
