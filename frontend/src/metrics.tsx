import {
  AreaChart,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
} from "recharts";
import { Entry, Stats, money, sum, stamp, Action } from "./api";
import { ArrowRight, Server } from "lucide-react";
import { useState } from "react";
export function Metrics({
  rows: r,
  routing = false,
}: {
  rows: Entry[];
  routing?: boolean;
}) {
  const times = r.map((e) => e.ms).sort((a, b) => a - b);
  const quant = (p: number) =>
    Math.round(times[Math.ceil(times.length * p) - 1]) + " ms";
  const pct = (v: number, n = r.length) =>
    n ? ((100 * v) / n).toFixed(1) + "%" : "—";
  const cache = r.filter((e) => e.cache !== "off");
  return (
    <section className="metrics">
      {(routing
        ? [
            ["Failover", pct(r.filter((e) => e.fallback).length)],
            ["Retries", sum(r, "retries")],
            ...Array.from(new Set(r.map((e) => e.strategy))).map((s) => [
              s,
              pct(r.filter((e) => e.strategy === s).length),
            ]),
          ]
        : [
            ["Requests", r.length.toLocaleString()],
            ["Success rate", pct(r.filter((e) => e.status < 300).length)],
            [
              "Avg latency",
              r.length ? Math.round(sum(r, "ms") / r.length) + " ms" : "—",
            ],
            ["Tokens", sum(r, "tokens").toLocaleString()],
            ["Est. cost", money(sum(r, "cost"))],
            [
              "Cache hits",
              pct(cache.filter((e) => e.cache === "hit").length, cache.length),
            ],
          ]
      ).map(([k, v]) => (
        <div key={k}>
          {k}
          <strong>{v}</strong>
        </div>
      ))}
      {!routing && (
        <footer>
          Latency{" "}
          {r.length
            ? [0.5, 0.95, 0.99].map((p) => (
                <span key={p}>
                  P{p * 100} <b>{quant(p)}</b>
                </span>
              ))
            : " · Awaiting requests"}
        </footer>
      )}
    </section>
  );
}
export function Trend({
  rows,
  tokens = false,
}: {
  rows: Entry[];
  tokens?: boolean;
}) {
  const end = Math.floor(Date.now() / 60000);
  const data = Array.from({ length: 30 }, (_, i) => {
    const minute = end - 29 + i;
    const batch = rows.filter(
      (e) => Math.floor(Date.parse(e.time) / 60000) === minute,
    );
    return {
      time: new Date(minute * 60000).toLocaleTimeString("en-GB").slice(0, 5),
      Requests: batch.length,
      Tokens: sum(batch, "tokens"),
      Errors: batch.filter((e) => e.status >= 400).length,
    };
  });
  return (
    <section>
      <h2>
        {tokens ? "Token usage" : "Request volume"}
        <small>30 min · per minute</small>
      </h2>
      <div style={{ height: 230, padding: "16px 18px 4px 0" }}>
        <ResponsiveContainer>
          <AreaChart data={data}>
            <CartesianGrid
              vertical={false}
              stroke="#292d35"
              strokeDasharray="3 3"
            />
            <XAxis
              tickLine={false}
              axisLine={false}
              dataKey="time"
              minTickGap={28}
            />
            <YAxis
              width={49}
              allowDecimals={false}
              tickLine={false}
              axisLine={false}
            />
            <Tooltip
              contentStyle={{ background: "#14171e", borderColor: "#353941" }}
            />
            <Area
              type="linear"
              dataKey={tokens ? "Tokens" : "Requests"}
              isAnimationActive={false}
              stroke="#65dcc4"
              fill="#44c9b3"
              fillOpacity={0.12}
              strokeWidth={2}
            />
            {!tokens && (
              <Area
                dataKey="Errors"
                stroke="#fb887b"
                fill="#fb887b"
                isAnimationActive={false}
              />
            )}
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </section>
  );
}
export function Providers({
  data: d,
  action,
}: {
  data: Stats;
  action?: Action;
}) {
  return (
    <section>
      <h2>
        Provider health<small>{d.providers.length} configured</small>
      </h2>
      {d.providers.map((p) => (
        <article key={p.name}>
          <Server size={17} />
          <div className="grow">
            <b>{p.name}</b>
            <p>
              {p.model} · {p.source}
            </p>
            {action && (
              <p>
                USD per million · {p.input} input / {p.output} output
              </p>
            )}
          </div>
          {(action || d.providers.length > 0) && (
            <span>
              {!p.samples
                ? "—"
                : (100 - p.availability).toFixed(1) + "% errors"}{" "}
              · {d.events.filter((e) => e.provider === p.name).length} requests
            </span>
          )}
          <span>
            {!p.samples ? "—" : Math.round(p.ms) + " ms"}
            <p>{!p.samples ? "—" : p.availability.toFixed(1) + "%"}</p>
          </span>
          <mark className={p.state === "closed" ? "" : "bad"}>{p.state}</mark>
          {action &&
            d.demo &&
            d.admin &&
            ["primary", "backup"].includes(p.name) && (
              <select
                aria-label={p.name + " simulation"}
                value={p.mode}
                onChange={(e) =>
                  action("/api/simulate", {
                    provider: p.name,
                    mode: e.target.value,
                  })
                }
              >
                {["ok", "slow", "429", "500", "timeout", "outage"].map((m) => (
                  <option key={m}>{m}</option>
                ))}
              </select>
            )}
        </article>
      ))}
    </section>
  );
}
export function Logs({
  rows,
  compact = false,
}: {
  rows: Entry[];
  compact?: boolean;
}) {
  const [q, search] = useState(""),
    [page, go] = useState(0),
    [filter, set] = useState("All"),
    [detail, show] = useState<Entry>();
  const list = rows.filter(
    (e) =>
      [e.provider, e.model, e.status, e.id, e.strategy]
        .join(" ")
        .toLowerCase()
        .includes(q.toLowerCase()) &&
      (filter === "All" ||
        (filter === "Fallback"
          ? e.fallback
          : filter === "Errors"
            ? e.status >= 400
            : e.cache === "hit")),
  );
  return (
    <section>
      <h2>
        {compact ? "Recent routing events" : "Requests"}
        {!compact && (
          <>
            <input
              placeholder="Search ID, provider, model…"
              value={q}
              onChange={(e) => {
                search(e.target.value);
                go(0);
              }}
            />
            <select
              value={filter}
              onChange={(e) => {
                set(e.target.value);
                go(0);
              }}
            >
              {["All", "Fallback", "Errors", "Cached"].map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </>
        )}
      </h2>
      <div className="overflow-auto">
        <table>
          <thead>
            <tr>
              {[
                "Time",
                "Request ID",
                "Provider",
                "Model",
                "Status",
                "Latency",
                "Tokens",
                "Est. cost",
                "Retries",
                "Route",
                "",
              ].map((s) => (
                <th key={s}>{s}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {list.slice(page * 10, page * 10 + (compact ? 6 : 10)).map((e) => (
              <tr key={e.id} onClick={() => show(e)}>
                <td>{stamp(e.time)}</td>
                <td>
                  <button className="link">{e.id.slice(0, 13)}</button>
                </td>
                <td>{e.provider || "—"}</td>
                <td>{e.model}</td>
                <td>
                  <mark className={e.status >= 400 ? "bad" : ""}>
                    {e.status}
                  </mark>
                </td>
                <td>{Math.round(e.ms)} ms</td>
                <td>{e.tokens}</td>
                <td>{money(e.cost)}</td>
                <td>{e.retries}</td>
                <td>
                  {e.fallback ? (
                    <em>Fallback</em>
                  ) : e.cache === "hit" ? (
                    "Cached"
                  ) : (
                    e.strategy
                  )}
                </td>
                <td>
                  <ArrowRight size={15} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!list.length && (
        <article>
          No matching requests. Send a request in Playground to see traffic.
        </article>
      )}
      {!compact && (
        <article>
          <button disabled={!page} onClick={() => go(page - 1)}>
            Previous
          </button>
          Page {page + 1} · {list.length} requests
          <button
            disabled={(page + 1) * 10 >= list.length}
            onClick={() => go(page + 1)}
          >
            Next
          </button>
        </article>
      )}
      {detail && (
        <div className="overlay" onClick={() => show(undefined)}>
          <section onClick={(e) => e.stopPropagation()}>
            <h2>
              Request details
              <button onClick={() => show(undefined)}>Close</button>
            </h2>
            <pre>{JSON.stringify(detail, null, 2)}</pre>
          </section>
        </div>
      )}
    </section>
  );
}
