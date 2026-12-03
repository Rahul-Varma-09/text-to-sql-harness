"""Tracing: provider setup from settings, and the per-stage span wrapper every module uses.

``configure_tracing`` builds the TracerProvider: resource from settings, ratio sampling that
respects the parent's decision, and an OTLP/HTTP exporter only when an endpoint is set.
``Tracer(module).stage(name, ...)`` opens one span per stage with the standard attributes.
"""

import functools
import inspect
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import cast

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace import Span
from opentelemetry.util.types import AttributeValue

from harness.config import AppSettings, ObservabilitySettings
from harness.core import Principal
from harness.observability.attributes import SpanAttr


@dataclass(frozen=True)
class Telemetry:
    provider: TracerProvider
    exporter_enabled: bool
    """True only when OTEL_EXPORTER_OTLP_ENDPOINT is set."""

    def shutdown(self) -> None:
        """Flush and stop; call once at process exit."""
        self.provider.shutdown()


def _parse_headers(raw: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for part in raw.split(","):
        if not part.strip():
            continue
        key, sep, value = part.partition("=")
        if not sep or not key.strip():
            raise ValueError("OTEL_EXPORTER_OTLP_HEADERS must be key=value pairs")
        headers[key.strip()] = value.strip()
    return headers


def configure_tracing(
    observability: ObservabilitySettings,
    app: AppSettings,
    *,
    extra_processors: Sequence[SpanProcessor] = (),
    set_global: bool = False,
) -> Telemetry:
    """Build the provider. The composition root passes ``set_global=True`` once at startup so
    library instrumentation (FastAPI, Celery) joins the same traces; tests leave it off."""
    resource = Resource.create(
        {"service.name": observability.otel_service_name, "deployment.environment": app.env}
    )
    sampler = ParentBased(TraceIdRatioBased(observability.trace_sample_rate))
    provider = TracerProvider(resource=resource, sampler=sampler)
    endpoint = observability.otel_exporter_otlp_endpoint
    if endpoint:
        raw = observability.otel_exporter_otlp_headers
        exporter = OTLPSpanExporter(
            endpoint=endpoint,
            headers=_parse_headers(raw.get_secret_value()) if raw else None,
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))
    for processor in extra_processors:
        provider.add_span_processor(processor)
    if set_global:
        trace.set_tracer_provider(provider)
    return Telemetry(provider=provider, exporter_enabled=bool(endpoint))


class Tracer:
    """Per-module span factory. Span names are ``<module>.<stage>``."""

    def __init__(self, module: str, provider: trace.TracerProvider | None = None) -> None:
        self.module = module
        self._tracer = (provider or trace.get_tracer_provider()).get_tracer(f"t2s.{module}")

    @contextmanager
    def stage(
        self,
        name: str,
        *,
        principal: Principal | None = None,
        session_id: str | None = None,
        task_id: str | None = None,
        lane: str | None = None,
        source_id: str | None = None,
        attributes: Mapping[str, AttributeValue] | None = None,
    ) -> Iterator[Span]:
        """One span for one stage. Exceptions are recorded, mark the span as an error and
        propagate. Extra attribute keys must be namespaced (contain a dot)."""
        values: dict[str, AttributeValue] = {SpanAttr.STAGE: name, SpanAttr.MODULE: self.module}
        if principal is not None:
            values[SpanAttr.PRINCIPAL_ID] = principal.subject_id
            values[SpanAttr.PRINCIPAL_KIND] = principal.kind.value
        optional = {
            SpanAttr.SESSION_ID: session_id,
            SpanAttr.TASK_ID: task_id,
            SpanAttr.LANE: lane,
            SpanAttr.SOURCE_ID: source_id,
        }
        values.update({k: v for k, v in optional.items() if v is not None})
        for key, value in (attributes or {}).items():
            if "." not in key:
                raise ValueError(f"span attribute {key!r} must be namespaced, e.g. t2s.{key}")
            values[key] = value
        with self._tracer.start_as_current_span(f"{self.module}.{name}", attributes=values) as span:
            yield span

    def traced[**P, R](
        self, name: str | None = None
    ) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
        """Decorator form of ``stage`` for async functions; the stage defaults to the
        function name."""

        def decorate(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
            if not inspect.iscoroutinefunction(func):
                raise TypeError("traced() decorates async functions; use stage() for sync code")
            stage_name = name or func.__name__

            @functools.wraps(func)
            async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
                with self.stage(stage_name):
                    return await func(*args, **kwargs)

            return cast(Callable[P, Awaitable[R]], wrapper)

        return decorate
