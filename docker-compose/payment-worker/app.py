import asyncio
import json
import logging
import os
import time
from typing import Optional

from fastapi import FastAPI, HTTPException, Response
from opentelemetry import metrics, trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel

SERVICE = os.getenv("OTEL_SERVICE_NAME", "payment-worker")
OTLP_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel-collector:4317")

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

meter = metrics.get_meter(SERVICE)
otlp_payments = meter.create_counter("otel_payment_requests_total")
otlp_duration = meter.create_histogram("otel_payment_processing_duration_ms")
prom_payments = Counter("payment_requests_total", "Payment charge attempts", ["service", "status"])
prom_latency = Histogram(
    "payment_processing_duration_ms",
    "Payment latency ms",
    ["service"],
    buckets=(10, 25, 50, 100, 250, 500, 1000, 2500, 5000),
)

app = FastAPI(title="payment-worker")
FastAPIInstrumentor.instrument_app(app)


class ChargeRequest(BaseModel):
    order_id: str
    amount: float
    inject_error_code: Optional[str] = None
    inject_latency_ms: int = 35


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE}


@app.get("/metrics")
def prom_metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/charge")
async def charge(req: ChargeRequest):
    t0 = time.perf_counter()
    await asyncio.sleep(max(req.inject_latency_ms, 0) / 1000.0)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    span = trace.get_current_span()
    ctx = span.get_span_context()
    ids = {"trace_id": f"{ctx.trace_id:032x}" if ctx.is_valid else "", "span_id": f"{ctx.span_id:016x}" if ctx.is_valid else ""}
    if req.inject_error_code:
        span.set_status(Status(StatusCode.ERROR, req.inject_error_code))
        prom_payments.labels(service=SERVICE, status="500").inc()
        prom_latency.labels(service=SERVICE).observe(elapsed_ms)
        otlp_payments.add(1, {"service": SERVICE, "status": "500", "error_code": req.inject_error_code})
        otlp_duration.record(elapsed_ms, {"service": SERVICE, "status": "500"})
        logger.error(json.dumps({"service": SERVICE, "error_code": req.inject_error_code, "order_id": req.order_id, "latency_ms": elapsed_ms, **ids}), extra={"error_code": req.inject_error_code, **ids})
        raise HTTPException(status_code=500, detail={"error_code": req.inject_error_code, **ids})
    prom_payments.labels(service=SERVICE, status="200").inc()
    prom_latency.labels(service=SERVICE).observe(elapsed_ms)
    otlp_payments.add(1, {"service": SERVICE, "status": "200"})
    otlp_duration.record(elapsed_ms, {"service": SERVICE, "status": "200"})
    logger.info(json.dumps({"service": SERVICE, "status": "charged", "order_id": req.order_id, "latency_ms": elapsed_ms, **ids}), extra=ids)
    return {"status": "charged", "order_id": req.order_id, "latency_ms": elapsed_ms, **ids}
