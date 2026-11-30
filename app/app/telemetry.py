"""OpenTelemetry setup shared by the FastAPI app and the Celery worker.

All three signals are sent over OTLP/gRPC to the OpenTelemetry Collector
(OTEL_EXPORTER_OTLP_ENDPOINT), which fans them out:
traces -> Jaeger, metrics -> Prometheus, logs -> Loki.
"""

import logging
import os
import socket

from opentelemetry import metrics, trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

LOG_FORMAT = (
    "%(asctime)s %(levelname)s [%(name)s] "
    "[trace_id=%(otelTraceID)s span_id=%(otelSpanID)s] %(message)s"
)

_configured = False


def setup_telemetry(service_name: str) -> None:
    """Configures tracer, meter and logger providers once per process."""
    global _configured
    if _configured:
        return
    _configured = True

    resource = Resource.create(
        {
            "service.name": service_name,
            "service.version": os.getenv("APP_VERSION", "dev"),
            # Unique per process: Celery prefork children must not overwrite each other's metrics.
            "service.instance.id": f"{socket.gethostname()}-{os.getpid()}",
            "deployment.environment": os.getenv("DEPLOY_ENV", "local"),
        }
    )

    # Traces
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer_provider)

    # Metrics (pushed to the collector every 10 s)
    reader = PeriodicExportingMetricReader(OTLPMetricExporter(), export_interval_millis=10_000)
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))

    # Logs: stdlib logging -> OTLP. Records written inside a span carry its trace_id/span_id.
    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    set_logger_provider(logger_provider)

    # LoggingInstrumentor attaches an OTLP handler to the root logger (using the provider above) and adds
    # trace_id/span_id to the console format too (handy for `docker compose logs`).
    LoggingInstrumentor().instrument(set_logging_format=True, logging_format=LOG_FORMAT, log_level=logging.INFO)
    logging.getLogger().setLevel(logging.INFO)
    # In the worker Celery sets propagate=False on task loggers, so they get their own OTLP handler.
    task_logger = logging.getLogger("celery.task")
    task_logger.propagate = False
    task_logger.addHandler(LoggingHandler(level=logging.INFO, logger_provider=logger_provider))

    # Both processes talk to Redis (broker / result backend).
    RedisInstrumentor().instrument()
