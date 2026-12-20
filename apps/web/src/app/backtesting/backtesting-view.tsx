"use client";

import { useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";

import { EquityChart } from "@/components/EquityChart";
import { Button, Field, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { apiSend } from "@/lib/send";
import type {
  Asset,
  BacktestDetail,
  BacktestMetrics,
  BacktestRunSummary,
  ExitPlan,
  StrategiesResponse,
} from "@/lib/types";
import { useApi } from "@/lib/useApi";

const MODES: Record<string, { label: string; help: string }> = {
  historical: { label: "Single test", help: "One run with the exit plan below." },
  grid: {
    label: "Try many stop/target %",
    help: "Runs every combination and picks the best. Optimistic: the winner is chosen on the same data.",
  },
  out_of_sample: {
    label: "Pick %, then check on unseen data",
    help: "Chooses the best combination on the first 70% of the period and reports only the last 30%.",
  },
  walk_forward: {
    label: "Walk-forward (most honest)",
    help: "Repeatedly chooses on past slices and trades the next one. Every reported trade used settings picked before it.",
  },
};
const EXIT_LABELS: Record<string, string> = {
  stop: "Stop loss",
  breakeven: "Stop at entry after TP1",
  trail: "Trailing stop",
  time: "Time limit",
  end: "End of test",
  data_end: "Data ended",
  tp1: "TP1 (all sold)",
  tp2: "TP2",
  tp3: "TP3",
};

const isoDay = (d: Date) => d.toISOString().slice(0, 10);
const num = (v: string) => Number(v.trim().replace(",", "."));
/** Amounts may be typed with thousands separators ("1.000" or "1,000" for one thousand). */
const amount = (v: string) => {
  const t = v.trim().replace(/\s/g, "");
  return /^\d{1,3}([.,]\d{3})+$/.test(t) ? Number(t.replace(/[.,]/g, "")) : num(t);
};
const list = (v: string): (number | null)[] =>
  v
    .split(/[,\s]+/)
    .filter(Boolean)
    .map((x) => (/^(none|off|-)$/i.test(x) ? null : num(x)));

function fmt(v: number | null | undefined, suffix = "", digits = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return `${v.toFixed(digits)}${suffix}`;
}
function signed(v: number | null | undefined, suffix = "%"): { text: string; cls: string } {
  if (v === null || v === undefined) return { text: "—", cls: "" };
  return { text: `${v > 0 ? "+" : ""}${v.toFixed(2)}${suffix}`, cls: v > 0 ? "text-up" : v < 0 ? "text-down" : "" };
}
/** Simulated fill prices carry float noise; show them like an exchange would (7 significant digits). */
function px(v: string | null): string {
  if (v === null) return "—";
  return Number(v).toLocaleString(undefined, { maximumSignificantDigits: 7 });
}
function day(iso: string | number): string {
  return new Date(iso).toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" });
}
function when(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

/* -------------------------------------------------------------------------------------------- form */
interface Draft {
  strategy: string;
  symbols: string;
  start: string;
  end: string;
  mode: string;
  preset: string;
  stop: string;
  tp1: string;
  tp1Sell: string;
  tp2: string;
  tp2Sell: string;
  trail: string;
  hold: string;
  equity: string;
  risk: string;
  positions: string;
  fee: string;
  slippage: string;
  spread: string;
  gridStops: string;
  gridTp1: string;
  gridTrail: string;
  gridHold: string;
}

function planToDraft(p: ExitPlan): Partial<Draft> {
  const pc = (x: number) => String(+(x * 100).toFixed(4));
  return {
    stop: pc(p.stop_pct),
    tp1: p.take_profits[0] ? pc(p.take_profits[0].pct) : "",
    tp1Sell: p.take_profits[0] ? pc(p.take_profits[0].fraction) : "",
    tp2: p.take_profits[1] ? pc(p.take_profits[1].pct) : "",
    tp2Sell: p.take_profits[1] ? pc(p.take_profits[1].fraction) : "",
    trail: p.trail_pct ? pc(p.trail_pct) : "",
    hold: String(p.max_hold_hours),
  };
}

function NewRun({ meta, onQueued }: { meta: StrategiesResponse; onQueued: (id: number) => void }) {
  const params = useSearchParams();
  const assets = useApi<Asset[]>("market/assets?universe_only=true");
  const today = new Date();
  const [d, setD] = useState<Draft>(() => ({
    strategy: params.get("strategy") ?? meta.strategies[0]?.key ?? "pullback",
    symbols: "BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT",
    start: isoDay(new Date(today.getTime() - 365 * 86_400_000)),
    end: isoDay(new Date(today.getTime() - 86_400_000)),
    mode: "historical",
    preset: "standard",
    ...(planToDraft(meta.presets.standard) as Required<Pick<Draft, "stop" | "tp1" | "tp1Sell" | "tp2" | "tp2Sell" | "trail" | "hold">>),
    equity: "1000",
    risk: "1",
    positions: "3",
    fee: "0.1",
    slippage: "5",
    spread: "2",
    gridStops: (meta.default_grid.stop_pcts ?? []).map((x) => (x === null ? "none" : +(x * 100).toFixed(2))).join(", "),
    gridTp1: (meta.default_grid.tp1_pcts ?? []).map((x) => (x === null ? "none" : +(x * 100).toFixed(2))).join(", "),
    gridTrail: (meta.default_grid.trail_pcts ?? []).map((x) => (x === null ? "none" : +(x * 100).toFixed(2))).join(", "),
    gridHold: (meta.default_grid.max_hold_hours ?? []).join(", "),
  }));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof Draft) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setD((x) => ({ ...x, [k]: e.target.value }));

  const choosePreset = (key: string) => {
    setD((x) => ({ ...x, preset: key, ...(key !== "custom" && meta.presets[key] ? planToDraft(meta.presets[key]) : {}) }));
  };

  const submit = async () => {
    setError(null);
    const symbols = d.symbols.split(/[,\s]+/).map((s) => s.trim().toUpperCase()).filter(Boolean);
    const tps = [
      [d.tp1, d.tp1Sell],
      [d.tp2, d.tp2Sell],
    ]
      .filter(([p]) => p.trim())
      .map(([p, f]) => ({ pct: num(p) / 100, fraction: num(f) / 100 }));
    const body: Record<string, unknown> = {
      strategy: d.strategy,
      symbols,
      start: d.start,
      end: d.end,
      mode: d.mode,
      risk: {
        initial_equity: amount(d.equity),
        risk_per_trade_pct: num(d.risk),
        max_open_positions: num(d.positions),
        fee_rate_pct: num(d.fee),
        slippage_bps: num(d.slippage),
        spread_bps: num(d.spread),
      },
    };
    if (d.preset === "custom") {
      body.preset = null;
      body.exit_plan = {
        stop_pct: num(d.stop) / 100,
        take_profits: tps,
        trail_pct: d.trail.trim() ? num(d.trail) / 100 : null,
        breakeven_after_tp1: true,
        max_hold_hours: num(d.hold),
      };
    } else body.preset = d.preset;
    if (d.mode !== "historical") {
      body.grid = {
        stop_pcts: list(d.gridStops).map((x) => (x === null ? null : x / 100)),
        tp1_pcts: list(d.gridTp1).map((x) => (x === null ? null : x / 100)),
        trail_pcts: list(d.gridTrail).map((x) => (x === null ? null : x / 100)),
        max_hold_hours: list(d.gridHold),
      };
    }
    setBusy(true);
    try {
      const run = await apiSend<BacktestRunSummary>("POST", "backtest/run", body);
      onQueued(run.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start the backtest.");
    } finally {
      setBusy(false);
    }
  };

  const select = "mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5";
  return (
    <form
      className="space-y-5"
      onSubmit={(e) => {
        e.preventDefault();
        void submit();
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block">
          <span className="block text-muted">Strategy</span>
          <select value={d.strategy} onChange={set("strategy")} className={select}>
            {meta.strategies.map((s) => (
              <option key={s.key} value={s.key}>
                {s.name} v{s.version}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="block text-muted">Method</span>
          <select value={d.mode} onChange={set("mode")} className={select}>
            {Object.entries(MODES).map(([k, m]) => (
              <option key={k} value={k}>
                {m.label}
              </option>
            ))}
          </select>
        </label>
      </div>
      <p className="text-muted">{MODES[d.mode].help}</p>
      <div>
        <Field label="Pairs" value={d.symbols} onChange={set("symbols")} hint="Binance Spot USDT pairs, separated by commas." />
        {assets.data?.length ? (
          <button
            type="button"
            className="mt-1 text-xs text-muted underline decoration-faint underline-offset-4 hover:text-paper"
            onClick={() => setD((x) => ({ ...x, symbols: (assets.data ?? []).map((a) => a.symbol).join(", ") }))}
          >
            Use the scanner&apos;s current {assets.data.length} pairs (today&apos;s winners: results look better than reality)
          </button>
        ) : null}
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="From" type="date" value={d.start} onChange={set("start")} />
        <Field label="To" type="date" value={d.end} onChange={set("end")} />
      </div>

      <fieldset className="space-y-3">
        <legend className="font-semibold">{d.mode === "historical" ? "Exit plan" : "Exit plan if no combination qualifies"}</legend>
        <div className="flex flex-wrap gap-2">
          {[...Object.keys(meta.presets), "custom"].map((k) => (
            <button
              key={k}
              type="button"
              aria-pressed={d.preset === k}
              onClick={() => choosePreset(k)}
              className={`rounded-sm border px-2.5 py-1 capitalize ${d.preset === k ? "border-paper text-paper" : "border-rule-strong text-muted hover:text-paper"}`}
            >
              {k}
            </button>
          ))}
        </div>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Field label="Stop" suffix="%" value={d.stop} onChange={set("stop")} disabled={d.preset !== "custom"} />
          <Field label="TP1" suffix="%" value={d.tp1} onChange={set("tp1")} disabled={d.preset !== "custom"} />
          <Field label="Sell at TP1" suffix="%" value={d.tp1Sell} onChange={set("tp1Sell")} disabled={d.preset !== "custom"} />
          <Field label="TP2" suffix="%" value={d.tp2} onChange={set("tp2")} disabled={d.preset !== "custom"} />
          <Field label="Sell at TP2" suffix="%" value={d.tp2Sell} onChange={set("tp2Sell")} disabled={d.preset !== "custom"} />
          <Field label="Trail the rest" suffix="%" value={d.trail} onChange={set("trail")} disabled={d.preset !== "custom"} placeholder="off" />
          <Field label="Hold at most" suffix="h" value={d.hold} onChange={set("hold")} disabled={d.preset !== "custom"} />
        </div>
        <p className="text-xs text-faint">After TP1 fills, the stop moves to the entry price.</p>
      </fieldset>

      {d.mode !== "historical" ? (
        <fieldset className="space-y-3">
          <legend className="font-semibold">Percentages to try</legend>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Stops" suffix="%" value={d.gridStops} onChange={set("gridStops")} />
            <Field label="TP1" suffix="%" value={d.gridTp1} onChange={set("gridTp1")} hint="TP2 is set to twice TP1." />
            <Field label="Trailing" suffix="%" value={d.gridTrail} onChange={set("gridTrail")} hint="'none' for no trailing stop." />
            <Field label="Hold at most" suffix="h" value={d.gridHold} onChange={set("gridHold")} />
          </div>
        </fieldset>
      ) : null}

      <fieldset className="space-y-3">
        <legend className="font-semibold">Account and costs</legend>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          <Field
            label="Starting balance"
            suffix="USDT"
            value={d.equity}
            onChange={set("equity")}
            hint={Number.isFinite(amount(d.equity)) ? `= ${amount(d.equity).toLocaleString()} USDT` : "Enter a number"}
          />
          <Field label="Risk per trade" suffix="%" value={d.risk} onChange={set("risk")} />
          <Field label="Open trades at most" value={d.positions} onChange={set("positions")} />
          <Field label="Fee per side" suffix="%" value={d.fee} onChange={set("fee")} />
          <Field label="Slippage per side" suffix="bps" value={d.slippage} onChange={set("slippage")} />
          <Field label="Spread" suffix="bps" value={d.spread} onChange={set("spread")} />
        </div>
      </fieldset>
      <Button type="submit" disabled={busy}>
        {busy ? "Starting…" : "Run backtest"}
      </Button>
      {error ? <Message tone="error">{error}</Message> : null}
      <p className="text-xs text-faint">
        History is downloaded from Binance&apos;s public archive by the worker and checked against its published
        checksums. Each run also loads {meta.warmup_days} days before the start so indicators are ready.
      </p>
    </form>
  );
}

/* ------------------------------------------------------------------------------------------ results */
function Headline({ m }: { m: BacktestMetrics }) {
  const ret = signed(m.total_return_pct);
  const items: [string, string, string?][] = [
    ["Net result", ret.text, ret.cls],
    ["Trades", String(m.trades)],
    ["Win rate", fmt(m.win_rate_pct, "%", 1)],
    ["Profit factor", fmt(m.profit_factor)],
    ["Average R", fmt(m.expectancy_r)],
    ["Avg per trade", signed(m.expectancy_pct).text, signed(m.expectancy_pct).cls],
    ["Max drawdown", fmt(m.max_drawdown_pct, "%", 1), "text-down"],
    ["Average hold", fmt(m.avg_hold_hours, " h", 1)],
    ["Avg win / loss", `${signed(m.avg_win_pct).text} / ${signed(m.avg_loss_pct).text}`],
    ["Losses in a row", String(m.max_consecutive_losses)],
    ["Fees + slippage", `${fmt((m.total_fees ?? 0) + (m.total_slippage ?? 0))} USDT`],
    ["Sharpe", fmt(m.sharpe)],
  ];
  return (
    <dl className="grid grid-cols-2 gap-x-8 gap-y-4 sm:grid-cols-4">
      {items.map(([k, v, cls]) => (
        <div key={k}>
          <dt className="text-muted">{k}</dt>
          <dd className={`num mt-0.5 text-md ${cls ?? ""}`}>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

function planLabel(p: ExitPlan): string {
  const pc = (x: number) => `${+(x * 100).toFixed(2)}%`;
  const tps = p.take_profits.map((t) => `+${pc(t.pct)} sell ${pc(t.fraction)}`).join(", ");
  return `stop −${pc(p.stop_pct)}${tps ? `, ${tps}` : ""}${p.trail_pct ? `, trail ${pc(p.trail_pct)}` : ""}, max ${p.max_hold_hours} h`;
}

function SettingsUsed({ c }: { c: NonNullable<BacktestDetail["report"]>["config"] }) {
  if (!c) return null;
  return (
    <dl className="grid grid-cols-1 gap-x-8 gap-y-1 sm:grid-cols-[9rem_1fr]">
      <dt className="text-muted">Exit plan</dt>
      <dd>{planLabel(c.exit_plan)}</dd>
      <dt className="text-muted">Account</dt>
      <dd className="num">
        {c.initial_equity.toLocaleString()} USDT, risk {c.risk_per_trade_pct}% per trade, at most {c.max_open_positions} open
      </dd>
      <dt className="text-muted">Costs</dt>
      <dd className="num">
        fee {c.fee_rate_pct}% per side, slippage {c.slippage_bps} bps, spread {c.spread_bps} bps; minimum order {c.min_notional} USDT
      </dd>
    </dl>
  );
}

function Signals({ m }: { m: BacktestMetrics }) {
  const skipped = Object.entries(m.skipped_signals ?? {});
  if (m.signals_found === undefined && !skipped.length) return null;
  return (
    <div className="min-w-0 overflow-x-auto">
      <h4 className="font-semibold">Signals</h4>
      <table className="grid-table mt-2">
        <tbody className="num">
          <tr>
            <td>Entry signals found</td>
            <td className="r">{m.signals_found ?? "—"}</td>
          </tr>
          <tr>
            <td>Traded</td>
            <td className="r">{m.trades}</td>
          </tr>
          {skipped.map(([k, v]) => (
            <tr key={k}>
              <td className="text-muted" style={{ whiteSpace: "normal" }}>
                Skipped: {k}
              </td>
              <td className="r">{v}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Detail({ id }: { id: number }) {
  const res = useApi<BacktestDetail>(`backtest/results/${id}?trades_limit=500`);
  const [allTrades, setAllTrades] = useState(false);
  if (res.loading && !res.data) return <Loading />;
  if (res.error) return <ErrorNote message={res.error} />;
  const r = res.data;
  if (!r) return null;
  if (r.status === "failed") return <ErrorNote message="This backtest failed." hint={r.error} />;
  if (!r.metrics) return <Empty>{r.progress ?? "Waiting for the worker"}…</Empty>;
  const m = r.metrics;
  const rep = r.report ?? {};
  const equity = Number((r.parameters.risk as Record<string, number> | undefined)?.initial_equity ?? 1000);
  const trades = allTrades ? r.trades : r.trades.slice(-50).reverse();

  return (
    <div className="space-y-8">
      <div>
        <h3 className="heading">
          {r.strategy} v{r.strategy_version} · {MODES[r.mode]?.label ?? r.mode}
        </h3>
        <p className="mt-1 text-muted">
          {r.symbols.join(", ")} · {day(r.period_start)} to {day(new Date(r.period_end).getTime() - 1)}
          {rep.chosen_label ? ` · chosen: ${rep.chosen_label}` : ""}
        </p>
      </div>
      {[...m.warnings, ...(rep.notes ?? [])].length ? (
        <div className="space-y-1">
          {m.warnings.map((w) => (
            <Message key={w} tone="warn">
              {w}
            </Message>
          ))}
          {(rep.notes ?? []).map((n) => (
            <p key={n} className="text-muted">
              {n}
            </p>
          ))}
        </div>
      ) : null}
      <SettingsUsed c={rep.config} />
      <Headline m={m} />
      {m.trades > 0 && r.equity_curve.length ? <EquityChart points={r.equity_curve} start={equity} /> : null}

      <div className="grid grid-cols-1 gap-8 md:grid-cols-2">
        <Signals m={m} />
        <div className="min-w-0 overflow-x-auto">
          <h4 className="font-semibold">How trades ended</h4>
          <table className="grid-table mt-2">
            <tbody className="num">
              {Object.entries(m.exit_reasons).map(([k, v]) => (
                <tr key={k}>
                  <td>{EXIT_LABELS[k] ?? k}</td>
                  <td className="r">{v}</td>
                  <td className="r text-muted">{fmt((v / Math.max(m.trades, 1)) * 100, "%", 0)}</td>
                </tr>
              ))}
              {Object.entries(m.target_hit_rate_pct).map(([k, v]) => (
                <tr key={k}>
                  <td>{k.toUpperCase()} reached</td>
                  <td className="r" colSpan={2}>
                    {fmt(v, "%", 1)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="min-w-0 overflow-x-auto">
          <h4 className="font-semibold">By pair</h4>
          <table className="grid-table mt-2">
            <thead>
              <tr>
                <th>Pair</th>
                <th className="r">Trades</th>
                <th className="r">Win rate</th>
                <th className="r">P/L USDT</th>
              </tr>
            </thead>
            <tbody className="num">
              {Object.entries(m.by_symbol).map(([k, s]) => (
                <tr key={k}>
                  <td>{k}</td>
                  <td className="r">{s.trades}</td>
                  <td className="r">{fmt(s.win_rate_pct, "%", 0)}</td>
                  <td className={`r ${signed(s.pnl, "").cls}`}>{signed(s.pnl, "").text}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {rep.grid?.length ? (
        <div>
          <h4 className="font-semibold">Every combination tried (best first)</h4>
          <div className="mt-2 max-h-80 overflow-auto">
            <table className="grid-table">
              <thead>
                <tr>
                  <th>Exit plan</th>
                  <th className="r">Trades</th>
                  <th className="r">Win rate</th>
                  <th className="r">Avg R</th>
                  <th className="r">Return</th>
                  <th className="r">Max DD</th>
                </tr>
              </thead>
              <tbody className="num">
                {rep.grid.map((g) => (
                  <tr key={g.label}>
                    <td>{g.label}</td>
                    <td className="r">{g.metrics.trades}</td>
                    <td className="r">{fmt(g.metrics.win_rate_pct, "%", 1)}</td>
                    <td className="r">{fmt(g.metrics.expectancy_r)}</td>
                    <td className={`r ${signed(g.metrics.total_return_pct).cls}`}>{signed(g.metrics.total_return_pct).text}</td>
                    <td className="r">{fmt(g.metrics.max_drawdown_pct, "%", 1)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}

      {rep.folds?.length ? (
        <div>
          <h4 className="font-semibold">Walk-forward slices</h4>
          <div className="mt-2 overflow-x-auto">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Slice</th>
                <th>Traded</th>
                <th>Chosen on the slices before</th>
                <th className="r">Trades</th>
                <th className="r">Avg R</th>
                <th className="r">Return</th>
              </tr>
            </thead>
            <tbody className="num">
              {rep.folds.map((f) => (
                <tr key={f.fold}>
                  <td>{f.fold}</td>
                  <td>
                    {day(f.test_start_ms)} to {day(f.test_end_ms - 1)}
                  </td>
                  <td className={f.ranked ? "" : "text-brass"}>{f.chosen_label}</td>
                  <td className="r">{f.test.trades}</td>
                  <td className="r">{fmt(f.test.expectancy_r)}</td>
                  <td className={`r ${signed(f.test.total_return_pct).cls}`}>{signed(f.test.total_return_pct).text}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        </div>
      ) : null}

      <div>
        <div className="flex items-baseline justify-between">
          <h4 className="font-semibold">
            Trades {allTrades ? `(first ${r.trades.length} of ${r.trades_total})` : `(latest ${trades.length} of ${r.trades_total})`}
          </h4>
          {r.trades.length > 50 ? (
            <button type="button" className="text-muted underline underline-offset-4 hover:text-paper" onClick={() => setAllTrades((x) => !x)}>
              {allTrades ? "Show latest 50" : "Show more"}
            </button>
          ) : null}
        </div>
        <div className="mt-2 max-h-[28rem] overflow-auto">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Pair</th>
                <th>Entry</th>
                <th className="r">Entry price</th>
                <th>Exit</th>
                <th className="r">Avg exit</th>
                <th>Ended by</th>
                <th className="r">Result</th>
                <th className="r">R</th>
                <th className="r">Held</th>
              </tr>
            </thead>
            <tbody className="num">
              {trades.map((t) => {
                const s = signed(t.details.pnl_pct);
                return (
                  <tr key={`${t.symbol}-${t.entry_time}`} title={t.details.reasons.join("\n")}>
                    <td>{t.symbol}</td>
                    <td>{when(t.entry_time)}</td>
                    <td className="r">{px(t.entry_price)}</td>
                    <td>{when(t.exit_time)}</td>
                    <td className="r">{px(t.exit_price)}</td>
                    <td>
                      {EXIT_LABELS[t.exit_reason ?? ""] ?? t.exit_reason}
                      {t.details.targets_hit.length ? <span className="text-muted"> · {t.details.targets_hit.join(", ").toUpperCase()}</span> : null}
                    </td>
                    <td className={`r ${s.cls}`}>{s.text}</td>
                    <td className="r">{Number(t.r_multiple).toFixed(2)}</td>
                    <td className="r">{t.details.hold_hours.toFixed(1)} h</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
      <p className="text-xs text-faint">
        Data fingerprint {r.data_fingerprint?.slice(0, 16)}… · fills at the next 15m open with slippage and half
        the spread; if a candle touches both the stop and a target, the stop is assumed first.
      </p>
    </div>
  );
}

function Runs({ runs, selected, onSelect, onDeleted }: {
  runs: BacktestRunSummary[];
  selected: number | null;
  onSelect: (id: number) => void;
  onDeleted: () => void;
}) {
  if (!runs.length) return <Empty>No backtests yet. Set one up on the left.</Empty>;
  const remove = async (id: number) => {
    if (!window.confirm(`Delete backtest #${id}?`)) return;
    try {
      await apiSend("DELETE", `backtest/runs/${id}`);
      onDeleted();
    } catch (err) {
      window.alert(err instanceof Error ? err.message : "Could not delete.");
    }
  };
  return (
    <div className="max-h-96 overflow-auto">
      <table className="grid-table">
        <thead>
          <tr>
            <th>#</th>
            <th>Strategy</th>
            <th>Method</th>
            <th>Pairs</th>
            <th>Status</th>
            <th className="r">Trades</th>
            <th className="r">Return</th>
            <th className="r">Avg R</th>
            <th />
          </tr>
        </thead>
        <tbody className="num">
          {runs.map((r) => {
            const ret = signed(r.headline?.total_return_pct);
            return (
              <tr key={r.id} aria-selected={selected === r.id} className={`cursor-pointer ${selected === r.id ? "bg-panel" : ""}`} onClick={() => onSelect(r.id)}>
                <td>{r.id}</td>
                <td>{r.strategy}</td>
                <td className="text-muted">{MODES[r.mode]?.label ?? r.mode}</td>
                <td>{r.symbols.length > 3 ? `${r.symbols.slice(0, 3).join(", ")} +${r.symbols.length - 3}` : r.symbols.join(", ")}</td>
                <td className={r.status === "failed" ? "text-down" : r.status === "completed" ? "" : "text-brass"}>
                  {r.status === "running" ? r.progress ?? "Running" : r.status}
                </td>
                <td className="r">{r.headline?.trades ?? "—"}</td>
                <td className={`r ${ret.cls}`}>{ret.text}</td>
                <td className="r">{fmt(r.headline?.expectancy_r)}</td>
                <td className="r">
                  {r.status !== "running" ? (
                    <button
                      type="button"
                      aria-label={`Delete backtest ${r.id}`}
                      className="text-faint hover:text-down"
                      onClick={(e) => {
                        e.stopPropagation();
                        void remove(r.id);
                      }}
                    >
                      Delete
                    </button>
                  ) : null}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function BacktestingView() {
  const meta = useApi<StrategiesResponse>("strategies");
  const runs = useApi<{ runs: BacktestRunSummary[] }>("backtest/runs", 5000);
  const [picked, setSelected] = useState<number | null>(null);
  const firstDone = useMemo(() => runs.data?.runs.find((r) => r.status === "completed")?.id ?? null, [runs.data]);
  const selected = picked ?? firstDone;
  const selectedRun = runs.data?.runs.find((r) => r.id === selected);

  return (
    <div className="space-y-10">
      <PageHeader title="Backtesting">
        <span>Replay a strategy on real history, with costs, before you trust it with money.</span>
      </PageHeader>
      {meta.error ? <ErrorNote message={meta.error} /> : null}
      <div className="grid grid-cols-1 gap-12 xl:grid-cols-[minmax(0,26rem)_minmax(0,1fr)]">
        <section aria-labelledby="new-heading" className="min-w-0">
          <h2 id="new-heading" className="heading border-b border-rule pb-2">
            New backtest
          </h2>
          <div className="mt-4">{meta.data ? <NewRun meta={meta.data} onQueued={(id) => { setSelected(id); runs.reload(); }} /> : <Loading />}</div>
        </section>
        <section aria-labelledby="runs-heading" className="min-w-0 space-y-8">
          <div>
            <h2 id="runs-heading" className="heading border-b border-rule pb-2">
              Runs
            </h2>
            <div className="mt-3">
              {runs.error ? <ErrorNote message={runs.error} /> : null}
              {runs.data ? <Runs runs={runs.data.runs} selected={selected} onSelect={setSelected} onDeleted={() => { setSelected(null); runs.reload(); }} /> : null}
            </div>
          </div>
          {selected !== null ? (
            <div className="border-t border-rule pt-6">
              <Detail key={`${selected}-${selectedRun?.status}`} id={selected} />
            </div>
          ) : null}
        </section>
      </div>
    </div>
  );
}
