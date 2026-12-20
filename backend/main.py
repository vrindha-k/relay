import asyncio
import json
import logging
import os
import random
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.security import HTTPBearer
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from pydantic import Field
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

import store
from providers import Chat, Circuit, Failure, Policy, Strict, registry, route

demo = os.getenv("DEMO", "1") == "1"
pool = registry()
states = defaultdict(lambda: defaultdict(Circuit))
modes = defaultdict(lambda: "ok")
tracing = TracerProvider()
if os.getenv("TRACE_CONSOLE") == "1":
    tracing.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
tracer = tracing.get_tracer("relay")
calls = Counter("relay_requests", "Completion results", ["status", "cache"])
latency = Histogram("relay_latency_seconds", "Completion time")
overhead = Histogram("relay_overhead_seconds", "Non-provider time")
duration = Histogram("relay_provider_seconds", "Upstream time", ["provider", "status"])
retries = Counter("relay_retries", "Additional calls to same upstream")
fallbacks = Counter("relay_failovers", "Fallback requests")
tokens = Counter("relay_tokens", "Attempt tokens", ["provider"])
cost = Counter("relay_cost_usd", "Modeled USD", ["provider"])
breaker = Gauge("relay_breaker", "Last observed state", ["provider"])
rejected = Counter("relay_rejections", "Denied", ["kind"])
run = asyncio.to_thread


@asynccontextmanager
async def lifespan(app):
    store.init()
    async with httpx.AsyncClient(trust_env=False, timeout=None) as client:
        app.state.client = client
        yield


app = FastAPI(title="Relay Gateway", lifespan=lifespan)


def error(status, msg, headers=None):
    return JSONResponse(
        {"error": {"message": msg, "type": "gateway_error", "code": status}},
        status,
        headers,
    )


@app.middleware("http")
async def boundary(request: Request, call_next):
    rid = "chatcmpl-" + uuid.uuid4().hex
    request.state.rid = rid
    if request.method in ("POST", "PUT", "PATCH"):
        size = request.headers.get("content-length", "")
        if not size.isdecimal() or len(size) > 8 or int(size) > 131072:
            return error(
                413, "Body must specify length up to 128 KiB", {"x-request-id": rid}
            )
    try:
        r = await call_next(request)
    except (RedisError, SQLAlchemyError):
        r = error(503, "Storage unavailable")
    except Exception:
        r = error(500, "Internal gateway error")
    r.headers["x-request-id"] = rid
    r.headers["Cache-Control"] = "no-store"
    return r


@app.exception_handler(RequestValidationError)
async def validation(request, exc):
    return error(400, "Invalid request fields")


@app.exception_handler(HTTPException)
async def denied(request, exc):
    return error(exc.status_code, exc.detail, exc.headers)


def actor(credentials=Depends(HTTPBearer(auto_error=False))):
    a = store.auth(credentials.credentials) if credentials else None
    if not a:
        raise HTTPException(401, "Invalid API key")
    return a


def admin(a=Depends(actor)):
    if not a["admin"]:
        raise HTTPException(403, "Admin required")
    return a


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/ready")
def ready():
    return {"ok": bool(store.ping())}


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/v1/models")
def models(a=Depends(actor)):
    return {
        "object": "list",
        "data": [
            dict(id=m, object="model", owned_by="relay", created=0)
            for m in ["demo"] + [p.model for p in pool.values()]
        ],
    }


def policy(a):
    p = Policy(**store.config(a))
    p.priority = [n for n in p.priority if n in pool]
    p.priority.extend(n for n in pool if n not in p.priority)
    return p


@app.get("/api/providers")
def providers(a=Depends(actor)):
    result = []
    for n, p in pool.items():
        c = states[a["team"]][n]
        result.append(
            dict(
                name=n,
                model=p.model,
                state=c.state,
                ms=c.ms,
                availability=c.availability,
                mode=modes[a["team"], n],
                samples=c.count,
                source=p.source,
                input=p.input_rate,
                output=p.output_rate,
            )
        )
    return result


@app.get("/api/stats")
def stats(a=Depends(actor)):
    return dict(
        team=a["team"],
        admin=a["admin"],
        demo=demo,
        providers=providers(a),
        events=store.events(a),
        keys=store.keys(a),
        budget=store.budget(a),
        routing=policy(a),
        incidents=store.incidents(a),
    )


class Limits(Strict):
    rpm: int = Field(gt=0, le=10**9)
    tpm: int = Field(gt=0, le=10**9)
    burst: int = Field(gt=0, le=10**9)


class Budget(Limits):
    daily: float = Field(ge=0, le=1e6)
    monthly: float = Field(ge=0, le=1e6)


class Key(Limits):
    user: str = Field(min_length=1, max_length=80)
    admin: bool = False


@app.post("/api/budget")
def budget(b: Budget, a=Depends(admin)):
    store.configure(a, **b.model_dump())


@app.post("/api/keys")
def issue(k: Key, a=Depends(admin)):
    return {"key": store.create(a, **k.model_dump())}


@app.delete("/api/keys/{id}")
def revoke(id: int, a=Depends(admin)):
    store.revoke(a, id)


@app.delete("/api/cache")
def invalidate(a=Depends(admin)):
    store.clear(a)


@app.post("/api/routing")
def routing(p: Policy, a=Depends(admin)):
    if (
        set(p.priority) != set(pool)
        or len(p.priority) != len(pool)
        or any(w <= 0 or w > 100000 for w in p.weights.values())
    ):
        raise HTTPException(400, "Order all providers once and use positive weights")
    store.save_config(a, p.model_dump())


class Simulation(Strict):
    provider: Literal["primary", "backup"]
    mode: Literal["ok", "slow", "429", "500", "timeout", "outage"]


@app.post("/api/simulate")
def simulate(s: Simulation, a=Depends(admin)):
    if not demo:
        raise HTTPException(403, "Demo disabled")
    modes[a["team"], s.provider] = s.mode


def completion(p, answer, usage, rid):
    i, o = usage
    return dict(
        id=rid,
        object="chat.completion",
        created=int(time.time()),
        model=p.model,
        choices=[
            dict(
                index=0,
                message=dict(role="assistant", content=answer),
                finish_reason="stop",
            )
        ],
        usage=dict(prompt_tokens=i, completion_tokens=o, total_tokens=i + o),
    )


@app.post("/api/direct")
async def direct(q: Chat, a=Depends(admin)):
    if not demo:
        raise HTTPException(403, "Demo disabled")
    p = pool["primary"]
    return completion(p, *await p.call(None, q, "ok"), "direct")


async def chunks(data):
    answer = data["choices"][0]["message"]["content"]
    base = {k: data[k] for k in ["id", "model", "created"]}
    for delta in (
        [{"role": "assistant"}]
        + [{"content": answer[i : i + 16]} for i in range(0, len(answer), 16)]
        + [{}]
    ):
        chunk = dict(
            base,
            object="chat.completion.chunk",
            choices=[
                dict(index=0, delta=delta, finish_reason=None if delta else "stop")
            ],
        )
        if not delta:
            chunk["usage"] = data["usage"]
        yield "data: " + json.dumps(chunk) + "\n\n"
        await asyncio.sleep(0)
    yield "data: [DONE]\n\n"


def output(q, data):
    return (
        StreamingResponse(chunks(data), media_type="text/event-stream")
        if q.stream
        else data
    )


async def dispatch(q, a, e, names, circuits, deadline, extra):
    for index, n in enumerate(names):
        p, c = pool[n], circuits[n]
        for attempt in range(extra + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                e.update(status=504)
                return
            if not c.enter():
                e["reason"] += f"; skipped {n} (open or probing)"
                break
            if c.probing:
                breaker.labels(n).set(1)
                try:
                    await run(store.health, a, n, "half-open")
                except BaseException:
                    c.probing = False
                    c.state = "open"
                    raise
            if attempt:
                retries.inc()
                e["retries"] += 1
            e.update(provider=n, model=p.model, fallback=index > 0)
            start = time.monotonic()
            usage = None
            delay = 0
            status = 200
            try:
                with tracer.start_as_current_span(
                    "provider",
                    record_exception=False,
                    set_status_on_exception=False,
                    attributes={"provider": n},
                ) as span:
                    answer, usage = await asyncio.wait_for(
                        p.call(app.state.client, q, modes[a["team"], n]),
                        min(remaining, float(os.getenv("TIMEOUT", 4))),
                    )
                    span.set_attribute("status", 200)
            except TimeoutError:
                status = 504
            except Failure as exc:
                status, delay, usage = exc.status, exc.delay, exc.usage
            finally:
                c.probing = False
            elapsed = time.monotonic() - start
            ms = round(elapsed * 1000, 2)
            old = c.state
            c.record(status, ms, delay)
            breaker.labels(n).set(2 if c.state == "open" else 0)
            if old != c.state:
                await run(store.health, a, n, c.state)
            reported = usage is not None
            i, o = usage or (
                (q.estimate, q.max_tokens)
                if status == 200 or p.source == "commercial" and status >= 500
                else (0, 0)
            )
            usd = p.price(i, o)
            duration.labels(n, status).observe(elapsed)
            tokens.labels(n).inc(i + o)
            cost.labels(n).inc(usd)
            e["tokens"] += i + o
            e["cost"] += usd
            e["attempts"].append(
                dict(
                    provider=n,
                    model=p.model,
                    status=status,
                    ms=ms,
                    tokens=i + o,
                    cost=usd,
                    source=p.source,
                    reported=reported,
                    input=i,
                    output=o,
                )
            )
            e["status"] = status
            if status == 200:
                e["reason"] += f"; selected {n}"
                return completion(p, answer, (i, o), e["id"])
            e["reason"] += f"; {n} HTTP {status}"
            if status < 500 and status not in (408, 429, 404):
                return
            if c.state == "open" or status == 404 or attempt == extra:
                break
            await asyncio.sleep(
                min(
                    max(0, deadline - time.monotonic()),
                    random.uniform(0.03, 0.08) * 2**attempt,
                )
            )


@app.post("/v1/chat/completions")
async def chat(q: Chat, request: Request, a=Depends(actor)):
    start = time.monotonic()
    deadline = start + float(os.getenv("DEADLINE", 12))
    extra = max(0, min(3, int(os.getenv("RETRIES", 1))))
    circuits = states[a["team"]]
    names, strategy = route(q, pool, await run(policy, a), circuits)
    if not names:
        raise HTTPException(400, "Unknown model or incompatible provider preference")
    estimates = {n: pool[n].price(q.estimate, q.max_tokens) for n in names}
    reason = (
        strategy
        + " • "
        + ", ".join(
            f"{n} ${v:.6f} / {circuits[n].ms} ms / {circuits[n].availability}%"
            for n, v in estimates.items()
        )
    )
    e = dict(
        id=request.state.rid,
        time=store.now(),
        strategy=strategy,
        provider="—",
        model=q.model,
        status=503,
        ms=0,
        tokens=0,
        cost=0,
        retries=0,
        fallback=False,
        cache="off",
        reason=reason,
        attempts=[],
    )
    estimate = q.estimate + q.max_tokens
    admitted = False
    with tracer.start_as_current_span(
        "completion",
        attributes={"request.id": e["id"]},
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            wait = await run(store.limit, a, estimate)
            if wait:
                rejected.labels("rate").inc()
                e.update(status=429, reason="Rate limit")
                return error(429, "Rate limit", {"Retry-After": str(wait)})
            admitted = True
            ttl = int(os.getenv("CACHE_TTL", 120))
            if q.cache and q.temperature == 0 and ttl > 0:
                key = json.dumps(
                    [
                        q.model_dump(exclude={"stream"}),
                        names,
                        [pool[n].model for n in names],
                    ],
                    sort_keys=True,
                )
                cached = await run(store.cache_get, a, key)
                if cached:
                    data = cached["data"]
                    data.update(id=e["id"], created=int(time.time()))
                    e.update(
                        cache="hit",
                        provider=cached["provider"],
                        model=data["model"],
                        status=200,
                        reason="Reused cached completion",
                    )
                    return output(q, data)
                e["cache"] = "miss"
            if not await run(
                store.reserve, a, e["id"], sum(estimates.values()) * (extra + 1)
            ):
                rejected.labels("budget").inc()
                e.update(status=402, reason="Budget exceeded")
                return error(402, "Budget exceeded")
            data = await dispatch(q, a, e, names, circuits, deadline, extra)
            if data:
                if e["cache"] == "miss":
                    await run(
                        store.cache_set,
                        a,
                        key,
                        dict(provider=e["provider"], data=data),
                        ttl,
                    )
                return output(q, data)
            return error(
                e["status"],
                "Provider request failed",
                {"Retry-After": "5"} if e["status"] == 429 else None,
            )
        finally:
            elapsed = time.monotonic() - start
            e["ms"] = round(elapsed * 1000, 2)
            span.set_attribute("status", e["status"])
            calls.labels(e["status"], e["cache"]).inc()
            latency.observe(elapsed)
            overhead.observe(
                max(0, elapsed - sum(x["ms"] for x in e["attempts"]) / 1000)
            )
            if e["fallback"]:
                fallbacks.inc()
            logging.getLogger("uvicorn.error").info(
                json.dumps({k: e[k] for k in ("id", "status", "ms", "provider")})
            )
            await run(store.finish, a, e)
            if admitted:
                await run(store.reconcile, a, estimate, e["tokens"])
