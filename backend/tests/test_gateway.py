import json
import logging

import fakeredis
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

import main
import store
from providers import Chat, Failure, registry, retry_after

URL = "/v1/chat/completions"
Q = dict(model="demo", messages=[dict(role="user", content="private phrase")])
AUTH = {"Authorization": "Bearer test-admin"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'gateway.db'}")
    monkeypatch.setattr(store, "engine", engine)
    monkeypatch.setattr(store, "redis", fakeredis.FakeRedis())
    monkeypatch.setenv("ADMIN_KEY", "test-admin")
    monkeypatch.setenv("COOLDOWN", "5")
    main.states.clear()
    main.modes.clear()
    with TestClient(main.app, headers=AUTH) as c:
        yield c
    engine.dispose()


def stats(c):
    return c.get("/api/stats").json()


def simulate(c, mode):
    assert c.post("/api/simulate", json=dict(provider="primary", mode=mode)).is_success


def test_recovery(client):
    simulate(client, "outage")
    assert client.post(URL, json=Q).json()["model"] == "mock-beta"
    log = stats(client)["events"][0]
    assert log["fallback"] and log["retries"] == 1
    assert [a["status"] for a in log["attempts"]] == [503, 503, 200]
    simulate(client, "ok")
    assert client.post(URL, json=Q).json()["model"] == "mock-beta"
    main.states[1]["primary"].until = 0
    assert client.post(URL, json=Q).json()["model"] == "mock-alpha"
    assert [e["state"] for e in stats(client)["incidents"]] == [
        "closed",
        "half-open",
        "open",
    ]


@pytest.mark.parametrize(
    "strategy,expected",
    [
        ("cost", "mock-beta"),
        ("priority", "mock-alpha"),
        ("latency", "mock-beta"),
        ("availability", "mock-beta"),
        ("preference", "mock-beta"),
    ],
)
def test_route(client, strategy, expected):
    c = main.states[1]["primary"]
    c.ms = 200
    c.count = 1
    assert (
        client.post(URL, json=dict(Q, strategy=strategy, provider="backup")).json()[
            "model"
        ]
        == expected
    )


def test_weighted(client, monkeypatch):
    monkeypatch.setattr(
        "providers.random.choices", lambda names, weights: [names[weights.index(20)]]
    )
    assert (
        client.post(URL, json=dict(Q, strategy="weighted")).json()["model"]
        == "mock-beta"
    )


def test_cache(client):
    q = dict(Q, cache=True)
    a, b = [client.post(URL, json=q).json() for i in range(2)]
    assert a["id"] != b["id"]
    assert stats(client)["events"][0]["cache"] == "hit"
    client.delete("/api/cache")
    client.post(URL, json=q)
    assert stats(client)["events"][0]["cache"] == "miss"
    client.post(URL, json=dict(q, temperature=1))
    assert stats(client)["events"][0]["cache"] == "off"


def test_stream_and_redaction(client, caplog):
    caplog.set_level(logging.INFO)
    r = client.post(URL, json=dict(Q, stream=True))
    assert r.text.endswith("data: [DONE]\n\n")
    assert json.loads(r.text.splitlines()[0][6:])["id"] == r.headers["x-request-id"]
    for secret in ["test-admin", "private phrase"]:
        assert secret not in caplog.text + json.dumps(stats(client))


def test_credentials(client):
    assert (
        client.post(
            URL, json=Q, headers={"Authorization": "Bearer invalid"}
        ).status_code
        == 401
    )
    body = dict(user="user", admin=False, rpm=1, tpm=1000, burst=1)
    raw = client.post("/api/keys", json=body).json()["key"]
    h = {"Authorization": "Bearer " + raw}
    assert client.post("/api/keys", json=body, headers=h).status_code == 403
    assert client.post(URL, json=Q, headers=h).is_success
    r = client.post(URL, json=Q, headers=h)
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    client.delete("/api/keys/2")
    assert client.post(URL, json=Q, headers=h).status_code == 401


def test_errors(client):
    for q in [
        dict(Q, model="unknown"),
        dict(Q, messages=[]),
        dict(Q, max_tokens=0),
        dict(Q, tools=[]),
    ]:
        r = client.post(URL, json=q)
        assert r.status_code == 400 and "error" in r.json()
    assert client.post(URL, json=dict(Q, pad="a" * 140000)).status_code == 413
    client.post(
        "/api/budget", json=dict(daily=0, monthly=10, rpm=100, tpm=1000, burst=10)
    )
    assert client.post(URL, json=Q).status_code == 402


@pytest.mark.parametrize("status", [400, 401, 403])
def test_no_retry(client, monkeypatch, status):
    async def fail(*args):
        raise Failure(status)

    monkeypatch.setattr(main.pool["primary"], "call", fail)
    assert client.post(URL, json=Q).status_code == status
    assert len(stats(client)["events"][0]["attempts"]) == 1


def test_timeout(client, monkeypatch):
    monkeypatch.setenv("TIMEOUT", "0.01")
    simulate(client, "timeout")
    assert client.post(URL, json=dict(Q, model="mock-alpha")).status_code == 504
    assert retry_after("7") == 7


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,response",
    [
        ("ollama", dict(message=dict(content="ok"), prompt_eval_count=1, eval_count=2)),
        (
            "anthropic",
            dict(
                content=[dict(text="ok")], usage=dict(input_tokens=1, output_tokens=2)
            ),
        ),
        (
            "openai",
            dict(
                choices=[dict(message=dict(content="ok"))],
                usage=dict(prompt_tokens=1, completion_tokens=2),
            ),
        ),
    ],
)
async def test_adapter(monkeypatch, name, response):
    monkeypatch.setenv("OLLAMA_URL", "http://localhost:11434")
    monkeypatch.setenv("DEMO", "0")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake")
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    p = registry()[name]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=response))
    ) as c:
        assert await p.call(c, Chat(**Q), "ok") == ("ok", (1, 2))
