# Relay architecture and engineering decisions

## System boundaries

~~~mermaid
flowchart LR
  Client -->|Bearer token| Gateway[FastAPI gateway]
  Browser --> UI[React via nginx]
  UI -->|Same-origin proxy| Gateway
  Gateway -->|SQLAlchemy| PG[(PostgreSQL)]
  Gateway -->|Buckets and cache| Redis[(Redis)]
  Gateway --> Mock[In-process mock adapters]
  Gateway -->|Optional HTTPX| External[Ollama / OpenAI / Anthropic]
  Prometheus -->|Scrape /metrics| Gateway
  Grafana -->|PromQL| Prometheus
~~~

The UI reads tenant-scoped application data. Grafana queries aggregate service metrics. Keep the latter on an operator network. Provider calls use async I/O and the gateway offloads synchronous ledger work to threads. Local development can replace PostgreSQL and Redis with SQLite and process-local fakeredis. Only shared Redis coordinates rate limits across workers.

## Request lifecycle

~~~mermaid
flowchart TD
  A[Authenticate and validate] --> B[Match models and rank candidates]
  B --> C{Atomic bucket debit}
  C -->|Denied| D[429]
  C -->|Allowed| E{Eligible cache hit?}
  E -->|Yes| F[Reuse completion]
  E -->|No| G{Reserve spend}
  G -->|Denied| H[402]
  G -->|Allowed| I[Bounded provider dispatch]
  D & F & H & I --> J[Record request and settle any hold]
  J --> K[Reconcile admitted token debits]
  K --> L[Return JSON, SSE or error]
~~~

* A Lua script uses Redis time and checks six balances before debiting any. Team and user buckets share configured limits but have independent balances. Key limits are separate. Burst controls request capacity and TPM controls token capacity. Extra consumption can drive a balance negative until refill. Estimates larger than capacity require a smaller request or higher limits.
* A write to the team budget row serializes admission. The transaction sums UTC daily and monthly spend plus active holds and reserves enough for every candidate and retry at estimated input and maximum output. This can reject calls that would have fit on the first attempt. Settlement replaces the hold with estimated spend across actual attempts. Live holds cross UTC boundaries. Orphans stop counting after 15 minutes. Keep deadlines shorter than that window. Estimates can differ from billed usage.
* SQL settlement and Redis reconciliation are separate operations. A crash between them can leave a temporary token discrepancy. A cache hit still consumes one request. Cache entries contain response text, so use opt-in caching only for nonsensitive content. A team generation increment invalidates lookups without scanning Redis. Old entries remain until expiry.
* Streaming emits SSE from a buffered completion. This permits failover before the first byte and avoids joining responses from different providers. It does not improve time to first token. Gateway latency measurements exclude final settlement and client delivery.

## Failover under the default priority policy

~~~mermaid
sequenceDiagram
  participant C as Client
  participant G as Gateway
  participant P as Primary
  participant B as Backup
  C->>G: demo, uncached
  G->>P: Attempt
  P-->>G: 500
  G->>G: Jittered backoff
  G->>P: Retry
  P-->>G: 500
  G->>G: Open primary circuit
  G->>B: Same alias
  B-->>G: Completion
  G-->>C: 200
  C->>G: During cooldown
  G->>B: Skip primary
  B-->>G: Completion
  G-->>C: 200
  C->>G: After cooldown and recovery
  G->>P: Half-open probe
  P-->>G: Completion
  G->>G: Close primary circuit
  G-->>C: 200
~~~

The demo alias admits both mocks. Other requests require exact model matches. Cost, weighted choice, provider preference, latency and availability determine the first choice. Remaining candidates retain policy order. New providers start with a 100 ms routing estimate and 100% assumed availability. Each observation contributes 20% to the latency moving average after the first sample. Availability uses cumulative successes divided by attempts.

Circuit state and observations are per team and process. They reset on restart. SQL retains transition history. Recovery is demand-driven, so an idle provider can remain open beyond cooldown. A 404 skips retry on that provider. Authentication and validation errors terminate dispatch. Provider backoff and timeouts share a monotonic dispatch deadline.

## Relational model

~~~mermaid
erDiagram
  TEAMS ||--o{ MEMBERSHIPS : contains
  USERS ||--o{ MEMBERSHIPS : joins
  MEMBERSHIPS ||--o{ API_KEYS : owns
  TEAMS ||--|| BUDGETS : limits
  TEAMS ||--|| PROVIDER_CONFIGS : routes
  TEAMS ||--o{ HEALTH_EVENTS : observes
  TEAMS ||--o{ RESERVATIONS : holds
  TEAMS ||--o{ REQUESTS : records
  API_KEYS ||--o{ REQUESTS : authenticates
  REQUESTS ||--o{ ATTEMPTS : dispatches
  ATTEMPTS ||--|| USAGE_RECORDS : measures
~~~

Reservations and requests correlate by request ID. Either can exist alone because admission precedes completion and denied requests have no hold. The composite membership foreign key binds each credential to a team and user. Generated keys use 32 random bytes, with a SHA-256 digest and display prefix retained. Bootstrap credentials are seeded once. Use a fresh database when moving from public demo credentials to a private installation.

The request metadata JSON holds routing and summary fields. Attempts and token accounting are separate rows. The dashboard reads up to 1,000 recent requests, while budget enforcement queries the complete applicable ledger. No retention job is included.
