import json
import logging
import os
import time
import uuid

import httpx
from fastapi import FastAPI, HTTPException, Response
from opentelemetry import metrics, trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest

SERVICE = os.getenv("OTEL_SERVICE_NAME", "order-api")
OTLP_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel-collector:4317")
PAYMENT_URL = os.getenv("PAYMENT_WORKER_URL", "http://payment-worker:8001")

resource = Resource.create({"service.name": SERVICE, "deployment.environment": "lab"})
trace.set_tracer_provider(TracerProvider(resource=resource))
trace.get_tracer_provider().add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=OTLP_ENDPOINT, insecure=True)))
metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=OTLP_ENDPOINT, insecure=True), export_interval_millis=15000)]))
log_provider = LoggerProvider(resource=resource)
log_provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter(endpoint=OTLP_ENDPOINT, insecure=True)))
set_logger_provider(log_provider)

logger = logging.getLogger(SERVICE)
logger.setLevel(logging.INFO)
logger.addHandler(LoggingHandler(level=logging.INFO, logger_provider=log_provider))

tracer = trace.get_tracer(SERVICE)
meter = metrics.get_meter(SERVICE)
otlp_orders = meter.create_counter("otel_order_api_requests_total")
otlp_bomb_gauge = meter.create_gauge("order_api_cardinality_bomb")
prom_orders = Counter("order_api_requests_total", "Order API requests", ["route", "status"])

app = FastAPI(title="order-api")
FastAPIInstrumentor.instrument_app(app)
HTTPXClientInstrumentor().instrument()


def emit_log(level: int, msg: str, **extra) -> None:
    ctx = trace.get_current_span().get_span_context()
    payload = {"service": SERVICE, "message": msg, "trace_id": f"{ctx.trace_id:032x}" if ctx.is_valid else "", "span_id": f"{ctx.span_id:016x}" if ctx.is_valid else "", **extra}
    logger.log(level, json.dumps(payload, ensure_ascii=False), extra=extra)


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE}


@app.get("/metrics")
def prom_metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/orders/{order_id}")
async def create_order(order_id: str, amount: float = 100.0):
    t0 = time.perf_counter()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(f"{PAYMENT_URL}/charge", json={"order_id": order_id, "amount": amount})
    status = str(resp.status_code)
    prom_orders.labels(route="/orders/{id}", status=status).inc()
    otlp_orders.add(1, {"http.route": f"/orders/{order_id}", "http.status_code": status, "service": SERVICE})
    emit_log(logging.INFO if resp.status_code < 500 else logging.ERROR, "order_processed", order_id=order_id, status=status, latency_ms=round((time.perf_counter() - t0) * 1000, 1))
    if resp.status_code >= 500:
        raise HTTPException(status_code=502, detail=resp.text)
    return {"order_id": order_id, "payment": resp.json()}


@app.post("/fault/latency-500")
async def fault_latency_500(error_code: str = "ERR_GATEWAY_TIMEOUT_V2", latency_ms: int = 850):
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(f"{PAYMENT_URL}/charge", json={"order_id": str(uuid.uuid4()), "amount": 250.0, "inject_error_code": error_code, "inject_latency_ms": latency_ms})
    prom_orders.labels(route="/fault/latency-500", status=str(resp.status_code)).inc()
    return Response(content=resp.text, status_code=resp.status_code, media_type="application/json")


@app.post("/fault/cardinality-bomb")
def fault_cardinality_bomb(series_count: int = 5):
    for i in range(series_count):
        uid = str(uuid.uuid4())
        attrs = {"service": SERVICE, "http.target": f"/orders/{uid}", "http.route": f"/orders/{uid}"}
        attrs.update({f"dyn_label_{k:02d}": f"val-{uid[:8]}-{k}" for k in range(32)})
        otlp_bomb_gauge.set(float("nan") if i == 0 else float(i + 1), attrs)
    return {"injected_series": series_count, "labels_per_series": 35, "nan_injected": True}


@app.post("/fault/pii-leak")
def fault_pii_leak():
    with tracer.start_as_current_span("checkout_pii_test") as span:
        span.set_attribute("http.request.header.authorization", "Bearer sk-live-9988776655")
        span.set_attribute("card_pan", "4111-1111-1111-1234")
        span.set_attribute("email", "alice.sre@example.com")
        emit_log(logging.WARNING, "PII leak test Bearer sk-live-9988776655 card 4111-1111-1111-1234 alice.sre@example.com", authorization="Bearer sk-live-9988776655", card_pan="4111-1111-1111-1234", email="alice.sre@example.com")
    return {"pii_emitted": True}
