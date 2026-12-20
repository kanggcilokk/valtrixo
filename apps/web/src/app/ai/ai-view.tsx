"use client";

import Link from "next/link";
import { useState } from "react";

import { Button, Field, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { price } from "@/lib/format";
import { apiSend } from "@/lib/send";
import type { AIModelStats, AIPrediction, AIPredictionList, AIProvider, AISettings, Asset } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const NAMES: Record<AIProvider, string> = { openai: "OpenAI", anthropic: "Claude (Anthropic)" };
const PLACEHOLDER: Record<AIProvider, string> = { openai: "sk-...", anthropic: "sk-ant-..." };
const OUTCOMES: Record<string, string> = {
  open: "Running",
  tp1: "TP1 hit",
  stop: "Stopped out",
  expired: "Time limit",
  no_entry: "No valid entry",
  wait_reviewed: "Reviewed",
};

function when(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

function pct(v: number | string | null | undefined, digits = 2): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return `${n > 0 ? "+" : ""}${n.toFixed(digits)}%`;
}

function tone(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return "";
  return Number(v) > 0 ? "text-up" : Number(v) < 0 ? "text-down" : "";
}

/* ------------------------------------------------------------------------------------ provider keys */
function ProviderCard({ p, encryptionReady, onSaved }: {
  p: AISettings["providers"][number];
  encryptionReady: boolean;
  onSaved: () => void;
}) {
  const [key, setKey] = useState("");
  const [model, setModel] = useState(p.model ?? p.suggested_models[0] ?? "");
  const [models, setModels] = useState<string[]>(p.suggested_models);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const save = async () => {
    setMsg(null);
    if (!p.configured && !key.trim()) return setMsg({ tone: "error", text: "Paste the API key first." });
    if (!model.trim()) return setMsg({ tone: "error", text: "Choose a model." });
    setBusy(true);
    try {
      await apiSend("PUT", `ai/keys/${p.provider}`, { api_key: key.trim() || null, model: model.trim() });
      setKey("");
      setMsg({ tone: "ok", text: "Saved. The key is stored encrypted on your server." });
      onSaved();
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Could not save." });
    } finally {
      setBusy(false);
    }
  };

  const check = async () => {
    setMsg(null);
    setBusy(true);
    try {
      const res = await apiSend<{ models: string[] }>("POST", `ai/keys/${p.provider}/models`);
      setModels(res.models);
      setMsg({ tone: "ok", text: `Key works. ${res.models.length} models available to it.` });
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Check failed." });
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!window.confirm(`Remove the saved ${NAMES[p.provider]} key from the server?`)) return;
    try {
      await apiSend("DELETE", `ai/keys/${p.provider}`);
      onSaved();
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Could not remove." });
    }
  };

  return (
    <form
      className="space-y-3 border-t border-rule pt-4"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="font-semibold">{NAMES[p.provider]}</h3>
        <span className={p.configured ? "text-paper" : "text-muted"}>
          {p.configured ? `Key ••••${p.key_hint}` : "No key saved"}
        </span>
      </div>
      <Field
        label={p.configured ? "Replace API key (leave empty to keep the current one)" : "API key"}
        type="password"
        autoComplete="off"
        spellCheck={false}
        placeholder={PLACEHOLDER[p.provider]}
        value={key}
        onChange={(e) => setKey(e.target.value)}
        disabled={!encryptionReady}
      />
      <label className="block">
        <span className="block text-muted">Model</span>
        <input
          list={`models-${p.provider}`}
          value={model}
          onChange={(e) => setModel(e.target.value)}
          className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2.5 py-1.5 outline-none focus:border-paper"
          placeholder={p.provider === "openai" ? "Check the key to list your models" : "claude-sonnet-5-5"}
        />
        <datalist id={`models-${p.provider}`}>
          {models.map((m) => (
            <option key={m} value={m} />
          ))}
        </datalist>
      </label>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy || !encryptionReady}>
          Save
        </Button>
        {p.configured ? (
          <>
            <Button variant="quiet" onClick={() => void check()} disabled={busy}>
              Check key and list models
            </Button>
            <Button variant="danger" onClick={() => void remove()} disabled={busy}>
              Remove key
            </Button>
          </>
        ) : null}
      </div>
      {msg ? <Message tone={msg.tone}>{msg.text}</Message> : null}
    </form>
  );
}

function SettingsForm({ s, onSaved }: { s: AISettings; onSaved: () => void }) {
  const [active, setActive] = useState<AIProvider | "">(s.active_provider ?? "");
  const [language, setLanguage] = useState(s.language);
  const [limit, setLimit] = useState(String(s.daily_request_limit));
  const [tokens, setTokens] = useState(String(s.max_output_tokens));
  const [msg, setMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const configured = s.providers.filter((p) => p.configured);

  const save = async () => {
    setMsg(null);
    try {
      await apiSend("PUT", "ai/settings", {
        active_provider: active || null,
        language,
        daily_request_limit: Number(limit),
        max_output_tokens: Number(tokens),
      });
      setMsg({ tone: "ok", text: "Saved." });
      onSaved();
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Could not save." });
    }
  };

  return (
    <form
      className="space-y-3 border-t border-rule pt-4"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <h3 className="font-semibold">Preferences</h3>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block">
          <span className="block text-muted">Default AI</span>
          <select
            value={active}
            onChange={(e) => setActive(e.target.value as AIProvider | "")}
            className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5"
          >
            <option value="">None</option>
            {configured.map((p) => (
              <option key={p.provider} value={p.provider}>
                {NAMES[p.provider]}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="block text-muted">Answer language</span>
          <select
            value={language}
            onChange={(e) => setLanguage(e.target.value as "id" | "en")}
            className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5"
          >
            <option value="id">Bahasa Indonesia</option>
            <option value="en">English</option>
          </select>
        </label>
        <Field
          label="Requests per day"
          inputMode="numeric"
          value={limit}
          onChange={(e) => setLimit(e.target.value)}
          hint={`${s.used_today} used today. Each request is billed to your own account.`}
        />
        <Field
          label="Answer length limit"
          inputMode="numeric"
          value={tokens}
          suffix="tokens"
          onChange={(e) => setTokens(e.target.value)}
          hint="Reasoning models need room to think; 4000 is a safe start."
        />
      </div>
      <Button type="submit">Save preferences</Button>
      {msg ? <Message tone={msg.tone}>{msg.text}</Message> : null}
    </form>
  );
}

/* ---------------------------------------------------------------------------------------- results */
function PredictionCard({ p }: { p: AIPrediction }) {
  const buy = p.action === "BUY";
  const accepted = p.status === "accepted";
  const verdict =
    p.status === "error"
      ? { text: "Request failed", cls: "border-down" }
      : buy
        ? accepted
          ? { text: "BUY setup, passed every check", cls: "border-up" }
          : { text: "BUY suggested, blocked by your rules", cls: "border-brass" }
        : { text: "WAIT: no trade now", cls: "border-rule-strong" };
  const tp = p.sizing?.targets ?? [];
  const journalHref =
    buy && accepted && p.entry && p.stop_loss && p.sizing
      ? `/journal?symbol=${p.symbol}&entry=${p.entry}&qty=${p.sizing.quantity}&stop=${p.stop_loss}&tp=${tp[0]?.price ?? ""}`
      : null;

  return (
    <article className={`border-l-2 pl-4 ${verdict.cls}`} aria-live="polite">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h3 className="heading">
          {p.symbol} · {verdict.text}
        </h3>
        <span className="text-muted">
          {NAMES[p.provider]} {p.model} · {when(p.created_at)}
        </span>
      </div>
      {p.error ? <p className="mt-2 text-down">{p.error}</p> : null}
      {p.summary ? <p className="mt-2 max-w-prose">{p.summary}</p> : null}
      {p.check_reasons.length ? (
        <ul className="mt-3 space-y-1">
          {p.check_reasons.map((r) => (
            <li key={r} className="text-brass">
              {r}
            </li>
          ))}
        </ul>
      ) : null}

      {buy && p.entry ? (
        <dl className="num mt-4 grid grid-cols-2 gap-x-8 gap-y-3 sm:grid-cols-4">
          <div>
            <dt className="text-muted">Entry</dt>
            <dd className="text-md">{price(p.entry)}</dd>
          </div>
          <div>
            <dt className="text-muted">Stop</dt>
            <dd className="text-md text-down">
              {price(p.stop_loss)} <span className="text-sm">({pct(-(p.sizing?.stop_pct ?? 0))})</span>
            </dd>
          </div>
          {tp.map((t, i) => (
            <div key={t.price}>
              <dt className="text-muted">
                TP{i + 1} · sell {p.take_profits[i]?.sell_percent ?? "—"}%
              </dt>
              <dd className="text-md text-up">
                {price(t.price)} <span className="text-sm">({pct(t.pct)}, 1:{t.risk_reward})</span>
              </dd>
            </div>
          ))}
          <div>
            <dt className="text-muted">Size for your risk</dt>
            <dd className="text-md">
              {p.sizing ? `${p.sizing.quantity} (${p.sizing.risk_amount} USDT at risk)` : "—"}
            </dd>
          </div>
          <div>
            <dt className="text-muted">Hold at most</dt>
            <dd className="text-md">{p.max_hold_hours ? `${Number(p.max_hold_hours)} h` : "—"}</dd>
          </div>
          <div>
            <dt className="text-muted">AI confidence</dt>
            <dd className="text-md">{p.confidence ?? "—"} / 100</dd>
          </div>
        </dl>
      ) : null}

      {p.reasons.length || p.risks.length ? (
        <div className="mt-4 grid gap-6 md:grid-cols-2">
          {p.reasons.length ? (
            <div>
              <h4 className="text-muted">Why</h4>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {p.reasons.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {p.risks.length ? (
            <div>
              <h4 className="text-muted">Risks</h4>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {p.risks.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
      {p.invalidation ? (
        <p className="mt-3">
          <span className="text-muted">Idea is wrong if: </span>
          {p.invalidation}
        </p>
      ) : null}
      {p.check_warnings.length ? <p className="mt-2 text-brass">{p.check_warnings.join(" ")}</p> : null}
      <p className="mt-3 text-xs text-faint">
        Based on closed candles up to {when(p.data_as_of)} at price {price(p.price_at_request)}.
        {p.input_tokens ? ` ${p.input_tokens + (p.output_tokens ?? 0)} tokens, ${((p.latency_ms ?? 0) / 1000).toFixed(1)} s.` : ""}
      </p>
      {journalHref ? (
        <Link href={journalHref} className="mt-3 inline-block underline decoration-faint underline-offset-4 hover:decoration-paper">
          I entered this trade: record it in the journal
        </Link>
      ) : null}
    </article>
  );
}

function Ask({ settings, onDone }: { settings: AISettings; onDone: (p: AIPrediction | null) => void }) {
  const assets = useApi<Asset[]>("market/assets?universe_only=true");
  const configured = settings.providers.filter((p) => p.configured);
  const [pickedSymbol, setSymbol] = useState("");
  const [pickedProvider, setProvider] = useState<AIProvider | "">("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const symbol = pickedSymbol || assets.data?.[0]?.symbol || "";
  const provider = pickedProvider || settings.active_provider || configured[0]?.provider || "";

  const ask = async () => {
    setError(null);
    setBusy(true);
    try {
      const p = await apiSend<AIPrediction>("POST", "ai/analyze", { symbol, provider: provider || null });
      onDone(p);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The AI request failed.");
      onDone(null);
    } finally {
      setBusy(false);
    }
  };

  if (!configured.length) return <Empty>Save an OpenAI or Claude key below to start asking.</Empty>;
  return (
    <form
      className="flex flex-wrap items-end gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        void ask();
      }}
    >
      <label className="block">
        <span className="block text-muted">Pair</span>
        <select
          value={symbol}
          onChange={(e) => setSymbol(e.target.value)}
          className="mt-1 w-44 rounded-sm border border-rule-strong bg-panel px-2 py-1.5"
        >
          {(assets.data ?? []).map((a) => (
            <option key={a.symbol} value={a.symbol}>
              {a.symbol}
            </option>
          ))}
        </select>
      </label>
      <label className="block">
        <span className="block text-muted">Ask</span>
        <select
          value={provider}
          onChange={(e) => setProvider(e.target.value as AIProvider)}
          className="mt-1 w-52 rounded-sm border border-rule-strong bg-panel px-2 py-1.5"
        >
          {configured.map((p) => (
            <option key={p.provider} value={p.provider}>
              {NAMES[p.provider]} · {p.model}
            </option>
          ))}
        </select>
      </label>
      <Button type="submit" disabled={busy || !symbol}>
        {busy ? "Waiting for the AI…" : "Analyse with AI"}
      </Button>
      {busy ? <span className="text-muted">This can take up to two minutes.</span> : null}
      {error ? (
        <div className="basis-full">
          <Message tone="error">{error}</Message>
        </div>
      ) : null}
      {assets.error ? <div className="basis-full text-down">{assets.error}</div> : null}
    </form>
  );
}

function Track({ stats }: { stats: Record<string, AIModelStats> }) {
  const rows = Object.entries(stats);
  if (!rows.length) return null;
  return (
    <div className="mt-3 overflow-x-auto">
    <table className="grid-table">
      <thead>
        <tr>
          <th>Model</th>
          <th className="r">Requests</th>
          <th className="r">BUY passed</th>
          <th className="r">BUY blocked</th>
          <th className="r">WAIT</th>
          <th className="r">Resolved</th>
          <th className="r">TP1 first</th>
          <th className="r">Avg result</th>
          <th className="r">Confidence: winners / losers</th>
        </tr>
      </thead>
      <tbody className="num">
        {rows.map(([k, s]) => (
          <tr key={k}>
            <td>{k}</td>
            <td className="r">{s.requests}</td>
            <td className="r">{s.buy_accepted}</td>
            <td className="r">{s.buy_rejected}</td>
            <td className="r">{s.wait}</td>
            <td className="r">{s.resolved}</td>
            <td className="r">{s.tp1_rate_pct !== null ? `${s.tp1_rate_pct}%` : "—"}</td>
            <td className={`r ${tone(s.avg_return_pct)}`}>{pct(s.avg_return_pct)}</td>
            <td className="r">
              {s.avg_confidence_winners ?? "—"} / {s.avg_confidence_losers ?? "—"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
    </div>
  );
}

function History({ list, onPick }: { list: AIPrediction[]; onPick: (p: AIPrediction) => void }) {
  if (!list.length) return <Empty>No AI requests yet.</Empty>;
  return (
    <div className="overflow-x-auto">
      <table className="grid-table">
        <thead>
          <tr>
            <th>Time</th>
            <th>Pair</th>
            <th>Model</th>
            <th>Answer</th>
            <th className="r">Conf.</th>
            <th className="r">Entry</th>
            <th className="r">Stop</th>
            <th className="r">TP1</th>
            <th>Outcome</th>
            <th className="r">Result</th>
          </tr>
        </thead>
        <tbody className="num">
          {list.map((p) => (
            <tr key={p.id} className="cursor-pointer" onClick={() => onPick(p)}>
              <td>{when(p.created_at)}</td>
              <td>{p.symbol}</td>
              <td className="text-muted">{p.model}</td>
              <td>
                {p.status === "error" ? (
                  <span className="text-down">Failed</span>
                ) : p.action === "BUY" ? (
                  <span className={p.status === "accepted" ? "text-up" : "text-brass"}>
                    BUY{p.status === "rejected" ? " (blocked)" : ""}
                  </span>
                ) : (
                  "WAIT"
                )}
              </td>
              <td className="r">{p.confidence ?? "—"}</td>
              <td className="r">{p.entry ? price(p.entry) : "—"}</td>
              <td className="r">{p.stop_loss ? price(p.stop_loss) : "—"}</td>
              <td className="r">{p.take_profits[0] ? price(String(p.take_profits[0].price)) : "—"}</td>
              <td>{p.outcome ? (OUTCOMES[p.outcome] ?? p.outcome) : "—"}</td>
              <td className={`r ${tone(p.outcome_return_pct)}`}>
                {p.outcome === "wait_reviewed" ? `${pct(p.mfe_pct, 1)} / ${pct(p.mae_pct, 1)}` : pct(p.outcome_return_pct)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function AIView() {
  const settings = useApi<AISettings>("ai/settings");
  const history = useApi<AIPredictionList>("ai/predictions?limit=100", 60_000);
  const [current, setCurrent] = useState<AIPrediction | null>(null);
  const s = settings.data;

  return (
    <div className="space-y-12">
      <PageHeader title="AI analyst">
        <span>Your own OpenAI or Claude key reads the market data and proposes a trade. Your rules decide.</span>
      </PageHeader>

      {settings.error ? <ErrorNote message={settings.error} /> : null}
      {settings.loading && !s ? <Loading /> : null}

      {s ? (
        <div className="grid grid-cols-1 gap-12 xl:grid-cols-[minmax(0,1fr)_minmax(0,24rem)]">
          <div className="min-w-0 space-y-10">
            <section aria-labelledby="ask-heading">
              <h2 id="ask-heading" className="heading border-b border-rule pb-2">
                Ask about a pair
              </h2>
              <p className="mt-3 max-w-prose text-muted">
                The AI receives the last closed candles on 1D, 4H, 1H and 15m, indicator readings and what the
                rule-based strategies see. Its answer is then checked: entry near the current price, stop below
                entry, targets above it, and your risk limits. A BUY that fails a check is shown as blocked.
                Nothing is sent when the market data is stale.
              </p>
              <div className="mt-4">
                <Ask
                  settings={s}
                  onDone={(p) => {
                    setCurrent(p);
                    history.reload();
                    settings.reload();
                  }}
                />
              </div>
              {current ? (
                <div className="mt-8">
                  <PredictionCard p={current} />
                </div>
              ) : null}
            </section>

            <section aria-labelledby="track-heading">
              <h2 id="track-heading" className="heading border-b border-rule pb-2">
                Track record
              </h2>
              <p className="mt-3 max-w-prose text-muted">
                Every passed BUY is followed on 15m candles from the next open: TP1 first, stop first, or the time
                limit. WAIT answers show how far price moved up and down in the next 24 hours. This is how you find
                out whether the AI actually helps; judge it after dozens of answers, not a few.
              </p>
              {history.data ? <Track stats={history.data.stats} /> : null}
              <div className="mt-6">
                {history.error ? <ErrorNote message={history.error} /> : null}
                {history.data ? <History list={history.data.predictions} onPick={setCurrent} /> : null}
              </div>
            </section>
          </div>

          <aside
            aria-labelledby="setup-heading"
            className={`min-w-0 space-y-6 ${s.providers.some((p) => p.configured) ? "" : "order-first xl:order-none"}`}
          >
            <h2 id="setup-heading" className="heading border-b border-rule pb-2">
              Connect your AI
            </h2>
            {!s.encryption_ready ? (
              <Message tone="warn">
                Set <code>AI_KEY_ENCRYPTION_SECRET</code> (32+ random characters) in the API&apos;s environment and
                restart it. Keys are stored encrypted with it.
              </Message>
            ) : (
              <p className="text-muted">
                Keys are encrypted on your server and never sent back to the browser. Usage is billed by the
                provider to your account; the daily limit below caps it.
              </p>
            )}
            {s.providers.map((p) => (
              <ProviderCard
                key={`${p.provider}-${p.updated_at ?? "none"}`}
                p={p}
                encryptionReady={s.encryption_ready}
                onSaved={settings.reload}
              />
            ))}
            <SettingsForm
              key={`${s.active_provider}-${s.language}-${s.daily_request_limit}-${s.max_output_tokens}`}
              s={s}
              onSaved={settings.reload}
            />
          </aside>
        </div>
      ) : null}
    </div>
  );
}
