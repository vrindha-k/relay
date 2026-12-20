import os
import secrets
from concurrent.futures import ThreadPoolExecutor

import fakeredis
import pytest
from sqlalchemy import create_engine
from sqlalchemy.schema import CreateSchema, DropSchema

import store as s


@pytest.fixture
def actor(tmp_path, monkeypatch):
    live = os.getenv("LIVE_STORAGE") == "1"
    if live:
        admin = s.engine
        schema = "test_" + secrets.token_hex(8)
        with admin.begin() as c:
            c.execute(CreateSchema(schema))
        engine = create_engine(
            os.environ["DATABASE_URL"],
            connect_args={"options": f"-csearch_path={schema}"},
        )
        s.meta.create_all(engine)
        namespace = secrets.randbelow(1000000000) + 1000000000
        with engine.begin() as c:
            c.exec_driver_sql(f"ALTER SEQUENCE teams_id_seq RESTART WITH {namespace}")
    else:
        engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
        monkeypatch.setattr(s, "redis", fakeredis.FakeRedis())
    monkeypatch.setattr(s, "engine", engine)
    monkeypatch.setenv("ADMIN_KEY", "test-bootstrap")
    s.init()
    yield s.auth("test-bootstrap")
    engine.dispose()
    if live:
        with admin.begin() as c:
            c.execute(DropSchema(schema, cascade=True))
        s.redis.delete(f"relay:cache:{namespace}")


def test_rate_concurrent(actor):
    s.configure(actor, 10, 10, 1, 100, 4)
    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(lambda _: s.limit(actor, 10), range(20))).count(0) == 4


def test_tokens(actor):
    s.configure(actor, 10, 10, 60, 100, 10)
    assert s.limit(actor, 100) == 0
    assert s.limit(actor, 50) > 0
    s.reconcile(actor, 100, 40)
    assert s.limit(actor, 50) == 0


def test_concurrent_spend(actor):
    s.configure(actor, 1, 10, 100, 100, 10)
    with ThreadPoolExecutor(8) as pool:
        accepted = list(pool.map(lambda i: s.reserve(actor, str(i), 0.25), range(16)))
    assert sum(accepted) == 4
    rid = str(accepted.index(True))
    s.finish(
        actor,
        {
            "id": rid,
            "time": s.now(),
            "cost": 0.10,
            "attempts": [
                {
                    "provider": "mock",
                    "model": "local",
                    "tokens": 20,
                    "source": "mock",
                    "cost": 0.1,
                    "status": 200,
                    "ms": 21,
                }
            ],
        },
    )
    assert s.budget(actor)["day_used"] == 0.85
    assert s.events(actor)[0]["attempts"][0]["tokens"] == 20
    assert s.reserve(actor, "extra", 0.15)


def test_isolation(actor):
    with s.engine.begin() as c:
        s.seed(c, "Other", "second-bootstrap")
    other = s.auth("second-bootstrap")
    s.cache_set(actor, "key", {"answer": 1}, 60)
    assert s.cache_get(other, "key") is None
    assert s.cache_get(actor, "key") == {"answer": 1}
    s.clear(actor)
    assert s.cache_get(actor, "key") is None
    raw = s.create(actor, "Reader", False, 50, 100, 5)
    reader = s.auth(raw)
    with pytest.raises(PermissionError):
        s.revoke(reader, actor["id"])
    s.revoke(other, reader["id"])
    assert s.auth(raw)
    assert raw not in str(s.keys(actor))
    s.revoke(actor, reader["id"])
    assert s.auth(raw) is None
    assert len(s.keys(other)) == 1


def test_demo_key_cannot_survive_production_switch(actor, monkeypatch):
    with s.engine.begin() as c:
        s.seed(c, "Demo2", "relay-demo-admin")
    monkeypatch.setenv("DEMO", "0")
    with pytest.raises(RuntimeError, match="fresh database"):
        s.init()
