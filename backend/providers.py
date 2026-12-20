import asyncio
import math
import os
import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Message(Strict):
    role: Literal["user", "system", "assistant"]
    content: str = Field(min_length=1, max_length=60000)


Strategy = Literal[
    "priority", "cost", "latency", "availability", "weighted", "preference"
]


class Chat(Strict):
    model: str
    messages: list[Message] = Field(min_length=1, max_length=100)
    max_tokens: int = Field(default=256, ge=1, le=4096)
    temperature: float = Field(default=0, ge=0, le=1)
    stream: bool = False
    cache: bool = False
    strategy: Strategy | None = None
    provider: str | None = None

    @property
    def estimate(self):
        return sum(len(m.content.encode()) + 16 for m in self.messages) + 32


class Policy(Strict):
    strategy: Strategy = "priority"
    priority: list[str] = ["primary", "backup"]
    weights: dict[str, int] = Field(
        default_factory=lambda: {"primary": 80, "backup": 20}
    )


class Failure(Exception):
    def __init__(self, status, delay=0, usage=None):
        self.status = status
        self.delay = delay
        self.usage = usage


def retry_after(value):
    try:
        return max(0, float(value))
    except ValueError:
        try:
            return max(
                0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            )
        except (ValueError, TypeError, OverflowError):
            return 0


@dataclass
class Adapter:
    name: str
    model: str
    source: str
    input_rate: float
    output_rate: float

    def price(self, i, o):
        return (i * self.input_rate + o * self.output_rate) / 1e6

    async def call(self, client, q, mode):
        if self.source == "simulated":
            await asyncio.sleep(
                {"timeout": 120, "slow": 1.5}.get(
                    mode, 0.035 if self.name == "primary" else 0.065
                )
            )
            if mode != "ok" and mode != "slow":
                raise Failure(
                    {"429": 429, "500": 500}.get(mode, 503), 1 if mode == "429" else 0
                )
            words = (
                "Relay demo via " + self.name + ". Received: " + q.messages[-1].content
            ).split()
            return " ".join(words[: q.max_tokens]), (
                sum(len(m.content.split()) for m in q.messages),
                min(len(words), q.max_tokens),
            )
        body = q.model_dump(include={"messages", "temperature", "max_tokens"})
        body["model"] = self.model
        headers = {}
        if self.name == "anthropic":
            url = "https://api.anthropic.com/v1/messages"
            headers = {
                "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                "anthropic-version": "2023-06-01",
            }
            system = "\n".join(m.content for m in q.messages if m.role == "system")
            if system:
                body["system"] = system
            body["messages"] = [m for m in body["messages"] if m["role"] != "system"]
        elif self.name == "ollama":
            url = os.environ["OLLAMA_URL"].rstrip("/") + "/api/chat"
            body.update(
                stream=False,
                options={
                    "temperature": body.pop("temperature"),
                    "num_predict": body.pop("max_tokens"),
                },
            )
        else:
            url = "https://api.openai.com/v1/chat/completions"
            headers = {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]}
        try:
            r = await client.post(url, json=body, headers=headers)
        except httpx.TimeoutException:
            raise Failure(504)
        except httpx.HTTPError:
            raise Failure(502)
        try:
            d = r.json()
        except ValueError:
            d = {}
        if not isinstance(d, dict):
            d = {}
        u = d.get("usage") or {}
        usage = None
        if self.name == "ollama":
            pair = d.get("prompt_eval_count"), d.get("eval_count")
        elif self.name == "anthropic":
            pair = u.get("input_tokens"), u.get("output_tokens")
        else:
            pair = u.get("prompt_tokens"), u.get("completion_tokens")
        if all(isinstance(x, int) and x >= 0 for x in pair):
            usage = pair
        if not r.is_success:
            raise Failure(
                r.status_code, retry_after(r.headers.get("Retry-After", "0")), usage
            )
        try:
            if self.name == "ollama":
                answer = d["message"]["content"]
            elif self.name == "anthropic":
                answer = d["content"][0]["text"]
            else:
                answer = d["choices"][0]["message"]["content"]
            if not isinstance(answer, str):
                raise ValueError
            return answer, usage
        except (ValueError, KeyError, TypeError, IndexError):
            raise Failure(502, usage=usage)


def registry():
    result = {}
    for name, model, source, i, o in [
        ("primary", "mock-alpha", "simulated", 2, 4),
        ("backup", "mock-beta", "simulated", 1, 2),
        ("ollama", "llama3.2", "local", 0, 0),
        ("openai", "gpt-4o-mini", "commercial", 0.15, 0.6),
        ("anthropic", "claude-sonnet-4-5", "commercial", 3, 15),
    ]:
        prefix = name.upper()
        if source == "commercial" and (
            os.getenv("DEMO", "1") == "1" or not os.getenv(prefix + "_API_KEY")
        ):
            continue
        if name == "ollama" and not os.getenv("OLLAMA_URL"):
            continue
        result[name] = Adapter(
            name,
            os.getenv(prefix + "_MODEL", model),
            source,
            float(os.getenv(prefix + "_INPUT", i)),
            float(os.getenv(prefix + "_OUTPUT", o)),
        )
        rates = result[name].input_rate, result[name].output_rate
        if not all(math.isfinite(rate) and rate >= 0 for rate in rates):
            raise ValueError("Prices must be finite and nonnegative")
        if result[name].model == "demo":
            raise ValueError("The demo alias is reserved for simulations")
    return result


@dataclass
class Circuit:
    state: str = "closed"
    failures: int = 0
    until: float = 0
    successes: int = 0
    count: int = 0
    ms: float = 0
    probing: bool = False

    @property
    def availability(self):
        return round(100 * self.successes / self.count, 2) if self.count else 100

    def enter(self):
        if self.probing or self.until > time.monotonic():
            return False
        if self.state == "open":
            self.state = "half-open"
            self.probing = True
        return True

    def record(self, status, ms, delay=0):
        self.probing = False
        self.count += 1
        self.ms = round(self.ms * 0.8 + ms * 0.2 if self.ms else ms, 2)
        if status == 200:
            self.successes += 1
        if status in (404, 408, 429) or status >= 500:
            self.failures += 1
            if (
                self.state != "closed"
                or self.failures >= int(os.getenv("FAILURES", 2))
                or delay
            ):
                self.state = "open"
                self.until = time.monotonic() + max(
                    delay, float(os.getenv("COOLDOWN", 5))
                )
        else:
            self.failures = 0
            self.state = "closed"


def route(q, pool, policy, circuits):
    names = [
        n
        for n in policy.priority
        if n in pool
        and (
            q.model == "demo" and n in ("primary", "backup") or pool[n].model == q.model
        )
    ]
    strategy = q.strategy or policy.strategy
    if strategy == "preference" and q.provider is not None and q.provider not in names:
        return [], strategy
    if not names:
        return [], strategy
    score = {
        "cost": lambda n: pool[n].price(q.estimate, q.max_tokens),
        "latency": lambda n: circuits[n].ms or 100,
        "availability": lambda n: -circuits[n].availability,
        "preference": lambda n: n != q.provider,
    }
    if strategy == "weighted":
        first = random.choices(names, [policy.weights.get(n, 1) for n in names])[0]
    elif strategy in score:
        first = min(names, key=score[strategy])
    else:
        first = names[0]
    return [first] + [n for n in names if n != first], strategy
