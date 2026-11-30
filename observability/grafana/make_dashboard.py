"""Generates the Grafana dashboard JSON (keeps panel layout readable instead of hand-writing 600 lines of JSON)."""
import json
import sys

PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}

panels = []
_id = 0


def add(panel, x, y, w, h):
    global _id
    _id += 1
    panel.update({"id": _id, "gridPos": {"x": x, "y": y, "w": w, "h": h}})
    panels.append(panel)


def row(title, y):
    add({"type": "row", "title": title, "collapsed": False, "panels": []}, 0, y, 24, 1)


def prom_targets(*exprs):
    return [
        {"refId": chr(65 + i), "datasource": PROM, "expr": e, "legendFormat": l, "exemplar": True}
        for i, (e, l) in enumerate(exprs)
    ]


def stat(title, expr, unit, x, y, w=6, thresholds=None, decimals=None):
    p = {
        "type": "stat",
        "title": title,
        "datasource": PROM,
        "targets": prom_targets((expr, "")),
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background", "graphMode": "area"},
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "thresholds": {"mode": "absolute", "steps": thresholds or [{"color": "green", "value": None}]},
            },
            "overrides": [],
        },
    }
    if decimals is not None:
        p["fieldConfig"]["defaults"]["decimals"] = decimals
    add(p, x, y, w, 4)


def ts(title, exprs, unit, x, y, w=12, h=8, stack=False, bars=False, desc=""):
    custom = {"lineWidth": 2, "fillOpacity": 15, "showPoints": "never"}
    if stack:
        custom["stacking"] = {"mode": "normal"}
    if bars:
        custom.update({"drawStyle": "bars", "fillOpacity": 80})
    add(
        {
            "type": "timeseries",
            "title": title,
            "description": desc,
            "datasource": PROM,
            "targets": prom_targets(*exprs),
            "fieldConfig": {"defaults": {"unit": unit, "custom": custom}, "overrides": []},
            "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": ["lastNotNull"]},
                        "tooltip": {"mode": "multi"}},
        },
        x, y, w, h,
    )


def logs(title, expr, x, y, w=24, h=10):
    add(
        {
            "type": "logs",
            "title": title,
            "datasource": LOKI,
            "targets": [{"refId": "A", "datasource": LOKI, "expr": expr}],
            "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending",
                        "enableLogDetails": True, "showLabels": False},
        },
        x, y, w, h,
    )


WEB = 'job="fastapi-web"'

row("Overview", 0)
stat("HTTP requests / s", f"sum(rate(http_server_request_duration_seconds_count{{{WEB}}}[1m]))", "reqps", 0, 1, decimals=2)
stat("HTTP p95 latency", f"histogram_quantile(0.95, sum by (le) (rate(http_server_request_duration_seconds_bucket{{{WEB}}}[5m])))",
     "s", 6, 1, thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 0.3}, {"color": "red", "value": 1}])
stat("Tasks in progress", "sum(tasks_pending)", "short", 12, 1,
     thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 10}, {"color": "red", "value": 30}])
stat("Task failure ratio (15m)",
     'sum(increase(celery_tasks_processed_total{state="FAILURE"}[15m])) / sum(increase(celery_tasks_processed_total[15m]))',
     "percentunit", 18, 1, thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 0.1}, {"color": "red", "value": 0.25}])

row("HTTP (FastAPI auto-instrumentation)", 5)
ts("Requests / s by route and status",
   [(f"sum by (http_request_method, http_route, http_response_status_code) (rate(http_server_request_duration_seconds_count{{{WEB}}}[1m]))",
     "{{http_request_method}} {{http_route}} {{http_response_status_code}}")], "reqps", 0, 6)
ts("Latency p50 / p95 by route",
   [(f"histogram_quantile(0.5, sum by (le, http_route) (rate(http_server_request_duration_seconds_bucket{{{WEB}}}[5m])))", "p50 {{http_route}}"),
    (f"histogram_quantile(0.95, sum by (le, http_route) (rate(http_server_request_duration_seconds_bucket{{{WEB}}}[5m])))", "p95 {{http_route}}")],
   "s", 12, 6, desc="Exemplars (dots) link a latency point to its trace in Jaeger")

row("Celery tasks (custom metrics)", 14)
ts("Tasks submitted / min by type", [("sum by (task_type) (rate(tasks_created_total[2m])) * 60", "{{task_type}}")],
   "short", 0, 15, w=8, stack=True, bars=True)
ts("Tasks finished / min by state", [("sum by (state) (rate(celery_tasks_processed_total[2m])) * 60", "{{state}}")],
   "short", 8, 15, w=8, stack=True, bars=True)
ts("Task duration p95 by task",
   [("histogram_quantile(0.95, sum by (le, task_name) (rate(celery_task_duration_seconds_bucket[5m])))", "{{task_name}}")],
   "s", 16, 15, w=8)

row("Infrastructure", 23)
ts("DB connection pool (SQLAlchemy)", [("sum by (state) (db_client_connections_usage)", "{{state}}")], "short", 0, 24, w=12)
ts("OpenTelemetry Collector: accepted items / s",
   [("sum(rate(otelcol_receiver_accepted_spans[1m]))", "spans"),
    ("sum(rate(otelcol_receiver_accepted_log_records[1m]))", "log records"),
    ("sum(rate(otelcol_receiver_accepted_metric_points[1m]))", "metric points")],
   "short", 12, 24, w=12)

row("Logs (Loki)", 32)
logs("Errors and warnings (click a line -> TraceID -> trace in Jaeger)",
     '{service_name=~"fastapi-web|celery-worker"} | severity_text=~"ERROR|WARNING"', 0, 33, h=9)
logs("All application logs", '{service_name=~"fastapi-web|celery-worker"}', 0, 42, h=12)

dashboard = {
    "uid": "app-overview",
    "title": "FastAPI + Celery: overview",
    "tags": ["hw2", "opentelemetry"],
    "timezone": "browser",
    "refresh": "10s",
    "time": {"from": "now-30m", "to": "now"},
    "schemaVersion": 39,
    "editable": True,
    "panels": panels,
    "links": [{"title": "Jaeger UI", "url": "http://localhost:16686", "type": "link", "targetBlank": True}],
}

with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(dashboard, f, indent=2, ensure_ascii=False)
print(f"{len(panels)} panels written")
