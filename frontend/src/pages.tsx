import { useState } from "react";
import { api, Stats, strategies, Action, money } from "./api";
import { Logs, Metrics, Trend, Providers } from "./metrics";
import { Play } from "lucide-react";
function Playground({
  auth,
  data,
  refresh,
}: {
  auth: string;
  data: Stats;
  refresh: () => void;
}) {
  const [answer, out] = useState(""),
    [busy, loading] = useState(false),
    [id, setID] = useState(""),
    [strategy, set] = useState(data.routing.strategy);
  const event = data.events.find((e) => e.id === id);
  return (
    <div className="split">
      <section>
        <h2>Chat completion</h2>
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            loading(true);
            out("");
            setID("");
            const f = new FormData(e.currentTarget);
            try {
              const stream = f.has("stream");
              const r = await api(auth, "/v1/chat/completions", {
                model: f.get("model"),
                messages: [{ role: "user", content: f.get("prompt") }],
                strategy,
                provider: f.get("provider"),
                stream,
                cache: f.has("cache"),
              });
              setID(r.headers.get("x-request-id") || "");
              if (!stream) out((await r.json()).choices[0].message.content);
              else {
                const reader = r
                  .body!.pipeThrough(new TextDecoderStream())
                  .getReader();
                let partial = "";
                while (true) {
                  const { done, value } = await reader.read();
                  if (done) break;
                  const lines = (partial + value).split("\n");
                  partial = lines.pop()!;
                  for (const line of lines) {
                    if (!line.startsWith("data:") || line.includes("[DONE]"))
                      continue;
                    const chunk = JSON.parse(line.slice(5));
                    out(
                      (v) =>
                        v +
                        (chunk.error?.message ||
                          chunk.choices?.[0]?.delta?.content ||
                          ""),
                    );
                  }
                }
              }
            } catch (e) {
              out((v) => v + "\n" + String(e));
            } finally {
              loading(false);
              refresh();
            }
          }}
        >
          <label>
            Model
            <select name="model">
              {["demo", ...new Set(data.providers.map((p) => p.model))].map(
                (m) => (
                  <option key={m}>{m}</option>
                ),
              )}
            </select>
          </label>
          <label>
            Strategy
            <select value={strategy} onChange={(e) => set(e.target.value)}>
              {strategies.map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
          {strategy === "preference" && (
            <label>
              Provider
              <select name="provider">
                {data.providers.map((p) => (
                  <option key={p.name}>{p.name}</option>
                ))}
              </select>
            </label>
          )}
          <label className="w-full">
            Prompt
            <textarea
              required
              rows={7}
              name="prompt"
              defaultValue="Explain a circuit breaker in one sentence."
            />
          </label>
          <label>
            <input type="checkbox" name="stream" /> Stream
          </label>
          <label>
            <input type="checkbox" name="cache" /> Allow caching
          </label>
          <button className="primary" disabled={busy}>
            <Play size={14} />
            {busy ? "Running…" : "Send request"}
          </button>
        </form>
      </section>
      <section>
        <h2>Response</h2>
        <pre>
          {answer ||
            (busy
              ? "Waiting for provider…"
              : "Send a prompt to see the completion and routing decision.")}
        </pre>
        {event && (
          <>
            <article>
              {event.provider} · {event.ms.toFixed(1)} ms · {event.tokens}{" "}
              tokens · {event.fallback ? "Fallback" : "Direct"} · Cache{" "}
              {event.cache}
            </article>
            <pre>{event.reason}</pre>
          </>
        )}
      </section>
    </div>
  );
}
const fields = (values: Record<string, number>) =>
  Object.entries(values).map(([name, value]) => (
    <label key={name}>
      {name.toUpperCase()}
      <input
        required
        type="number"
        min={0}
        step={["daily", "monthly"].includes(name) ? "any" : 1}
        name={name}
        defaultValue={value}
      />
    </label>
  ));
const numbers = (f: FormData, keys: string[]) =>
  Object.fromEntries(keys.map((k) => [k, Number(f.get(k))]));
export function Page({
  data: d,
  action,
  auth,
  refresh,
  page,
}: {
  data: Stats;
  action: Action;
  auth: string;
  refresh: () => void;
  page: number;
}) {
  const r = d.events,
    b = d.budget,
    limits = { rpm: b.rpm, tpm: b.tpm, burst: b.burst },
    budget = { ...limits, daily: b.daily, monthly: b.monthly };
  const usage = (
    <section>
      <h2>
        Team budget · {d.team}
        <small>USD estimates</small>
      </h2>
      {(
        [
          ["Daily", b.day_used, b.daily],
          ["Monthly", b.month_used, b.monthly],
        ] as const
      ).map(([name, used, total]) => (
        <article key={name}>
          {name}
          <progress className="grow" max={total || 1} value={used} />
          {money(used)} / ${total}
          {used >= 0.8 * total && (
            <em>{used >= total ? "Limit reached" : "Above 80%"}</em>
          )}
        </article>
      ))}
    </section>
  );
  switch (page) {
    case 0:
      return (
        <>
          <Metrics rows={r} />
          <div className="split">
            <Trend rows={r} />
            <Providers data={d} />
          </div>
          <Logs rows={r} compact />
        </>
      );
    case 1:
      return (
        <>
          <Providers data={d} action={action} />
          <section>
            <h2>Circuit history</h2>
            {!d.incidents.length && (
              <article>No state transitions yet.</article>
            )}
            {d.incidents.slice(0, 8).map((i, n) => (
              <article key={n}>
                {new Date(i.time).toLocaleString()} · {i.provider} · {i.state}
              </article>
            ))}
          </section>
          <p>Recent incidents · failed attempts and fallback routes</p>
          <Logs
            rows={r.filter(
              (e) => e.fallback || e.attempts.some((a) => a.status >= 400),
            )}
          />
        </>
      );
    case 2:
      return <Logs rows={r} />;
    case 3:
      return (
        <>
          <Metrics rows={r} routing />
          <Providers data={d} />
          {d.admin && (
            <section>
              <h2>Demo routing policy</h2>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  const f = new FormData(e.currentTarget);
                  action("/api/routing", {
                    strategy: f.get("strategy"),
                    priority: String(f.get("order")).split(","),
                    weights: numbers(f, Object.keys(d.routing.weights)),
                  });
                }}
              >
                <label>
                  Strategy
                  <select name="strategy" defaultValue={d.routing.strategy}>
                    {strategies
                      .filter((s) => s !== "preference")
                      .map((s) => (
                        <option key={s}>{s}</option>
                      ))}
                  </select>
                </label>
                <label>
                  Priority
                  <select
                    name="order"
                    defaultValue={d.routing.priority.join(",")}
                  >
                    {d.routing.priority.map((name) => (
                      <option
                        key={name}
                        value={[
                          name,
                          ...d.routing.priority.filter((p) => p !== name),
                        ].join(",")}
                      >
                        {name} first
                      </option>
                    ))}
                  </select>
                </label>
                Weights {fields(d.routing.weights)}
                <button>Save policy</button>
              </form>
            </section>
          )}
          <Logs rows={r} />
        </>
      );
    case 4: {
      const attempts = r.flatMap((e) => e.attempts);
      return (
        <>
          {usage}
          <Trend rows={r} tokens />
          <section>
            <h2>Provider usage · {d.team}</h2>
            {Array.from(
              new Set(
                attempts.map(
                  (a) => a.provider + " / " + a.model + " · " + a.source,
                ),
              ),
            ).map((k) => {
              const batch = attempts.filter(
                (a) => a.provider + " / " + a.model + " · " + a.source === k,
              );
              return (
                <article key={k}>
                  <b className="grow">{k}</b>
                  {batch.reduce((n, a) => n + a.tokens, 0)} tokens{" "}
                  <span>{money(batch.reduce((n, a) => n + a.cost, 0))}</span>
                </article>
              );
            })}
            {!attempts.length && <article>No attempts yet.</article>}
          </section>
          <p>
            Estimated costs include simulated usage. These figures are not
            invoices.
          </p>
        </>
      );
    }
    case 5:
      return (
        <>
          {d.admin && (
            <section>
              <h2>Create key</h2>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  const f = new FormData(e.currentTarget);
                  action("/api/keys", {
                    user: f.get("user"),
                    admin: f.has("admin"),
                    ...numbers(f, Object.keys(limits)),
                  });
                }}
              >
                <label>
                  Owner
                  <input name="user" required />
                </label>
                {fields(limits)}
                <label>
                  <input name="admin" type="checkbox" /> Admin
                </label>
                <button>Create key</button>
              </form>
            </section>
          )}
          <section>
            <h2>Access keys</h2>
            {d.keys.map((k) => (
              <article key={k.id}>
                <b>{k.prefix}…</b>
                {k.user} · {k.admin ? "Admin" : "Member"}
                <div className="grow">
                  {k.rpm} RPM · {k.tpm} TPM · {k.burst} burst
                  <p>Last used {k.last_used || "never"}</p>
                </div>
                {k.revoked
                  ? "Revoked"
                  : d.admin && (
                      <button
                        onClick={() =>
                          confirm("Revoke " + k.prefix + "?") &&
                          action("/api/keys/" + k.id, undefined, "DELETE")
                        }
                      >
                        Revoke
                      </button>
                    )}
              </article>
            ))}
          </section>
        </>
      );
    case 6:
      return (
        <>
          {usage}
          {d.admin && (
            <section>
              <h2>Team limits</h2>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  action(
                    "/api/budget",
                    numbers(new FormData(e.currentTarget), Object.keys(budget)),
                  );
                }}
              >
                {fields(budget)}
                <button>Save limits</button>
              </form>
            </section>
          )}
          <p>Rejected requests</p>
          <Logs rows={r.filter((e) => [402, 429].includes(e.status))} />
        </>
      );
    default:
      return <Playground {...{ auth, data: d, refresh }} />;
  }
}
