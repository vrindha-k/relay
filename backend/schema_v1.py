"""Immutable v1 schema shared by the first migration and repository."""

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    UniqueConstraint,
)
from sqlalchemy import Column as C

meta = MetaData()
money = Numeric(20, 9)


def table(name, *cols):
    return Table(name, meta, C("id", Integer, primary_key=True), *cols)


def team():
    return C("team", Integer, ForeignKey("teams.id"), nullable=False, index=True)


def limits():
    return [C(k, Integer, nullable=False) for k in ("rpm", "tpm", "burst")]


teams = table("teams", C("name", String, unique=True))
users = table("users", C("name", String, nullable=False))
members = table(
    "memberships",
    team(),
    C("user", Integer, ForeignKey("users.id")),
    UniqueConstraint("team", "user"),
)
credentials = table(
    "api_keys",
    team(),
    C("user", Integer),
    ForeignKeyConstraint(["team", "user"], ["memberships.team", "memberships.user"]),
    C("digest", String, unique=True, nullable=False),
    C("prefix", String),
    C("admin", Boolean),
    C("created", String),
    C("last_used", String),
    C("revoked", Boolean),
    *limits(),
)
budgets = table(
    "budgets",
    team(),
    UniqueConstraint("team"),
    C("daily", money),
    C("monthly", money),
    *limits(),
)
configs = table("provider_configs", team(), UniqueConstraint("team"), C("data", JSON))
health_events = table(
    "health_events",
    team(),
    C("time", String),
    C("provider", String),
    C("state", String),
)
reservations = Table(
    "reservations",
    meta,
    C("id", String, primary_key=True),
    team(),
    C("time", String),
    C("amount", money),
    C("settled", Boolean),
    Index("ledger_window", "team", "time"),
)
requests = Table(
    "requests",
    meta,
    C("id", String, primary_key=True),
    team(),
    C("key_id", Integer, ForeignKey("api_keys.id")),
    C("time", String),
    C("details", JSON),
    Index("recent_requests", "team", "time"),
)
attempts = table(
    "attempts",
    C("request_id", String, ForeignKey("requests.id"), index=True),
    C("provider", String, index=True),
    C("model", String),
    C("status", Integer),
    C("ms", Float),
    C("details", JSON),
)
usage = table(
    "usage_records",
    C("attempt", Integer, ForeignKey("attempts.id"), unique=True),
    C("tokens", Integer),
    C("cost", money),
    C("source", String),
)
