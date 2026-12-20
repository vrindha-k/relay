# Relay · LLM gateway

Relay gives chat clients one endpoint for routing, capacity controls and cost estimates. It records the upstream attempts behind each answer so an operator can distinguish a slow model from a retry, an open circuit or a cache hit. Two deterministic adapters make outages reproducible on a laptop.

![Dashboard with live request data](docs/overview.png)

## Start locally

Run `docker compose up --build` from the repository root with Docker Desktop or Docker Engine and Compose v2. The backend migrates PostgreSQL and creates one demo team on first boot. No model download or commercial credential is needed. Use `docker compose down` to stop, preserving the database.

| Service | Local address | Access |
|---|---|---|
| Dashboard | http://localhost:8080 | Public demo key preselected |
| Swagger | http://localhost:8000/docs | Authorize with `relay-demo-admin` |
| Grafana | http://localhost:3000/d/gateway | `admin` / `relay-demo` |
| Prometheus | http://localhost:9090 | Operator metrics |

The demo credentials are public. Keep these ports on loopback. Copy `.env.example` to `.env` for overrides. If a port is occupied, set API_PORT or UI_PORT, then recreate the stack. Check `docker compose ps`, `docker compose logs backend` and GET /ready for startup problems. Allow two scrape intervals for rate charts. Changing ADMIN_KEY does not rotate an existing credential.

## Reproduce an outage

1. In Playground select **demo**, priority routing and no cache. Send a message and check that primary answered.
2. In Provider health change primary to **outage**. Send twice more. Open Request logs to see two 503 attempts followed by backup success. The next call skips primary.
3. Restore **ok**. Wait five seconds and send again. One half-open probe can run. Success closes the breaker. Inspect the transitions in the incidents list returned by GET /api/stats.

With the default settings and Python dependencies installed, `python scripts/failover.py` runs and asserts this sequence. It changes the local demo team's simulation mode.

![Streaming playground](docs/playground.png)

## Architecture

~~~mermaid
flowchart LR
  UI[React + nginx] --> API[FastAPI]
  SDK[Chat client] --> API
  API --> R[Redis buckets and cache]
  API --> DB[(PostgreSQL ledger)]
  API --> Router --> Mock[Mock pair]
  Router --> HTTPX --> Providers[Ollama / OpenAI / Anthropic]
  Prometheus --> API
  Grafana --> Prometheus
~~~

[Engineering decisions, request lifecycle, failover sequence and database ER diagram](docs/architecture.md) · [Benchmark methods](benchmarks/README.md) · [Portfolio summary](docs/RESUME.md)

The Python 3.12 service uses AsyncIO, Pydantic, HTTPX, SQLAlchemy Core and Alembic. The TypeScript client uses React, Vite, Tailwind, Recharts and Lucide. It polls every five seconds. The dashboard summarizes up to 1,000 recent visible events. Budget totals use the full applicable ledger. Prometheus aggregates across tenants. OpenTelemetry creates completion and attempt spans. Enable TRACE_CONSOLE=1 for local span output.

## API

~~~bash
curl http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer relay-demo-admin' -H 'Content-Type: application/json' \
  -d '{"model":"demo","messages":[{"role":"user","content":"Hello"}],"strategy":"cost"}'
~~~

~~~python
import httpx

response = httpx.post(
    "http://localhost:8000/v1/chat/completions",
    headers={"Authorization": "Bearer relay-demo-admin"},
    json={"model": "demo", "messages": [{"role": "user", "content": "Hello"}]},
    timeout=20,
)
print(response.raise_for_status().json()["choices"][0]["message"])
~~~

Use the /v1 base URL and a Relay bearer key. The OpenAI-compatible subset accepts text system, assistant and user messages, temperature 0–1, max_tokens 1–4096 and stream. Responses include one choice, usage and an X-Request-ID header. SSE sends buffered output in chunks with usage on the last chunk and a [DONE] terminator. Upstream inference completes before emission. No provider switch occurs mid-stream. Tools, images, structured output and other extra fields are rejected. Finish reason is normalized to stop. POST requires Content-Length up to 128 KiB.

| Method and path | Purpose |
|---|---|
| GET /v1/models | Configured model IDs |
| GET /api/providers, /api/stats | Health, incidents, usage, attempts, keys, policy and limits |
| POST /api/routing | Admin sets strategy, priority array and positive weights |
| POST /api/keys, DELETE /api/keys/{id} | Admin issues or revokes keys. Save the returned secret immediately |
| POST /api/budget | Admin sets daily, monthly, rpm, tpm and burst |
| DELETE /api/cache | Admin advances the tenant cache generation |
| POST /api/simulate, /api/direct | Demo admin failure injection and direct mock baseline |
| GET /health, /ready, /metrics | Public process, dependency and aggregate telemetry endpoints |

Errors include an error object. Invalid fields return 400, missing credentials 401, insufficient privileges 403, exhausted budget 402, throttling 429 with Retry-After and unavailable storage 503.

### Routing and providers

Only **demo** groups mock-alpha and mock-beta. Exact IDs select matching registered models. Give each model a unique ID unless the adapters intentionally serve the same model. Strategy overrides apply to one call. Priority uses the configured order. Cost minimizes estimated USD. Latency uses exponentially smoothed attempt times with a 100 ms cold start. Availability uses observed success fractions with an optimistic start. Weighted samples the first candidate. Preference accepts a provider name. Remaining candidates follow priority order.

Retries use bounded exponential jitter. The default permits one retry per adapter, four seconds per attempt and a twelve-second dispatch deadline. Storage and response transmission can extend wall time. Two transient failures open the circuit for five seconds. Retry-After can extend cooldown. Authentication and bad requests terminate immediately. Missing models skip to the next compatible candidate. Health is passive and process-local. A new worker has no samples.

- For Ollama, install and serve the selected model locally, e.g. `ollama pull llama3.2`. Set OLLAMA_URL=http://host.docker.internal:11434 for Docker or http://127.0.0.1:11434 for native Python. Ensure the container can reach the trusted host. Adjust TIMEOUT and DEADLINE for cold loads.
- Commercial adapters require DEMO=0, a fresh database, a random private ADMIN_KEY and OPENAI_API_KEY or ANTHROPIC_API_KEY. Use a separate Compose project with the demo stopped. Replace database and Grafana passwords. Select an accessible model using the matching _MODEL variable and verify _INPUT and _OUTPUT prices in USD per million tokens. Recreate the stack and switch keys in the UI. Requests can incur charges. Only mocked HTTP transports were tested for these adapters and Ollama.

### Accounting and security

Redis Lua debits team, user and key request and token buckets atomically. Users inherit the team rates with independent balances. Burst applies to request capacity. Token capacity equals TPM. The initial debit estimates UTF-8 bytes plus message overhead and maximum output. Reconciliation adjusts to observed attempts. A request larger than capacity requires smaller input or increased limits. Redis errors fail closed. The local fakeredis alternative is single-process.

A team row lock serializes budget reservations for every eligible attempt including retries. Settlement records usage and releases unused funds. Orphaned holds expire from admission calculations after 15 minutes. Missing usage on successful calls and uncertain commercial server failures uses conservative estimates. Mock token counts use words and simulated prices. Local usage defaults to zero cost. Totals can include all three sources. These are planning estimates, never verified invoices.

Generated keys use 256 random bits and SHA-256 digests. Regular keys see their own request history. Admin actions operate within the authenticated team. No cross-origin access is granted. Upstream URLs come from code or trusted deployment settings. Logs and SQL metadata omit prompts and answers. Only cache=true with temperature zero and positive CACHE_TTL stores completions in Redis. Avoid this for sensitive content. Cache identity includes team, user, request parameters and ordered candidates. Hits reuse a past answer even if model behavior has changed. Invalidated entries expire by TTL.

## Native development and verification

Windows PowerShell from the repository root

~~~powershell
py -3.12 -m venv .venv
.venv/Scripts/python -m pip install -r backend/requirements.txt
Set-Location backend
../.venv/Scripts/alembic upgrade head
../.venv/Scripts/python -m uvicorn main:app --no-access-log
~~~

Linux or macOS

~~~bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cd backend
alembic upgrade head
python -m uvicorn main:app --no-access-log
~~~

Native mode defaults to SQLite and fakeredis. Set environment variables in the shell for native overrides. In another terminal use Node 24 in frontend, run `npm ci` then `npm run dev` and open http://localhost:5173. Stop Compose first to free port 8000.

- From backend with the environment active run `ruff check .` and `python -m pytest -q`.
- With Compose running use `docker compose run --rm --no-deps -e LIVE_STORAGE=1 backend python -m pytest -q tests/test_storage.py -p no:cacheprovider` for isolated PostgreSQL schemas and shared Redis.
- From frontend run `npm run typecheck` and `npm run build`. With Chrome and both native servers running, `node smoke.mjs` exercises all eight pages and refreshes screenshots.

## Measurements and limitations

Locust recorded 1,013 timed mock requests at one and eight users on a Windows laptop. At eight users the uncached path reached 16.69 requests/s with 601.91 ms p95. A warmed cache reached 35.36 requests/s with 323.14 ms p95. All 59 outage requests succeeded. The limiter rejected 26 of 28 deliberate overload requests. See the [raw data](benchmarks/results/load.csv) for direct, overhead and percentile comparisons. These short runs measure the local gateway with simulated inference.

Before production use, add native upstream streaming, distributed breaker coordination, managed secret rotation, retention policies, TLS and private telemetry access. Profile database contention under longer load and test live provider compatibility with authorized accounts.

MIT license for original code. Dependencies retain their respective licenses.
