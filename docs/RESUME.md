# Relay | LLM gateway

A multi-tenant chat gateway with configurable model routing, per-attempt accounting and a live operations dashboard. Local simulations exercise provider failures without paid inference.

## AI engineering

- Implemented six routing strategies in FastAPI using model pricing, observed latency, availability, provider preference, weights and fallback priority.
- Built asynchronous provider adapters and a circuit breaker that served all 59 simulated outage requests successfully in an eight-user Locust run.
- Instrumented model calls with token estimates and per-attempt costs, exposing retries, latency and provider decisions through React and Prometheus.

## Software engineering

- Implemented atomic Redis Lua token buckets across team, user and API key scopes, verifying 26 expected rejections in a 28-request burst test.
- Built a PostgreSQL reservation ledger with SQLAlchemy and Alembic, verifying concurrent budget enforcement and reconciliation against live PostgreSQL and Redis.
- Benchmarked 1,013 local mock requests with Locust, measuring 35.36 requests/s with a warm cache versus 16.69 uncached at eight users.

## Verified stack

Python 3.12, FastAPI, Pydantic, AsyncIO, HTTPX, SQLAlchemy, Alembic, PostgreSQL, Redis, Docker Compose, Prometheus, Grafana, React, TypeScript, Vite, Tailwind CSS, Recharts, Lucide, pytest, pytest-asyncio, Ruff, Playwright and Locust. OpenTelemetry spans are instrumented. GitHub Actions is configured. Ollama, OpenAI and Anthropic adapters were tested with simulated HTTP responses.

[Measurement conditions and results](../benchmarks/README.md)
