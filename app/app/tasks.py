import logging
import random
import time

from celery import Celery
from celery.signals import task_postrun, task_prerun, worker_process_init
from celery.utils.log import get_task_logger
from opentelemetry import metrics

app = Celery("tasks")
app.config_from_object("app.celeryconfig")

logger = get_task_logger(__name__)


@worker_process_init.connect(weak=False)
def init_worker_telemetry(*args, **kwargs):
    """Celery forks worker processes, so OpenTelemetry is set up inside every child process."""
    from opentelemetry.instrumentation.celery import CeleryInstrumentor

    from .telemetry import setup_telemetry

    setup_telemetry("celery-worker")
    CeleryInstrumentor().instrument()
    _init_metrics()
    logging.getLogger(__name__).info("worker process telemetry initialised")


# ---------------------------------------------------------------- metrics
_task_duration = None
_tasks_processed = None
_task_started_at: dict = {}


def _init_metrics() -> None:
    global _task_duration, _tasks_processed
    meter = metrics.get_meter("app.tasks")
    _task_duration = meter.create_histogram(
        "celery.task.duration", unit="s", description="Celery task execution time"
    )
    _tasks_processed = meter.create_counter(
        "celery.tasks.processed", description="Finished Celery tasks by name and final state"
    )


@task_prerun.connect(weak=False)
def _on_task_start(task_id=None, **kwargs):
    _task_started_at[task_id] = time.monotonic()


@task_postrun.connect(weak=False)
def _on_task_done(task_id=None, task=None, state=None, **kwargs):
    started = _task_started_at.pop(task_id, None)
    if _task_duration is None or started is None:
        return
    attrs = {"task_name": task.name, "state": state or "UNKNOWN"}
    _task_duration.record(time.monotonic() - started, attrs)
    _tasks_processed.add(1, attrs)


# ---------------------------------------------------------------- tasks
@app.task(bind=True, name="create_short_task")
def create_short_task(self) -> bool:
    logger.info("short task started")
    time.sleep(10)
    logger.info("short task finished")
    return True


@app.task(name="create_medium_task")
def create_medium_task() -> bool:
    logger.info("medium task started")
    time.sleep(20)
    logger.info("medium task finished")
    return True


@app.task(name="create_long_task")
def create_long_task() -> bool:
    logger.info("long task started")
    time.sleep(30)
    logger.info("long task finished")
    return True


@app.task(name="create_flaky_task")
def create_flaky_task() -> bool:
    """Added for the observability demo: fails ~30% of the time, so errors show up in traces, logs and metrics."""
    duration = random.uniform(1, 5)
    logger.info("flaky task started, will take %.1fs", duration)
    time.sleep(duration)
    if random.random() < 0.3:
        logger.error("flaky task failed: upstream service did not respond")
        raise RuntimeError("upstream service did not respond")
    logger.info("flaky task finished")
    return True
