"""Tenant-scoped gateway ledger. Times are ISO UTC and money is in USD."""

import hashlib
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from redis import Redis
from sqlalchemy import case, create_engine, func, or_, select

from schema_v1 import (
    attempts,
    budgets,
    configs,
    health_events,
    members,
    meta,
    requests,
    teams,
    usage,
    users,
)
from schema_v1 import credentials as keys_table
from schema_v1 import reservations as ledger

engine = create_engine(
    os.getenv("DATABASE_URL", "sqlite:///relay.db"),
    pool_pre_ping=True,
    hide_parameters=True,
)
if url := os.getenv("REDIS_URL"):
    redis = Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)
else:
    import fakeredis

    redis = fakeredis.FakeRedis()


def now():
    return datetime.now(UTC).isoformat()


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def ping():
    with engine.connect() as c:
        c.execute(select(1))
    return redis.ping()


def init():
    meta.create_all(engine)
    key = os.getenv("ADMIN_KEY") or (
        "relay-demo-admin" if os.getenv("DEMO", "1") == "1" else None
    )
    demo = os.getenv("DEMO", "1") == "1"
    if not key or (not demo and key == "relay-demo-admin"):
        raise RuntimeError("Set ADMIN_KEY for first launch")
    with engine.begin() as c:
        if not demo and c.scalar(
            select(keys_table.c.id).where(
                keys_table.c.digest == digest("relay-demo-admin")
            )
        ):
            raise RuntimeError("Use a fresh database outside the demo environment")
        if not c.scalar(select(teams.c.id)):
            seed(c, "Demo", key)


def seed(c, name, key):
    team = c.execute(teams.insert().values(name=name)).inserted_primary_key[0]
    limits = {"rpm": 6000, "tpm": 3000000, "burst": 300}
    c.execute(budgets.insert().values(team=team, daily=10, monthly=100, **limits))
    c.execute(configs.insert().values(team=team, data={}))
    issue(c, team, "Owner", key, True, **limits)


def issue(c, team, name, raw, admin, rpm, tpm, burst):
    user = c.scalar(
        select(users.c.id)
        .join(members)
        .where(members.c.team == team, users.c.name == name)
    )
    if user is None:
        user = c.execute(users.insert().values(name=name)).inserted_primary_key[0]
        c.execute(members.insert().values(user=user, team=team))
    c.execute(
        keys_table.insert().values(
            team=team,
            user=user,
            digest=digest(raw),
            prefix=raw[:10] if raw.startswith("rl_") and len(raw) > 30 else "bootstrap",
            admin=admin,
            created=now(),
            revoked=False,
            rpm=rpm,
            tpm=tpm,
            burst=burst,
        )
    )


def admin_only(a):
    if not a["admin"]:
        raise PermissionError()


def create(actor, user, admin, rpm, tpm, burst):
    admin_only(actor)
    raw = "rl_" + secrets.token_urlsafe(32)
    with engine.begin() as c:
        lock(c, actor)
        issue(c, actor["team"], user, raw, admin, rpm, tpm, burst)
    return raw


def revoke(actor, id):
    admin_only(actor)
    with engine.begin() as c:
        c.execute(
            keys_table.update()
            .where(keys_table.c.team == actor["team"], keys_table.c.id == id)
            .values(revoked=True)
        )


def auth(raw):
    with engine.begin() as c:
        row = (
            c.execute(
                keys_table.update()
                .where(
                    keys_table.c.digest == digest(raw), keys_table.c.revoked.is_(False)
                )
                .values(last_used=now())
                .returning(*[v for v in keys_table.c if v.name != "digest"])
            )
            .mappings()
            .first()
        )
        return dict(row) if row else None


def keys(actor):
    q = (
        select(
            *[v for v in keys_table.c if v.name not in ("digest", "user")],
            users.c.name.label("user"),
        )
        .join(users, keys_table.c.user == users.c.id)
        .where(keys_table.c.team == actor["team"])
    )
    if not actor["admin"]:
        q = q.where(keys_table.c.user == actor["user"])
    with engine.connect() as c:
        return [
            dict(r) for r in c.execute(q.order_by(keys_table.c.id.desc())).mappings()
        ]


def configure(actor, daily, monthly, rpm, tpm, burst):
    admin_only(actor)
    with engine.begin() as c:
        c.execute(
            budgets.update()
            .where(budgets.c.team == actor["team"])
            .values(daily=daily, monthly=monthly, rpm=rpm, tpm=tpm, burst=burst)
        )


def lock(c, a):
    # Serialize admissions per tenant on Postgres and acquire SQLite's writer lock.
    c.execute(
        budgets.update().where(budgets.c.team == a["team"]).values(rpm=budgets.c.rpm)
    )


def policy(c, a):
    return dict(
        c.execute(select(budgets).where(budgets.c.team == a["team"])).mappings().one()
    )


def totals(c, a, t):
    p = policy(c, a)
    # Orphaned holds expire after 15 min. Live holds span midnight.
    active = (ledger.c.settled.is_(False)) & (
        ledger.c.time >= (t - timedelta(minutes=15)).isoformat()
    )

    def period(length):
        return or_(
            active,
            ledger.c.settled.is_(True) & (ledger.c.time >= t.isoformat()[:length]),
        )

    day, month = c.execute(
        select(
            func.sum(case((period(10), ledger.c.amount), else_=0)),
            func.sum(ledger.c.amount),
        ).where(ledger.c.team == a["team"], period(7))
    ).one()
    return dict(p, day_used=day or 0, month_used=month or 0)


def budget(actor):
    with engine.connect() as c:
        return {
            k: float(v) if isinstance(v, Decimal) else v
            for k, v in totals(c, actor, datetime.now(UTC)).items()
        }


def reserve(actor, rid, usd):
    with engine.begin() as c:
        lock(c, actor)
        t = datetime.now(UTC)
        b = totals(c, actor, t)
        if any(
            b[k] + Decimal(str(usd)) > b[cap] or b[k] >= b[cap]
            for k, cap in [("day_used", "daily"), ("month_used", "monthly")]
        ):
            return False
        c.execute(
            ledger.insert().values(
                team=actor["team"],
                id=rid,
                time=t.isoformat(),
                amount=usd,
                settled=False,
            )
        )
        return True


def finish(actor, event):
    team = actor["team"]
    rid = event["id"]
    with engine.begin() as c:
        c.execute(
            ledger.update()
            .where(ledger.c.id == rid, ledger.c.team == team)
            .values(amount=event["cost"], settled=True, time=now())
        )
        data = event.copy()
        rows = data.pop("attempts", [])
        c.execute(
            requests.insert().values(
                id=rid, team=team, key_id=actor["id"], time=data["time"], details=data
            )
        )
        for row in rows:
            extra = row.copy()
            fields = {
                k: extra.pop(k, None) for k in ("provider", "model", "ms", "status")
            }
            stats = {k: extra.pop(k, None) for k in ("tokens", "cost", "source")}
            aid = c.execute(
                attempts.insert().values(request_id=rid, **fields, details=extra)
            ).inserted_primary_key[0]
            c.execute(usage.insert().values(attempt=aid, **stats))


def events(actor):
    q = select(requests.c.details).where(requests.c.team == actor["team"])
    if not actor["admin"]:
        q = q.where(requests.c.key_id == actor["id"])
    with engine.connect() as c:
        result = {
            r["id"]: dict(r, attempts=[])
            for r in c.scalars(q.order_by(requests.c.time.desc()).limit(1000))
        }
        if result:
            for r in c.execute(
                select(attempts, usage.c.tokens, usage.c.source, usage.c.cost)
                .join(usage)
                .where(attempts.c.request_id.in_(result))
                .order_by(attempts.c.id)
            ).mappings():
                result[r.request_id]["attempts"].append(
                    dict(
                        r.details,
                        provider=r.provider,
                        model=r.model,
                        status=r.status,
                        ms=r.ms,
                        tokens=r.tokens,
                        cost=float(r.cost or 0),
                        source=r.source,
                    )
                )
    return list(result.values())


def save_config(actor, data):
    admin_only(actor)
    with engine.begin() as c:
        c.execute(
            configs.update().where(configs.c.team == actor["team"]).values(data=data)
        )


def config(actor):
    with engine.connect() as c:
        return c.scalar(select(configs.c.data).where(configs.c.team == actor["team"]))


def health(actor, provider, state):
    with engine.begin() as c:
        c.execute(
            health_events.insert().values(
                team=actor["team"], provider=provider, state=state, time=now()
            )
        )


def incidents(actor):
    with engine.connect() as c:
        return [
            dict(r)
            for r in c.execute(
                select(health_events)
                .where(health_events.c.team == actor["team"])
                .order_by(health_events.c.id.desc())
                .limit(50)
            ).mappings()
        ]


# Check all six balances before committing any debit. Redis TIME avoids worker clock skew.
BUCKETS = """
local ts=redis.call('TIME')
local now=tonumber(ts[1])+tonumber(ts[2])/1000000
local wait=0
local values={}
for i,key in ipairs(KEYS) do
  local rate=tonumber(ARGV[i*3-2])/60
  local cap=tonumber(ARGV[i*3-1])
  local debit=tonumber(ARGV[i*3])
  local prev=redis.call('HMGET',key,'credit','time')
  local balance=math.min(cap,(tonumber(prev[1]) or cap)+math.max(0,now-(tonumber(prev[2]) or now))*rate)
  if ARGV[19]=='check' and balance<debit then
    wait=math.max(wait,math.ceil((debit-balance)/rate))
  end
  values[i]={math.min(cap,balance-debit),math.ceil((cap+math.abs(debit))/rate)+60}
end
if wait==0 then
  for i,key in ipairs(KEYS) do
    redis.call('HSET',key,'credit',values[i][1],'time',now)
    redis.call('EXPIRE',key,values[i][2])
  end
end
return wait
"""


def buckets(a, tokens, check):
    with engine.connect() as c:
        p = policy(c, a)
    names = []
    args = []
    for scope, identifier, limits in [
        ("team", a["team"], p),
        ("user", a["user"], p),
        ("key", a["id"], a),
    ]:
        prefix = f"relay:{{{a['team']}}}:{scope}:{identifier}"
        names.extend([prefix + ":rpm", prefix + ":tpm"])
        args.extend(
            [
                limits["rpm"],
                limits["burst"],
                int(check),
                limits["tpm"],
                limits["tpm"],
                tokens,
            ]
        )
    return redis.eval(
        BUCKETS, len(names), *names, *args, "check" if check else "adjust"
    )


def limit(actor, tokens):
    return buckets(actor, tokens, True)


def reconcile(actor, estimated, actual):
    if actual != estimated:
        buckets(actor, actual - estimated, False)


def generation(a):
    return f"relay:cache:{a['team']}"


def cache_key(a, key):
    prefix = generation(a)
    version = int(redis.get(prefix) or 0)
    return f"{prefix}:{version}:{a['user']}:{digest(key)}"


def cache_get(actor, key):
    value = redis.get(cache_key(actor, key))
    return json.loads(value) if value else None


def cache_set(actor, key, data, ttl):
    redis.set(cache_key(actor, key), json.dumps(data), ex=ttl)


def clear(actor):
    admin_only(actor)
    redis.incr(generation(actor))
