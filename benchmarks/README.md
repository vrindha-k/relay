# Local benchmark

Use a fresh disposable project with default demo settings. The runner edits the budget, issues two keys, changes mock availability and overwrites the CSV. The cleanup command deletes only this project's test volume. Use Python 3.12 with backend/requirements.txt installed.

```powershell
$env:API_PORT = '8011'
docker compose -p relaybench up --build --wait -d backend
.venv/Scripts/python benchmarks/run.py
docker compose -p relaybench down -v
Remove-Item Env:API_PORT
```

In Bash use `export API_PORT=8011`, `.venv/bin/python` and `unset API_PORT`.

## Measurement conditions

Windows, Core i7-1255U (12 logical processors), 16 GB RAM. Docker Desktop ran a single Uvicorn process with PostgreSQL 17 and Redis 7.4. Locust ran on the host in closed loop without think time. The machine also ran development tools and other containers. This single short run characterizes the mock path on a shared laptop. It cannot predict production capacity or LLM performance.

[Recorded CSV](results/load.csv) contains 1,013 timed requests. Each baseline ran for five seconds plus drain, the outage for three and the limit test for one. All cases used a fixed prompt and 20-token cap. The direct endpoint includes HTTP and authentication, then calls the 35 ms primary mock. Normal adds admission, routing and persistence. Cached repeats one previously warmed request. Outage forces primary failure with a 65 ms backup. The limiter allows one request per minute with a two-request burst. All 26 errors were expected 429 responses in this last case.

| 8 concurrent users | requests | req/s | p50 ms | p95 ms | p99 ms |
|---|---:|---:|---:|---:|---:|
|Direct|345|68.14|114.40|162.37|177.25|
|Normal|87|16.69|474.24|601.91|615.18|
|Cached|182|35.36|214.96|323.14|349.20|
|Outage|59|17.89|429.20|578.33|623.55|

Client percentiles interpolate recorded durations. Overhead is the mean from the gateway histogram excluding provider calls and final ledger/reconciliation work. Direct requests bypass that metric. The primary responded [2.328 seconds after restoration](results/recovery.txt), including polling and residual cooldown. The five-second cooldown started during the outage. Recovery probes and cache priming are outside timed counts.
