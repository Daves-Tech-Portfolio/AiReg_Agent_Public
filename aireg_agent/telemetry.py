"""Private operational spans with WrangleAI registration and fixed metadata."""

from contextlib import contextmanager
from contextvars import ContextVar
import logging
import re
from threading import Lock
from urllib.parse import unquote

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult
from opentelemetry.trace import Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_logger = logging.getLogger(__name__)
_provider = None
_lock = Lock()
_trace_context = TraceContextTextMapPropagator()
_session_id = ContextVar("aireg_session_id", default=None)
REGISTRATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}")
APPROVED_ENDPOINTS = {
    "https://staging-otel.wrangleai.com/v1/traces",
    "https://otel.wrangleai.com/v1/traces",
}
ALLOWED = frozenset({
    "agent.run_id", "agent.graph_version", "agent.policy_version", "agent.outcome",
    "agent.remaining_calls", "agent.evidence_count", "agent.stop_reason",
    "gen_ai.request.model", "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens",
    "agent.model_cost_usd", "index.request_id", "index.version", "index.generation",
    "index.retrieval_mode", "index.retrieval_fallback",
    "session.id", "gen_ai.operation.name", "gen_ai.tool.name",
})


class WrangleSpanExporter(OTLPSpanExporter):
    def export(self, spans):
        try:
            result = super().export(spans)
        except Exception:
            result = SpanExportResult.FAILURE
        outcome = "accepted" if result is SpanExportResult.SUCCESS else "export_failed"
        _logger.warning("WrangleAI span export outcome=%s count=%d", outcome, len(spans))
        return result


def configured_pairs(value, allowlist):
    result = {}
    for item in value.split(","):
        key, sep, field = item.partition("=")
        key = key.strip()
        if sep and key in allowlist:
            result[key] = unquote(field.strip())
    return result


def configure(env):
    global _provider
    endpoint = env.get("AIREG_AGENT_OTEL_ENDPOINT") or env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    if not endpoint and (base := env.get("OTEL_EXPORTER_OTLP_ENDPOINT")):
        endpoint = base.rstrip("/")
        if not endpoint.endswith("/v1/traces"):
            endpoint += "/v1/traces"
    raw_headers = env.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS") or env.get("OTEL_EXPORTER_OTLP_HEADERS", "")
    standard_headers = configured_pairs(raw_headers, {"x-wrangle-ingest-token"})
    token = env.get("AIREG_AGENT_OTEL_INGEST_TOKEN") or standard_headers.get("x-wrangle-ingest-token")
    if not endpoint or not token:
        return False
    if endpoint not in APPROVED_ENDPOINTS:
        raise ValueError("Agent telemetry endpoint is outside the WrangleAI allowlist")
    protocol = env.get("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL") or env.get("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
    if protocol != "http/protobuf" or not re.fullmatch(r"[!-~]{1,2048}", token):
        raise ValueError("Agent telemetry transport is malformed")
    attributes = configured_pairs(env.get("OTEL_RESOURCE_ATTRIBUTES", ""), {"service.name", "gen_ai.agent.id"})
    service = env.get("OTEL_SERVICE_NAME") or attributes.get("service.name")
    agent_id = attributes.get("gen_ai.agent.id") or env.get("AIREG_AGENT_ID")
    if not service or not agent_id or not all(REGISTRATION_ID.fullmatch(value) for value in (service, agent_id)):
        raise ValueError("Agent telemetry requires the registered service name and agent ID")
    with _lock:
        if _provider is None:
            # Construct an explicit resource instead of collecting other environment attributes.
            resource = Resource({"service.name": service, "gen_ai.agent.id": agent_id})
            provider = TracerProvider(resource=resource)
            # The stock exporter logs rejection response bodies, which may be sensitive.
            logging.getLogger(OTLPSpanExporter.__module__).addFilter(lambda record: False)
            provider.add_span_processor(BatchSpanProcessor(WrangleSpanExporter(
                endpoint=endpoint, headers={"x-wrangle-ingest-token": token}, timeout=2,
            )))
            _provider = provider
    return True


def safe_attributes(attributes):
    return {key: value for key, value in attributes.items()
            if key in ALLOWED and type(value) in (str, int, float, bool)
            and (not isinstance(value, str) or len(value) <= 160)}


def current_session_id():
    return _session_id.get()


@contextmanager
def operation(name, run_id=None, attributes=None):
    tracer = (_provider or trace.get_tracer_provider()).get_tracer("aireg-agent")
    values = dict(attributes or {})
    session = run_id or current_session_id()
    if session:
        values["session.id"] = session
        values["agent.run_id"] = session
    if name.startswith("agent.smartrouter."):
        values["gen_ai.operation.name"] = "chat"
    elif name in {"agent.index.search", "agent.index.review_packets"}:
        values["gen_ai.operation.name"] = "execute_tool"
        values["gen_ai.tool.name"] = name.removeprefix("agent.")
    else:
        values["gen_ai.operation.name"] = "invoke_agent"
    reset = _session_id.set(session)
    try:
        # Exception messages can contain tool payloads or credentials.
        with tracer.start_as_current_span(name, attributes=safe_attributes(values),
                                          record_exception=False, set_status_on_exception=False) as span:
            try:
                yield span
            except BaseException:
                span.set_status(Status(StatusCode.ERROR))
                span.set_attribute("agent.outcome", "failed")
                raise
    finally:
        _session_id.reset(reset)


def propagation_headers():
    headers = {}
    _trace_context.inject(headers)
    return {key: value for key, value in headers.items() if key in {"traceparent", "tracestate"}}


def current_trace_id():
    context = trace.get_current_span().get_span_context()
    return f"{context.trace_id:032x}" if context.is_valid else None


def flush():
    if _provider is not None:
        return _provider.force_flush(timeout_millis=2000)
    return True
