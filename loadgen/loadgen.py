"""Traffic generator: submits tasks to the API and polls their status, like a user clicking the buttons."""

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request

API = os.getenv("API_URL", "http://web:8000")
RPS_PAUSE = float(os.getenv("PAUSE_SECONDS", "3"))
TYPES = ["short", "medium", "long", "flaky", "flaky"]


def call(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:  # API not ready yet
        print(f"request failed: {method} {path}: {e}", flush=True)
        return None, None


def follow(task_id: int) -> None:
    for _ in range(40):
        status, task = call("GET", f"/tasks/{task_id}")
        if task and task.get("celery_task_status") in ("SUCCESS", "FAILURE"):
            print(f"task {task_id}: {task['celery_task_status']}", flush=True)
            return
        time.sleep(2)


def main() -> None:
    print(f"load generator -> {API}", flush=True)
    while True:
        status, task = call("POST", "/tasks", {"type": random.choice(TYPES)})
        if status == 201 and task:
            threading.Thread(target=follow, args=(task["id"],), daemon=True).start()
        call("GET", "/")
        if random.random() < 0.1:
            call("GET", f"/tasks/{random.randint(100000, 999999)}")  # unknown id -> 404
        time.sleep(RPS_PAUSE)


if __name__ == "__main__":
    main()
