# ДЗ 2 — Observability на OpenTelemetry: метрики, логи, трейсы

Взят готовый open-source проект [liviaerxin/fastapi-celery-postgresql](https://github.com/liviaerxin/fastapi-celery-postgresql)
(FastAPI + Celery + Redis + PostgreSQL, исходное описание — в [README.original.md](README.original.md)) и к нему добавлен
полный observability-стек. Всё запускается одной командой через docker compose.

| Сигнал | Откуда | Куда | Где смотреть |
|---|---|---|---|
| **Метрики** | OTel SDK в API и воркере | OTel Collector → **Prometheus** | **Grafana**, дашборд «FastAPI + Celery: overview» |
| **Логи** | stdlib `logging` → OTel SDK | OTel Collector → **Grafana Loki** | Grafana → Explore → Loki, панели логов на дашборде |
| **Трейсы** | авто-инструментация FastAPI, Celery, SQLAlchemy, Redis + свои спаны | OTel Collector → **Jaeger** | Jaeger UI, Grafana → Explore → Jaeger |

## Запуск

```bash
docker compose up -d --build
```

| Сервис | URL |
|---|---|
| Приложение (кнопки Short / Medium / Long / Flaky) | http://localhost:8000 |
| **Grafana** (без логина, admin/admin) | http://localhost:3000 |
| **Jaeger UI** | http://localhost:16686 |
| **Prometheus** | http://localhost:9090 |
| Flower (мониторинг Celery из исходного проекта) | http://localhost:5566 |

Сервис `loadgen` сам создаёт задачи раз в ~3 секунды, поэтому графики и трейсы появляются сразу, руками кликать не нужно.

## Архитектура

```mermaid
flowchart LR
    subgraph app["Приложение (исходный проект)"]
        loadgen["loadgen<br/>(синтетические пользователи)"] --> web
        web["web: FastAPI<br/>service.name=fastapi-web"] -- "Celery: задача в очередь" --> redis[(Redis)]
        redis --> worker["worker: Celery<br/>service.name=celery-worker"]
        web --> db[(PostgreSQL)]
        worker -- "результат" --> redis
    end
    web -- "OTLP gRPC :4317<br/>traces + metrics + logs" --> col
    worker -- "OTLP gRPC :4317" --> col
    col["OpenTelemetry Collector"]
    col -- traces --> jaeger[Jaeger]
    col -- "logs (OTLP HTTP)" --> loki[Loki]
    prom[Prometheus] -- "scrape :8889" --> col
    grafana[Grafana] --> prom & loki & jaeger
```

Приложение ничего не знает про Jaeger, Loki и Prometheus — оно отдаёт все сигналы по одному протоколу (**OTLP**) в
**OpenTelemetry Collector**, а уже коллектор раскладывает их по хранилищам. Поменять Jaeger на Tempo или Loki на
Elasticsearch — это правка конфига коллектора, а не кода приложения.

## Что сделано

### 1. Инструментация приложения (`app/app/telemetry.py`)

Одна функция `setup_telemetry(service_name)` настраивает три провайдера OpenTelemetry SDK, у всех общий `Resource`
(`service.name`, `service.version`, `deployment.environment`, `service.instance.id`):

- **TracerProvider** + `BatchSpanProcessor` + OTLP-экспортёр;
- **MeterProvider** + `PeriodicExportingMetricReader` (отправка раз в 10 с);
- **LoggerProvider** + `LoggingInstrumentor`: обычный `logging` уходит по OTLP, и каждая запись, сделанная внутри
  спана, получает его `trace_id`/`span_id` (в консольный формат они тоже добавлены).

Авто-инструментация (библиотеки `opentelemetry-instrumentation-*`):

| Библиотека | Что даёт |
|---|---|
| FastAPI | спан на каждый HTTP-запрос + метрика `http.server.request.duration` |
| Celery | спан `apply_async/<task>` при отправке и `run/<task>` в воркере; **контекст трейса передаётся в заголовках задачи**, поэтому воркер продолжает тот же трейс |
| SQLAlchemy | спан на каждый SQL-запрос + метрики пула соединений |
| Redis | спаны операций с брокером/бэкендом результатов |

Особенность Celery: воркер работает в режиме prefork (форкает процессы), а gRPC-соединения и фоновые потоки
экспортёров нельзя наследовать через `fork`. Поэтому в воркере OTel инициализируется в сигнале `worker_process_init` —
отдельно в каждом дочернем процессе, а `service.instance.id` включает PID, чтобы метрики процессов не перетирали друг друга.

### 2. Свои метрики (бизнес-уровень)

| Метрика (имя в Prometheus) | Тип | Метки | Смысл |
|---|---|---|---|
| `tasks_created_total` | counter | `task_type` | сколько задач создано через API |
| `tasks_pending` | gauge (observable) | — | сколько задач API ещё ждёт |
| `celery_tasks_processed_total` | counter | `task_name`, `state` | завершённые задачи: SUCCESS / FAILURE |
| `celery_task_duration_seconds` | histogram | `task_name`, `state` | длительность выполнения задачи |

Плюс авто-метрики: `http_server_request_duration_seconds` (RPS, ошибки, латентность по `http_route` и коду ответа),
`db_client_connections_usage`, и внутренние метрики самого коллектора (`otelcol_receiver_accepted_*`).

### 3. Стек (`docker-compose.yml`, `observability/`)

| Компонент | Образ | Конфиг |
|---|---|---|
| OpenTelemetry Collector | `otel/opentelemetry-collector-contrib:0.166.0` | [otel-collector.yaml](observability/otel-collector.yaml): `otlp` receiver → `memory_limiter`, `batch` → `otlp/jaeger`, `prometheus` (:8889), `otlphttp/loki` |
| Prometheus | `prom/prometheus:v3.16.0` | [prometheus.yml](observability/prometheus.yml): скрейпит коллектор (:8889 — метрики приложения, :8888 — метрики коллектора) |
| Loki | `grafana/loki:3.7.11` | стандартный конфиг; логи принимает по нативному OTLP (`/otlp`), атрибуты (`trace_id`, `task_name`, …) хранит как structured metadata |
| Jaeger | `jaegertracing/jaeger:2.20.0` | all-in-one, хранение в памяти, принимает OTLP |
| Grafana | `grafana/grafana:13.3.2` | provisioning: [источники данных](observability/grafana/provisioning/datasources/datasources.yaml) и [дашборд](observability/grafana/dashboards/app-overview.json) (собирается скриптом [make_dashboard.py](observability/grafana/make_dashboard.py)) |

### 4. Связь сигналов между собой (корреляция)

- **лог → трейс**: в источнике Loki настроено derived field по `trace_id` — у строки лога появляется кнопка
  «Open trace in Jaeger»;
- **трейс → логи**: в источнике Jaeger настроен `tracesToLogsV2` — из любого спана кнопка «Logs for this span»
  открывает в Loki все строки с этим `trace_id` (из обоих сервисов);
- **метрика → трейс**: exemplars на гистограмме латентности (точки на графике p50/p95) ведут на трейс.

### 5. Небольшие правки самого проекта

- в UI и API добавлен тип задачи **`flaky`** — падает с вероятностью ~30%, чтобы на дашборде и в трейсах были ошибки;
- исправлены баги исходного проекта, которые проявились бы с падающими задачами:
  - фоновый цикл синхронизации удалял из списка только задачи в `SUCCESS` — упавшие (`FAILURE`) опрашивались бы вечно,
    и метрика `tasks_pending` росла бы без конца; к тому же удаление шло прямо во время обхода списка;
  - `GET /tasks/{id}` для несуществующего id падал с 500 (`AttributeError`) — теперь 404;
- `print` заменены на `logging`, чтобы всё попадало в Loki;
- Celery 5.2 → 5.5: старая версия требовала `importlib-metadata<5`, что конфликтует с OpenTelemetry;
- добавлены prod-`Dockerfile` (код в образе) и генератор нагрузки `loadgen/`.

## Что показать на паре (5 минут)

1. `docker compose up -d --build`, открыть http://localhost:8000 и нажать пару кнопок (особенно **Flaky**).
2. **Grafana → дашборд «FastAPI + Celery: overview»**:
   RPS и p95 по эндпоинтам, задачи по типам, доля упавших задач, длительность задач, пул соединений к БД,
   поток данных через коллектор, внизу — логи.
3. В панели «Errors and warnings» раскрыть строку `flaky task failed` → **Open trace in Jaeger**.
4. В трейсе видно весь путь одного запроса через два сервиса:
   ```
   fastapi-web   POST /tasks
   fastapi-web     INSERT db / SELECT db
   fastapi-web     apply_async/create_flaky_task
   fastapi-web       LPUSH                     (задача ушла в Redis)
   celery-worker     run/create_flaky_task     (ERROR: upstream service did not respond)
   celery-worker       GET / SETEX PUBLISH     (результат в Redis)
   ```
5. Из спана `run/create_flaky_task` → **Logs for this span**: логи API («task submitted») и воркера
   («started», «failed», стектрейс) — по одному `trace_id`.
6. Jaeger UI (http://localhost:16686) → сервис `celery-worker`, фильтр `error=true` — все упавшие задачи.

## С чем пришлось разобраться

- **Jaeger 2.21+ убрал классический HTTP API** (`/api/services`, `/api/traces`), оставив `/api/v3`, а источник данных
  Jaeger в Grafana работает через классический. Поэтому Jaeger закреплён на 2.20.0 — последней версии с этим API.
- **Дубли логов**: `LoggingInstrumentor` в 0.66 сам вешает OTLP-обработчик на root-логгер; второй, добавленный руками,
  давал каждую строку дважды. Свой обработчик оставлен только на `celery.task` (у него `propagate=False`).
- Метрики коллектора в 0.166 называются без суффикса `_total` (`otelcol_receiver_accepted_spans`).
- **Exemplars** SDK записывает сам, но `prometheus`-экспортёр коллектора отдаёт их только в формате OpenMetrics
  (`enable_open_metrics: true`), а Prometheus хранит их только с `--enable-feature=exemplar-storage`.

## Шпаргалка к защите

- **Чем метрики, логи и трейсы отличаются?** Метрики — агрегированные числа во времени (дёшево хранить, удобно для
  алертов: «сколько», «как быстро»). Логи — отдельные события с текстом («что произошло»). Трейс — путь одного запроса
  через все сервисы с таймингами каждого шага («где именно тормозит/падает»).
- **Зачем коллектор, если SDK умеет слать прямо в Jaeger?** Один протокол на выходе приложения, батчинг и ограничение
  памяти в одном месте, бэкенды меняются конфигом. Приложение не зависит от того, какие хранилища используются.
- **Как воркер попадает в тот же трейс, что и HTTP-запрос?** Инструментация Celery при `apply_async` кладёт контекст
  (W3C `traceparent`) в заголовки сообщения, а в воркере достаёт его и создаёт дочерний спан.
- **Почему push (OTLP) для приложения, но pull для Prometheus?** Prometheus сам скрейпит `/metrics` коллектора, а
  коллектор принимает push от приложения — приложению не нужно открывать порт с метриками.
- **Что такое exemplar?** Ссылка с конкретной точки метрики (например, медленного запроса в гистограмме) на трейс,
  который её породил.
