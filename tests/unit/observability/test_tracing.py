"""One span per stage with the standard attributes; the exporter is switched by settings."""

from pathlib import Path

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import SecretStr

from harness.config import Settings, load_settings
from harness.core import Principal, PrincipalKind, Role
from harness.observability import SpanAttr, Telemetry, Tracer, configure_tracing

REPO_ROOT = Path(__file__).resolve().parents[3]
PRINCIPAL = Principal(
    subject_id="u-1", kind=PrincipalKind.USER, display_name="Asha", roles=frozenset({Role.VIEWER})
)


def test_stage_span_has_standard_attributes(
    telemetry: Telemetry, spans: InMemorySpanExporter
) -> None:
    tracer = Tracer("query", telemetry.provider)
    with tracer.stage(
        "router",
        principal=PRINCIPAL,
        session_id="s-1",
        lane="L1",
        source_id="dw_ch",
        attributes={"t2s.query.ir_hash": "abc"},
    ):
        pass
    (span,) = spans.get_finished_spans()
    assert span.name == "query.router"
    assert dict(span.attributes or {}) == {
        SpanAttr.STAGE: "router",
        SpanAttr.MODULE: "query",
        SpanAttr.PRINCIPAL_ID: "u-1",
        SpanAttr.PRINCIPAL_KIND: "user",
        SpanAttr.SESSION_ID: "s-1",
        SpanAttr.LANE: "L1",
        SpanAttr.SOURCE_ID: "dw_ch",
        "t2s.query.ir_hash": "abc",
    }


def test_unset_optional_attributes_are_omitted(
    telemetry: Telemetry, spans: InMemorySpanExporter
) -> None:
    with Tracer("knowledge", telemetry.provider).stage("introspect"):
        pass
    (span,) = spans.get_finished_spans()
    assert set(span.attributes or {}) == {SpanAttr.STAGE, SpanAttr.MODULE}


def test_extra_attributes_must_be_namespaced(telemetry: Telemetry) -> None:
    with (
        pytest.raises(ValueError, match="namespaced"),
        Tracer("q", telemetry.provider).stage("x", attributes={"rows": 3}),
    ):
        pass


def test_nested_stages_form_a_trace(telemetry: Telemetry, spans: InMemorySpanExporter) -> None:
    tracer = Tracer("query", telemetry.provider)
    with tracer.stage("ask"), tracer.stage("compile"):
        pass
    child, parent = spans.get_finished_spans()
    assert child.parent is not None
    assert child.parent.span_id == parent.context.span_id
    assert child.context.trace_id == parent.context.trace_id


def test_errors_are_recorded_and_propagate(
    telemetry: Telemetry, spans: InMemorySpanExporter
) -> None:
    with (
        pytest.raises(RuntimeError, match="boom"),
        Tracer("query", telemetry.provider).stage("execute"),
    ):
        raise RuntimeError("boom")
    (span,) = spans.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR
    assert [e.name for e in span.events] == ["exception"]


async def test_traced_decorator(telemetry: Telemetry, spans: InMemorySpanExporter) -> None:
    tracer = Tracer("insights", telemetry.provider)

    @tracer.traced()
    async def detect_anomalies(n: int) -> int:
        return n * 2

    assert await detect_anomalies(21) == 42
    (span,) = spans.get_finished_spans()
    assert span.name == "insights.detect_anomalies"


def test_traced_rejects_sync_functions(telemetry: Telemetry) -> None:
    def sync() -> None: ...

    with pytest.raises(TypeError, match="async"):
        Tracer("x", telemetry.provider).traced()(sync)  # type: ignore[arg-type]


def test_resource_names_service_and_environment(
    telemetry: Telemetry, spans: InMemorySpanExporter
) -> None:
    with Tracer("app", telemetry.provider).stage("boot"):
        pass
    (span,) = spans.get_finished_spans()
    assert span.resource.attributes["service.name"] == "t2s-harness-test"
    assert span.resource.attributes["deployment.environment"] == "dev"


# ------------------------------------------------------------------ exporter and sampling


def test_exporter_is_off_in_tests(settings: Settings) -> None:
    assert settings.observability.otel_exporter_otlp_endpoint is None
    telemetry = configure_tracing(settings.observability, settings.app)
    assert telemetry.exporter_enabled is False
    telemetry.shutdown()


def test_exporter_is_on_when_an_endpoint_is_set(settings: Settings) -> None:
    observability = settings.observability.model_copy(
        update={
            "otel_exporter_otlp_endpoint": "http://collector.invalid:4318/v1/traces",
            "otel_exporter_otlp_headers": SecretStr("authorization=Bearer x, x-team = t2s"),
        }
    )
    telemetry = configure_tracing(observability, settings.app)
    assert telemetry.exporter_enabled is True
    telemetry.shutdown()  # no spans were made, so nothing is sent


def test_malformed_exporter_headers_fail(settings: Settings) -> None:
    observability = settings.observability.model_copy(
        update={
            "otel_exporter_otlp_endpoint": "http://collector.invalid:4318/v1/traces",
            "otel_exporter_otlp_headers": SecretStr("no-equals-sign"),
        }
    )
    with pytest.raises(ValueError, match="key=value"):
        configure_tracing(observability, settings.app)


def test_sample_rate_zero_records_nothing(spans: InMemorySpanExporter) -> None:
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    settings = load_settings(REPO_ROOT / ".env.test", environ={"TRACE_SAMPLE_RATE": "0"})
    telemetry = configure_tracing(
        settings.observability, settings.app, extra_processors=[SimpleSpanProcessor(spans)]
    )
    tracer = Tracer("query", telemetry.provider)
    with tracer.stage("ask") as root, tracer.stage("compile") as child:
        assert not root.is_recording()
        assert not child.is_recording()  # children follow the parent's decision
    assert spans.get_finished_spans() == ()
    telemetry.shutdown()
