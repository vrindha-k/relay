import { createRoot } from "react-dom/client";
import { useState, useEffect, useRef, useCallback } from "react";
import {
  LayoutDashboard,
  Activity,
  ScrollText,
  Workflow,
  ChartPie,
  KeyRound,
  Gauge,
  Terminal,
  ChevronRight,
  Layers,
  RefreshCw,
  ArrowUpRight,
} from "lucide-react";
import { Page } from "./pages";
import { Stats, api, Action } from "./api";
import "./style.css";
const pages = [
  "Overview",
  "Provider health",
  "Request logs",
  "Routing analytics",
  "Usage & costs",
  "API keys",
  "Limits & budgets",
  "Playground",
];
const icons = [
  LayoutDashboard,
  Activity,
  ScrollText,
  Workflow,
  ChartPie,
  KeyRound,
  Gauge,
  Terminal,
];
function App() {
  const [page, go] = useState(0),
    [auth, set] = useState("relay-demo-admin"),
    [login, toggle] = useState(false);
  return (
    <>
      <aside>
        <div className="brand">
          <Layers size={26} />
          Relay
        </div>
        <nav>
          {pages.map((p, i) => {
            const Icon = icons[i];
            return (
              <div key={p}>
                {[0, 4, 7].includes(i) && (
                  <h3>
                    {i === 0 ? "Monitor" : i === 4 ? "Manage" : "Develop"}
                  </h3>
                )}
                <button
                  className={i === page ? "active" : ""}
                  onClick={() => go(i)}
                >
                  <Icon size={16} />
                  {p}
                </button>
              </div>
            );
          })}
        </nav>
        <button className="mt-auto" onClick={() => toggle(true)}>
          <KeyRound size={15} />
          Switch API key
        </button>
      </aside>
      <Workspace key={auth} {...{ page, auth, go }} />
      {login && (
        <div className="overlay">
          <section>
            <h2>Gateway credentials</h2>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                set(String(new FormData(e.currentTarget).get("key")).trim());
                toggle(false);
              }}
            >
              <input
                name="key"
                type="password"
                autoComplete="off"
                required
                placeholder="API key"
              />
              <button>Connect</button>
              <button type="button" onClick={() => toggle(false)}>
                Cancel
              </button>
            </form>
          </section>
        </div>
      )}
    </>
  );
}
function Workspace({
  page,
  auth,
  go,
}: {
  page: number;
  auth: string;
  go: (n: number) => void;
}) {
  const [data, load] = useState<Stats>(),
    [error, fail] = useState(""),
    [secret, reveal] = useState(""),
    [notice, notify] = useState("");
  const seq = useRef(0);
  const refresh = useCallback(async () => {
    const n = ++seq.current;
    try {
      const result = await (await api(auth, "/api/stats")).json();
      if (n === seq.current) {
        load(result);
        fail("");
      }
    } catch (e) {
      if (n === seq.current) {
        fail(String(e));
        load(undefined);
      }
    }
  }, [auth]);
  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 5000);
    return () => clearInterval(timer);
  }, [refresh]);
  const action: Action = async (...args) => {
    notify("");
    try {
      const r = await api(auth, ...args);
      if (args[0] === "/api/keys") reveal((await r.json()).key);
      else notify("Changes saved");
      refresh();
    } catch (e) {
      notify(String(e));
    }
  };
  return (
    <main>
      <header>
        Gateway <ChevronRight size={14} />
        <b>Team {data?.team}</b>
        {data?.demo && <em>Demo mode</em>}
        <span className="grow" />
        {data && <span className="text-teal-300">● Live · 5s</span>}
        <button aria-label="Refresh" onClick={refresh}>
          <RefreshCw size={14} />
        </button>
      </header>
      <div className="content">
        <div className="flex items-center justify-between">
          <div>
            <h1>{pages[page]}</h1>
            {data && <p>Latest {data.events.length} requests · Local time</p>}
          </div>
          {page !== 7 && (
            <button className="primary" onClick={() => go(7)}>
              Playground <ArrowUpRight size={16} />
            </button>
          )}
        </div>
        {notice && (
          <button role="status" onClick={() => notify("")}>
            {notice} ×
          </button>
        )}
        {data ? (
          <Page key={page} {...{ page, data, auth, action, refresh }} />
        ) : (
          <section>
            <article>{error || "Connecting to gateway…"}</article>
          </section>
        )}
        {secret && (
          <div className="overlay">
            <section>
              <h2>Save this key now. It appears only once.</h2>
              <pre>{secret}</pre>
              <article>
                <button onClick={() => navigator.clipboard.writeText(secret)}>
                  Copy
                </button>
                <button onClick={() => reveal("")}>Done</button>
              </article>
            </section>
          </div>
        )}
      </div>
    </main>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
