export type Attempt = {
  provider: string;
  model: string;
  status: number;
  ms: number;
  tokens: number;
  cost: number;
  source: string;
};
export type Entry = Omit<Attempt, "source"> & {
  id: string;
  time: string;
  retries: number;
  fallback: boolean;
  cache: string;
  reason: string;
  strategy: string;
  attempts: Attempt[];
};
export type Stats = {
  demo: boolean;
  team: number;
  incidents: { time: string; provider: string; state: string }[];
  admin: boolean;
  events: Entry[];
  providers: {
    name: string;
    model: string;
    state: string;
    ms: number;
    availability: number;
    mode: string;
    samples: number;
    source: string;
    input: number;
    output: number;
  }[];
  budget: {
    daily: number;
    monthly: number;
    day_used: number;
    month_used: number;
    rpm: number;
    tpm: number;
    burst: number;
  };
  keys: {
    id: string;
    user: string;
    prefix: string;
    last_used: string;
    revoked: boolean;
    admin: boolean;
    rpm: number;
    tpm: number;
    burst: number;
  }[];
  routing: {
    strategy: string;
    priority: string[];
    weights: Record<string, number>;
  };
};
export const strategies = [
  "priority",
  "cost",
  "latency",
  "availability",
  "weighted",
  "preference",
];
export async function api(
  key: string,
  path: string,
  body?: unknown,
  method = body ? "POST" : "GET",
) {
  const r = await fetch(path, {
    method,
    headers: {
      Authorization: "Bearer " + key,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const e = await r.json().catch(() => ({}));
    throw Error(
      r.status +
        " · " +
        (e.error?.message ||
          (typeof e.detail === "string" ? e.detail : r.statusText)),
    );
  }
  return r;
}
export type Action = (
  path: string,
  body?: unknown,
  method?: string,
) => Promise<void>;
export const money = (x: number) => "$" + x.toFixed(6);
export function sum(rows: Entry[], key: "tokens" | "cost" | "ms" | "retries") {
  return rows.reduce((n, e) => n + e[key], 0);
}
export const stamp = (time: string) =>
  new Date(time).toLocaleTimeString("en-GB");
