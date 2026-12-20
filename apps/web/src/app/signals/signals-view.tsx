"use client";

import Link from "next/link";
import { useState } from "react";

import { Button, Field, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { ago } from "@/lib/format";
import { apiSend } from "@/lib/send";
import type {
  AlertSettings,
  LiveSignal,
  LiveStrategiesResponse,
  LiveStrategy,
  SignalDetail,
  SignalList,
  SignalState,
  SignalStats,
} from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

const STATE_WORDS: Record<SignalState, string> = {
  CANDIDATE: "Candidate",
  ACTIVE: "Entering at the next candle",
  TRIGGERED: "In the trade",
  TP1: "TP1 hit",
  TP2: "TP2 hit",
  TP3: "TP3 hit",
  COMPLETED: "Completed",
  STOPPED: "Stopped out",
  EXPIRED: "Expired",
};
const STATE_EDGE: Partial<Record<SignalState, string>> = {
  ACTIVE: "border-brass",
  TRIGGERED: "border-paper",
  TP1: "border-up",
  TP2: "border-up",
  TP3: "border-up",
};
const PRESET_ORDER = ["quick", "standard", "patient", "atr", "structure", "reversion"];
const presetKeys = (presets: Record<string, string>) => [
  ...PRESET_ORDER.filter((k) => k in presets),
  ...Object.keys(presets).filter((k) => !PRESET_ORDER.includes(k)),
];

/** Prices come as decimal strings or floats from the paper position; show up to 7 significant digits. */
function px(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === "") return "—";
  return Number(v).toLocaleString(undefined, { maximumSignificantDigits: 7 });
}
function pctFrom(target: string | number | null | undefined, base: string | number | null | undefined): string {
  if (target == null || base == null || Number(base) === 0) return "";
  const v = (Number(target) / Number(base) - 1) * 100;
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
}
function signed(v: string | number | null | undefined, suffix: string, digits = 2): { text: string; cls: string } {
  if (v === null || v === undefined) return { text: "—", cls: "" };
  const n = Number(v);
  return { text: `${n > 0 ? "+" : ""}${n.toFixed(digits)}${suffix}`, cls: n > 0 ? "text-up" : n < 0 ? "text-down" : "" };
}
function when(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

/* ----------------------------------------------------------------------------------- engine status */
function EngineStatus({ engine }: { engine: LiveStrategiesResponse["engine"] }) {
  const now = useNow(10_000);
  if (engine.last_error) return <span className="text-down">Signal check failed: {engine.last_error}</span>;
  const futuresError = engine.details.futures_error;
  if (!engine.last_run_at) return <span>The worker has not checked any candle yet.</span>;
  const secs = now ? (now - new Date(engine.last_run_at).getTime()) / 1000 : null;
  const stale = engine.details.stale ?? [];
  const bar = engine.last_bar_open
    ? new Date(engine.last_bar_open).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })
    : "—";
  return (
    <span>
      Checked the {bar} candle {ago(secs)}
      {stale.length ? <span className="text-brass"> · skipped {stale.length} pairs with out-of-date data</span> : null}
      {futuresError ? <span className="block text-down">Futures: {futuresError}</span> : null}
    </span>
  );
}

/* -------------------------------------------------------------------------------------- open signals */
function Events({ id }: { id: number }) {
  const res = useApi<SignalDetail>(`signals/${id}`);
  if (res.loading && !res.data) return <Loading label="Loading history" />;
  if (res.error) return <ErrorNote message={res.error} />;
  return (
    <ol className="mt-2 space-y-1">
      {(res.data?.events ?? []).map((e) => (
        <li key={`${e.occurred_at}-${e.to_state}`} className="num grid grid-cols-[8.5rem_1fr] gap-3">
          <span className="text-muted">{when(e.occurred_at)}</span>
          <span>
            {STATE_WORDS[e.to_state as SignalState] ?? e.to_state}
            <span className="text-muted"> · {e.reason}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}

function journalHref(s: LiveSignal): string {
  const q = new URLSearchParams({
    symbol: s.symbol,
    entry: String(s.entry_price ?? s.price_at_signal ?? ""),
    qty: s.sizing?.quantity ?? "",
    stop: String(s.current_stop ?? s.stop_loss ?? ""),
    tp: s.take_profits[0] ?? "",
    signal: String(s.id),
    setup: s.strategy_name,
    ...(s.market === "futures"
      ? { market: "futures", side: s.side, leverage: String(s.sizing?.leverage ?? "") }
      : {}),
  });
  return `/journal?${q.toString()}`;
}

/** "LONG · futures" / "SHORT · futures"; Spot signals are always buys and get no tag. */
function SideTag({ s }: { s: LiveSignal }) {
  if (s.market !== "futures") return null;
  return (
    <span className={`ml-2 text-sm ${s.side === "short" ? "text-down" : "text-up"}`}>
      {s.side === "short" ? "SHORT" : "LONG"} · futures
    </span>
  );
}

function OpenSignal({ s }: { s: LiveSignal }) {
  const [history, setHistory] = useState(false);
  const base = s.entry_price ?? s.price_at_signal;
  const plan = s.exit_plan;
  const stop = s.current_stop ?? s.stop_loss;
  const movedToEntry = s.entry_price !== null && s.current_stop !== null && Math.abs(s.current_stop - s.entry_price) < 1e-9;
  return (
    <article className={`border-l-2 pl-4 ${STATE_EDGE[s.state] ?? "border-rule-strong"}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h3 className="heading">
          {s.symbol} <span className="text-muted">· {s.strategy_name}</span>
          <SideTag s={s} />
        </h3>
        <span className={s.state === "ACTIVE" ? "text-brass" : s.state.startsWith("TP") ? "text-up" : ""}>
          {STATE_WORDS[s.state]} · {when(s.data_as_of)} candle
        </span>
      </div>
      <p className="mt-2 max-w-prose">{s.explanation}</p>
      <dl className="num mt-4 grid grid-cols-2 gap-x-8 gap-y-3 sm:grid-cols-4">
        <div>
          <dt className="text-muted">
            {s.entry_price !== null ? "Paper entry" : s.market === "futures" ? "Mark price at signal" : "Price at signal"}
          </dt>
          <dd className="text-md">{px(base)}</dd>
        </div>
        <div>
          <dt className="text-muted">{movedToEntry ? "Stop (moved to entry)" : "Stop"}</dt>
          <dd className="text-md text-down">
            {px(stop)} <span className="text-sm">{movedToEntry ? "" : pctFrom(stop, base)}</span>
          </dd>
        </div>
        {s.take_profits.map((tp, i) => (
          <div key={tp}>
            <dt className="text-muted">
              TP{i + 1} · {s.side === "short" ? "close" : "sell"}{" "}
              {plan.take_profits[i] ? `${+(plan.take_profits[i].fraction * 100).toFixed(0)}%` : "—"}
              {s.targets_hit.includes(`tp${i + 1}`) ? " · hit" : ""}
            </dt>
            <dd className="text-md text-up">
              {px(tp)} <span className="text-sm">{pctFrom(tp, base)}</span>
            </dd>
          </div>
        ))}
        <div>
          <dt className="text-muted">Size for your risk</dt>
          <dd className="text-md">
            {s.sizing ? `${s.sizing.quantity} (≈${Number(s.sizing.notional).toFixed(0)} USDT)` : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-muted">Close by</dt>
          <dd className="text-md">{when(s.expires_at)}</dd>
        </div>
        {s.market === "futures" && s.sizing?.leverage ? (
          <>
            <div>
              <dt className="text-muted">Leverage</dt>
              <dd className="text-md text-brass">{s.sizing.leverage}x isolated</dd>
            </div>
            <div>
              <dt className="text-muted">Margin</dt>
              <dd className="text-md">{Number(s.sizing.margin).toFixed(2)} USDT</dd>
            </div>
            <div>
              <dt className="text-muted">Liquidation ≈</dt>
              <dd className="text-md">{px(s.sizing.liquidation_price)}</dd>
            </div>
            {s.sizing.funding_rate != null ? (
              <div>
                <dt className="text-muted">Funding now</dt>
                <dd className="text-md">
                  {(s.sizing.funding_rate * 100).toFixed(4)}%{" "}
                  <span className="text-sm text-muted">
                    {s.sizing.funding_rate > 0 ? "longs pay" : s.sizing.funding_rate < 0 ? "shorts pay" : ""}
                  </span>
                </dd>
              </div>
            ) : null}
          </>
        ) : null}
      </dl>
      {s.sizing?.nominal_capital ? (
        <p className="mt-2 text-xs text-faint">
          Sized on a nominal 1,000 USDT because no trading capital is set under Risk management.
        </p>
      ) : null}
      {s.sizing?.status === "blocked" ? (
        <p className="mt-2 text-brass">Your risk limits would block this trade: {s.sizing.reasons.join(" ")}</p>
      ) : null}
      {s.ai ? (
        <p className="mt-3">
          <span className="text-muted">AI second opinion ({s.ai.model}): </span>
          <span className={s.ai.action === "BUY" && s.ai.status === "accepted" ? "text-up" : "text-brass"}>
            {s.ai.action}
            {s.ai.confidence !== null ? ` ${s.ai.confidence}/100` : ""}
          </span>
          {s.ai.summary ? <span className="text-muted"> · {s.ai.summary}</span> : null}
        </p>
      ) : null}
      <div className="mt-3 flex flex-wrap gap-x-6 gap-y-2">
        <Link href={journalHref(s)} className="underline decoration-faint underline-offset-4 hover:decoration-paper">
          I took this trade: record it in the journal
        </Link>
        <button
          type="button"
          aria-expanded={history}
          className="text-muted underline decoration-faint underline-offset-4 hover:text-paper"
          onClick={() => setHistory((x) => !x)}
        >
          {history ? "Hide history" : "History"}
        </button>
      </div>
      {history ? <Events id={s.id} /> : null}
    </article>
  );
}

/* ------------------------------------------------------------------------------------- results */
function Results({ stats, names }: { stats: Record<string, SignalStats>; names: Record<string, string> }) {
  const rows = Object.entries(stats);
  if (!rows.length) return null;
  return (
    <div className="overflow-x-auto">
      <table className="grid-table">
        <thead>
          <tr>
            <th>Strategy</th>
            <th className="r">Signals</th>
            <th className="r">Open</th>
            <th className="r">Closed</th>
            <th className="r">Won</th>
            <th className="r">Average R</th>
            <th className="r">Total R</th>
          </tr>
        </thead>
        <tbody className="num">
          {rows.map(([k, s]) => {
            const avg = signed(s.avg_r, "", 2);
            const total = signed(s.total_r, "", 2);
            return (
              <tr key={k}>
                <td>{names[k] ?? k}</td>
                <td className="r">{s.signals}</td>
                <td className="r">{s.open}</td>
                <td className="r">{s.closed}</td>
                <td className="r">{s.win_rate_pct !== null ? `${s.win_rate_pct}%` : "—"}</td>
                <td className={`r ${avg.cls}`}>{avg.text}</td>
                <td className={`r ${total.cls}`}>{total.text}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function History({ list }: { list: LiveSignal[] }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!list.length) return <Empty>No signal has closed yet.</Empty>;
  return (
    <div className="max-h-[32rem] overflow-auto">
      <table className="grid-table">
        <thead>
          <tr>
            <th>Signal</th>
            <th>Pair</th>
            <th>Strategy</th>
            <th>Ended</th>
            <th className="r">Entry</th>
            <th className="r">Result</th>
            <th className="r">R</th>
            <th>Closed</th>
          </tr>
        </thead>
        <tbody className="num">
          {list.map((s) => {
            const res = signed(s.result_pct, "%");
            const r = signed(s.result_r, "", 2);
            return (
              <tr
                key={s.id}
                className="cursor-pointer"
                onClick={() => setOpen(open === s.id ? null : s.id)}
                aria-expanded={open === s.id}
              >
                <td>{when(s.data_as_of)}</td>
                <td>
                  {s.symbol}
                  {s.market === "futures" ? (
                    <span className={s.side === "short" ? "text-down" : "text-up"}> · {s.side}</span>
                  ) : null}
                </td>
                <td className="text-muted">{s.strategy_name}</td>
                <td>
                  {STATE_WORDS[s.state]}
                  {s.targets_hit.length ? (
                    <span className="text-muted"> · {s.targets_hit.join(", ").toUpperCase()}</span>
                  ) : null}
                </td>
                <td className="r">{px(s.entry_price)}</td>
                <td className={`r ${res.cls}`}>{res.text}</td>
                <td className={`r ${r.cls}`}>{r.text}</td>
                <td>{when(s.closed_at)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {open !== null ? (
        <div className="mt-3 border-l-2 border-rule-strong pl-4">
          <Events id={open} />
        </div>
      ) : null}
    </div>
  );
}

/* --------------------------------------------------------------------------------- live strategies */
function StrategyRow({ s, presets, onSaved }: { s: LiveStrategy; presets: Record<string, string>; onSaved: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const current = Object.entries(presets).find(([, label]) => label === s.exit_plan_label)?.[0] ?? "custom";

  const save = async (change: Partial<LiveStrategy> & { preset?: string }) => {
    setBusy(true);
    setError(null);
    const next = { ...s, ...change };
    try {
      await apiSend("PUT", `live/strategies/${s.key}`, {
        enabled: next.enabled,
        market: next.market,
        paper_trading: next.paper_trading,
        ai_second_opinion: next.ai_second_opinion,
        alerts: next.alerts,
        ...(change.preset ? { preset: change.preset } : {}),
      });
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save.");
    } finally {
      setBusy(false);
    }
  };
  const box = (key: "enabled" | "paper_trading" | "ai_second_opinion" | "alerts", label: string) => (
    <td className="r">
      <input
        type="checkbox"
        aria-label={`${label}: ${s.name}`}
        checked={s[key]}
        disabled={busy}
        onChange={(e) => void save({ [key]: e.target.checked })}
      />
    </td>
  );
  return (
    <>
      <tr className={s.enabled ? "" : "text-muted"}>
        <td>
          {s.name} <span className="text-faint">v{s.version}</span>
        </td>
        <td>{s.entry_timeframe}</td>
        <td>
          {s.markets.length > 1 ? (
            <select
              aria-label={`Market: ${s.name}`}
              value={s.market}
              disabled={busy}
              onChange={(e) => void save({ market: e.target.value as LiveStrategy["market"] })}
              className="rounded-sm border border-rule-strong bg-panel px-2 py-1"
            >
              <option value="spot">Spot</option>
              <option value="futures">Futures</option>
            </select>
          ) : (
            <span className="text-down">Futures, short</span>
          )}
        </td>
        {box("enabled", "Watch the market")}
        <td>
          <select
            aria-label={`Exit plan: ${s.name}`}
            value={current}
            disabled={busy}
            onChange={(e) => void save({ preset: e.target.value })}
            className="rounded-sm border border-rule-strong bg-panel px-2 py-1"
          >
            {presetKeys(presets).map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
            {current === "custom" ? <option value="custom">custom</option> : null}
          </select>
          <span className="ml-2 text-xs text-faint">{s.exit_plan_label}</span>
        </td>
        {box("paper_trading", "Paper trade")}
        {box("ai_second_opinion", "Ask the AI")}
        {box("alerts", "Telegram")}
      </tr>
      {error ? (
        <tr>
          <td colSpan={8} className="text-down" style={{ whiteSpace: "normal" }}>
            {error}
          </td>
        </tr>
      ) : null}
    </>
  );
}

function LiveStrategies({ data, onSaved }: { data: LiveStrategiesResponse; onSaved: () => void }) {
  return (
    <div className="space-y-3">
      <div className="overflow-x-auto">
        <table className="grid-table">
          <thead>
            <tr>
              <th>Strategy</th>
              <th>Entries on</th>
              <th>Market</th>
              <th className="r">Watch</th>
              <th>Exit plan</th>
              <th className="r">Paper trade</th>
              <th className="r">Ask the AI</th>
              <th className="r">Telegram</th>
            </tr>
          </thead>
          <tbody>
            {data.strategies.map((s) => (
              <StrategyRow key={s.key} s={s} presets={data.presets} onSaved={onSaved} />
            ))}
          </tbody>
        </table>
      </div>
      <p className="max-w-prose text-xs text-faint">
        On futures, every signal comes with a leverage recommendation, margin and an estimated liquidation price;
        paper trades are filled on futures candles with futures fees and funding. Switch on only a strategy whose
        walk-forward backtest (on the same market), with the last 6 months kept unseen, stayed above zero
        after costs. Paper trades enter at the next 15m open with your fee and slippage settings, follow the exit
        plan exactly, and appear under Paper trades in the journal. Asking the AI uses one of your daily AI requests
        per signal.
      </p>
    </div>
  );
}

/* ---------------------------------------------------------------------------------------- telegram */
function Telegram({ a, onSaved }: { a: AlertSettings; onSaved: () => void }) {
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const run = async (fn: () => Promise<string>) => {
    setBusy(true);
    setMsg(null);
    try {
      setMsg({ tone: "ok", text: await fn() });
      onSaved();
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Something went wrong." });
    } finally {
      setBusy(false);
    }
  };
  const put = (body: Record<string, unknown>) =>
    apiSend<AlertSettings>("PUT", "alerts/telegram", {
      enabled: a.enabled,
      notify_signals: a.notify_signals,
      notify_exits: a.notify_exits,
      ...body,
    });

  if (!a.encryption_ready) {
    return (
      <ErrorNote
        message="The server cannot store a bot token yet."
        hint="Set AI_KEY_ENCRYPTION_SECRET (32+ characters) in the engine's .env and restart; the VPS installer does this for you."
      />
    );
  }
  return (
    <div className="space-y-5">
      <ol className="max-w-prose list-decimal space-y-4 pl-5">
        <li>
          <p>
            In Telegram, open <span className="text-paper">@BotFather</span>, send <span className="num">/newbot</span>{" "}
            and follow the steps. Paste the token it gives you.
          </p>
          <form
            className="mt-2 flex flex-wrap items-end gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                await put({ token: token.trim(), enabled: false });
                setToken("");
                return "Bot token saved, encrypted on your server. Next: step 2.";
              });
            }}
          >
            <Field
              className="w-80"
              label={a.telegram_configured ? `Bot token ••••${a.token_hint} saved (paste to replace)` : "Bot token"}
              type="password"
              autoComplete="off"
              spellCheck={false}
              placeholder="123456789:AA..."
              value={token}
              onChange={(e) => setToken(e.target.value)}
            />
            <Button type="submit" disabled={busy || !token.trim()}>
              Save token
            </Button>
          </form>
        </li>
        <li>
          <p>Open your new bot in Telegram and send it any message, for example /start. Then:</p>
          <div className="mt-2 flex flex-wrap items-center gap-3">
            <Button
              variant="quiet"
              disabled={busy || !a.telegram_configured}
              onClick={() =>
                void run(async () => {
                  const res = await apiSend<AlertSettings>("POST", "alerts/telegram/detect-chat");
                  await put({ enabled: true, chat_id: res.chat_id });
                  return `Connected to ${res.chat_name || "your chat"}. Alerts are on.`;
                })
              }
            >
              Find my chat
            </Button>
            {a.chat_id ? <span className="num text-muted">Chat {a.chat_id}</span> : null}
          </div>
        </li>
        <li>
          <p>Choose what to receive, then send a test.</p>
          <div className="mt-2 flex flex-wrap gap-x-6 gap-y-2">
            {(
              [
                ["enabled", "Send alerts"],
                ["notify_signals", "New signals"],
                ["notify_exits", "Entries, targets and exits"],
              ] as const
            ).map(([k, label]) => (
              <label key={k} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={a[k]}
                  disabled={busy || !a.telegram_configured}
                  onChange={(e) => void run(async () => (await put({ [k]: e.target.checked }), "Saved."))}
                />
                {label}
              </label>
            ))}
          </div>
          <div className="mt-3 flex flex-wrap gap-3">
            <Button
              variant="quiet"
              disabled={busy || !a.chat_id}
              onClick={() =>
                void run(async () => {
                  await apiSend("POST", "alerts/telegram/test");
                  return "Test message sent. Check Telegram.";
                })
              }
            >
              Send a test message
            </Button>
            {a.telegram_configured ? (
              <Button
                variant="danger"
                disabled={busy}
                onClick={() => {
                  if (!window.confirm("Remove the bot token and stop Telegram alerts?")) return;
                  void run(async () => {
                    await apiSend("DELETE", "alerts/telegram");
                    return "Telegram disconnected.";
                  });
                }}
              >
                Disconnect
              </Button>
            ) : null}
          </div>
        </li>
      </ol>
      {msg ? <Message tone={msg.tone}>{msg.text}</Message> : null}
    </div>
  );
}

/* -------------------------------------------------------------------------------------------- page */
export function SignalsView() {
  const signals = useApi<SignalList>("signals?limit=200", 15_000);
  const live = useApi<LiveStrategiesResponse>("live/strategies", 30_000);
  const alerts = useApi<AlertSettings>("alerts/settings");
  const list = signals.data?.signals ?? [];
  const open = list.filter((s) => !["COMPLETED", "STOPPED", "EXPIRED"].includes(s.state));
  const closed = list.filter((s) => ["COMPLETED", "STOPPED", "EXPIRED"].includes(s.state));
  const names = Object.fromEntries((live.data?.strategies ?? []).map((s) => [s.key, s.name]));
  const watching = (live.data?.strategies ?? []).filter((s) => s.enabled);

  return (
    <div className="space-y-12">
      <PageHeader title="Trading signals">{live.data ? <EngineStatus engine={live.data.engine} /> : null}</PageHeader>
      {signals.error ? <ErrorNote message={signals.error} /> : null}

      <section aria-labelledby="open-heading" className="space-y-5">
        <h2 id="open-heading" className="heading border-b border-rule pb-2">
          Open signals {open.length ? <span className="text-muted">{open.length}</span> : null}
        </h2>
        {signals.loading && !signals.data ? <Loading /> : null}
        {signals.data && !open.length ? (
          <Empty>
            {watching.length
              ? `Watching ${watching.map((s) => s.name).join(", ")} on every closed candle. Nothing qualifies right now.`
              : "No strategy is switched on yet. Pick one under Live strategies below."}
          </Empty>
        ) : null}
        <div className="space-y-8">
          {open.map((s) => (
            <OpenSignal key={s.id} s={s} />
          ))}
        </div>
        <p className="max-w-prose text-xs text-faint">
          A signal means every rule of the strategy passed on a closed candle; it is not a forecast. Valtrixo never
          places orders: the trade is yours to make on Binance.
        </p>
      </section>

      {signals.data && Object.keys(signals.data.stats).length ? (
        <section aria-labelledby="results-heading" className="space-y-3">
          <h2 id="results-heading" className="heading border-b border-rule pb-2">
            Results so far
          </h2>
          <Results stats={signals.data.stats} names={names} />
          <p className="text-xs text-faint">
            From paper fills after costs. Judge a strategy after 30 or more closed signals, not after a lucky week.{" "}
            <Link
              href="/journal?paper=1"
              className="underline decoration-faint underline-offset-4 hover:decoration-paper"
            >
              Paper trades in the journal
            </Link>
          </p>
        </section>
      ) : null}

      <section aria-labelledby="live-heading" className="space-y-3">
        <h2 id="live-heading" className="heading border-b border-rule pb-2">
          Live strategies
        </h2>
        {live.error ? <ErrorNote message={live.error} /> : null}
        {live.data ? <LiveStrategies data={live.data} onSaved={live.reload} /> : <Loading />}
      </section>

      <section aria-labelledby="history-heading" className="space-y-3">
        <h2 id="history-heading" className="heading border-b border-rule pb-2">
          History
        </h2>
        {signals.data ? <History list={closed} /> : null}
      </section>

      <section aria-labelledby="tg-heading" className="space-y-3">
        <h2 id="tg-heading" className="heading border-b border-rule pb-2">
          Telegram alerts
        </h2>
        {alerts.error ? <ErrorNote message={alerts.error} /> : null}
        {alerts.data ? <Telegram a={alerts.data} onSaved={alerts.reload} /> : null}
      </section>
    </div>
  );
}
