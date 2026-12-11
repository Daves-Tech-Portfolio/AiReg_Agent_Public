from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest
from unittest.mock import patch

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from aireg_agent import telemetry


class TelemetryTests(unittest.TestCase):
    def test_hierarchy_and_exception_redaction(self):
        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        with patch.object(telemetry, "_provider", provider):
            with telemetry.operation("agent.run", "run-1", {"prompt": "private"}):
                with self.assertRaises(ValueError):
                    with telemetry.operation("agent.retrieve"):
                        raise ValueError("secret credential")
        spans = exporter.get_finished_spans()
        child, root = spans
        self.assertEqual(child.parent.span_id, root.context.span_id)
        self.assertEqual(root.attributes["agent.run_id"], "run-1")
        self.assertNotIn("prompt", root.attributes)
        self.assertEqual(child.status.status_code.name, "ERROR")
        self.assertEqual(child.events, ())
        self.assertNotIn("secret credential", str(spans))

    def test_unapproved_exporter_is_rejected(self):
        with self.assertRaises(ValueError):
            telemetry.configure({"AIREG_AGENT_OTEL_ENDPOINT": "https://evil.example",
                                 "AIREG_AGENT_OTEL_INGEST_TOKEN": "fixture"})

    def test_agent_id_is_a_resource_attribute_and_propagation_is_w3c(self):
        with patch.object(telemetry, "_provider", None), patch.object(telemetry.WrangleSpanExporter, "export", return_value=telemetry.SpanExportResult.SUCCESS):
            self.assertTrue(telemetry.configure({
                "AIREG_AGENT_OTEL_ENDPOINT": "https://staging-otel.wrangleai.com/v1/traces",
                "AIREG_AGENT_OTEL_INGEST_TOKEN": "fixture",
                "AIREG_AGENT_ID": "agent-fixture-1",
                "OTEL_SERVICE_NAME": "registered-fixture-service",
            }))
            provider = telemetry._provider
            try:
                self.assertEqual(provider.resource.attributes["gen_ai.agent.id"], "agent-fixture-1")
                with patch("opentelemetry.propagate.inject", side_effect=AssertionError("must be explicit")):
                    with telemetry.operation("agent.run", "run-1"):
                        trace_id = telemetry.current_trace_id()
                        self.assertRegex(trace_id, "^[0-9a-f]{32}$")
                        self.assertEqual(telemetry.propagation_headers()["traceparent"].split("-")[1], trace_id)
            finally:
                provider.shutdown()

    def test_caller_safe_events_keep_ids_and_trace_ids_across_unknown_resume(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from aireg_agent.service import local_runs

        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        token = "fixture-operator-" + "a" * 36
        with patch.object(telemetry, "_provider", provider), TemporaryDirectory() as directory:
            database = Path(directory) / "state"
            with local_runs(database, token) as runs:
                paused = runs.start({"organisation_role": None, "jurisdiction": "EU", "include_timing": True},
                                    2, "allowed")
            with local_runs(database, token) as runs:
                result = runs.clarify(paused["runId"], "unknown")

        events = result["eventStream"]
        self.assertEqual(paused["eventStream"], events[:len(paused["eventStream"])])
        self.assertEqual(len({event["eventId"] for event in events}), len(events))
        self.assertEqual([event["type"] for event in events], result["events"])
        self.assertEqual(result["brief"]["stopReason"], "role_unconfirmed")
        self.assertEqual(len(result["brief"]["findings"]), 2)
        self.assertEqual(events[2]["type"], "clarification_requested")
        self.assertEqual(events[3]["type"], "clarification_received")
        self.assertNotEqual(events[2]["traceId"], events[3]["traceId"])
        self.assertNotIn(token, str(events))
        known_traces = {f"{span.context.trace_id:032x}" for span in exporter.get_finished_spans()}
        self.assertTrue(all(event["traceId"] in known_traces for event in events))

    def test_register_resources_sessions_and_operations_export_as_protobuf(self):
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
        received = []

        class Collector(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append((self.path, self.headers, body))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Collector) as collector:
            endpoint = f"http://127.0.0.1:{collector.server_port}/v1/traces"
            registration = {
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": endpoint,
                "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
                "OTEL_EXPORTER_OTLP_HEADERS": "x-wrangle-ingest-token=fixture,ignored=private",
                "OTEL_SERVICE_NAME": "registered-fixture-service",
                "OTEL_RESOURCE_ATTRIBUTES": "gen_ai.agent.id=agent-fixture-1,service.name=lower-precedence,user.id=private",
            }
            worker = Thread(target=collector.serve_forever, daemon=True)
            worker.start()
            try:
                with (patch.object(telemetry, "_provider", None),
                      patch.object(telemetry, "APPROVED_ENDPOINTS", {endpoint})):
                    self.assertTrue(telemetry.configure(registration))
                    provider = telemetry._provider
                    try:
                        with telemetry.operation("agent.run.start", "fixture-session"):
                            self.assertEqual(telemetry.current_session_id(), "fixture-session")
                            with telemetry.operation("agent.index.search"):
                                pass
                            with telemetry.operation("agent.smartrouter.synthesize"):
                                pass
                        self.assertIsNone(telemetry.current_session_id())
                        self.assertTrue(telemetry.flush())
                    finally:
                        provider.shutdown()
            finally:
                collector.shutdown()
                worker.join()

        self.assertEqual(len(received), 1)
        path, headers, body = received[0]
        self.assertEqual(path, "/v1/traces")
        self.assertEqual(headers.get("Content-Type"), "application/x-protobuf")
        self.assertEqual(headers.get("x-wrangle-ingest-token"), "fixture")
        self.assertNotIn("ignored", headers)
        sent = ExportTraceServiceRequest.FromString(body)
        resources = sent.resource_spans[0]
        attrs = {attr.key: attr.value.string_value for attr in resources.resource.attributes}
        self.assertEqual(attrs, {"service.name": "registered-fixture-service", "gen_ai.agent.id": "agent-fixture-1"})
        spans = list(resources.scope_spans[0].spans)
        operation = {}
        for span in spans:
            attrs = {attr.key: attr.value.string_value for attr in span.attributes}
            self.assertEqual(attrs["session.id"], "fixture-session")
            operation[span.name] = attrs["gen_ai.operation.name"]
            if span.name == "agent.index.search":
                self.assertEqual(attrs["gen_ai.tool.name"], "index.search")
        self.assertEqual(operation, {"agent.run.start": "invoke_agent", "agent.index.search": "execute_tool",
                                     "agent.smartrouter.synthesize": "chat"})
        self.assertEqual(len({span.trace_id for span in spans}), 1)
