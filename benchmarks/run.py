"""Run only against a disposable local Relay Compose project on port 8011."""

# isort: off
from locust import HttpUser, task
from locust.env import Environment
import gevent
import csv
import time
import requests
from pathlib import Path
from collections import Counter
from statistics import mean, quantiles
# isort: on

HOST = "http://127.0.0.1:8011"
ADMIN = {"Authorization": "Bearer relay-demo-admin"}
PATH = "/v1/chat/completions"
BODY = {
    "model": "demo",
    "messages": [{"role": "user", "content": "relay benchmark"}],
    "max_tokens": 20,
    "temperature": 0,
}
LIMITS = {"rpm": 60000, "tpm": 1000000, "burst": 2000}


def send(path, body, headers=ADMIN):
    result = requests.post(HOST + path, headers=headers, json=body, timeout=15)
    result.raise_for_status()
    return result.json()


def issue(user, **limits):
    key = send("/api/keys", dict(user=user, admin=False, **limits))["key"]
    return {"Authorization": "Bearer " + key}


def simulate(mode):
    send("/api/simulate", {"provider": "primary", "mode": mode})


def overhead():
    lines = requests.get(HOST + "/metrics", timeout=5).text.splitlines()
    return [
        sum(
            float(line.split()[1])
            for line in lines
            if line.startswith("relay_overhead_seconds_" + s + " ")
        )
        for s in ("sum", "count")
    ]


def scenario(name, users, headers, seconds=5):
    samples = []
    statuses = Counter()
    path = "/api/direct" if name == "direct" else PATH
    payload = dict(BODY, cache=name == "cached")
    if name == "cached":
        send(path, payload, headers)

    class Client(HttpUser):
        host = HOST

        @task
        def chat(self):
            self.client.post(path, headers=headers, json=payload, timeout=10)

    env = Environment(user_classes=[Client], stop_timeout=10)

    @env.events.request.add_listener
    def collect(response, response_time, **kwargs):
        samples.append(response_time)
        statuses[response.status_code] += 1

    runner = env.create_local_runner()
    before, count = overhead()
    start = time.perf_counter()
    runner.start(users, spawn_rate=100)
    gevent.sleep(seconds)
    runner.quit()
    elapsed = time.perf_counter() - start
    after, total = overhead()
    cuts = quantiles(samples, n=100, method="inclusive")
    row = [
        name,
        users,
        len(samples),
        elapsed,
        len(samples) / elapsed,
        mean(samples),
        cuts[49],
        cuts[94],
        cuts[98],
        100 * (1 - statuses[200] / len(samples)),
        statuses[429],
        1000 * (after - before) / (total - count) if total > count else "",
    ]
    print(name, users, statuses, flush=True)
    if statuses[200] + statuses[429] != len(samples):
        raise RuntimeError(statuses)
    return [round(v, 2) if isinstance(v, float) else v for v in row]


def main():
    out = Path(__file__).parent / "results"
    send("/api/budget", dict(daily=100, monthly=500, **LIMITS))
    normal = issue("bench", **LIMITS)
    limited = issue("limited", rpm=1, tpm=10000, burst=2)
    with (out / "load.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "mode",
                "users",
                "n",
                "seconds",
                "rps",
                "mean_ms",
                "p50_ms",
                "p95_ms",
                "p99_ms",
                "error_pct",
                "http429",
                "overhead_ms",
            ]
        )
        for n in [1, 8]:
            for mode in ["direct", "normal", "cached"]:
                writer.writerow(
                    scenario(mode, n, ADMIN if mode == "direct" else normal)
                )
        try:
            simulate("outage")
            writer.writerow(scenario("outage", 8, normal, 3))
        finally:
            simulate("ok")
        start = time.perf_counter()
        while time.perf_counter() - start < 15:
            data = send(PATH, BODY, normal)
            if data["model"] == "mock-alpha":
                break
            gevent.sleep(0.15)
        else:
            raise RuntimeError("Primary did not recover")
        (out / "recovery.txt").write_text(
            f"{time.perf_counter() - start:.3f} seconds from restore to first completed primary response.\n"
        )
        writer.writerow(scenario("limited", 8, limited, 1))


if __name__ == "__main__":
    main()
