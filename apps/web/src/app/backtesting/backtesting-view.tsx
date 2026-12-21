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
  BacktestBenchmarks,
  BacktestDetail,
  BacktestMetrics,
  BacktestReport,
  BacktestRunSummary,
  ExitPlan,
  GridSpecIn,
  PatternRow,
  StopMode,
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
  pattern_report: {
    label: "Candle pattern report",
    help: "No trading. Counts every 1H candle pattern and checks how often the price rose by the target before it fell by the same amount, compared with entering at any hour.",
  },
};
const STOP_MODES: Record<StopMode, string> = {
  pct: "Fixed %",
  atr: "ATR multiple",
  structure: "Below the setup's low",
};
const HOLDOUT_DAYS = 182;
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
  stopMode: StopMode;
  atr: string;
  inR: boolean;
  stop: string;
  tp1: string;
  tp1Sell: string;
  tp2: string;
  tp2Sell: string;
  trail: string;
  trailAtr: string;
  hold: string;
  equity: string;
  market: "spot" | "futures";
  makerFee: string;
  maxLev: string;
  risk: string;
  positions: string;
  fee: string;
  slippage: string;
  spread: string;
  gridStops: string;
  gridTp1: string;
  gridTrail: string;
  gridHold: string;
  gridStopMode: StopMode;
  gridAtr: string;
  gridTp1R: string;
  gridTrailAtr: string;
  holdout: boolean;
  barrier: string;
  horizon: string;
}

type PlanFields = Pick<
  Draft,
  "stopMode" | "atr" | "inR" | "stop" | "tp1" | "tp1Sell" | "tp2" | "tp2Sell" | "trail" | "trailAtr" | "hold"
>;
type GridFields = Pick<
  Draft,
  "gridStops" | "gridTp1" | "gridTrail" | "gridHold" | "gridStopMode" | "gridAtr" | "gridTp1R" | "gridTrailAtr"
>;

function gridToDraft(g: GridSpecIn): GridFields {
  const pcs = (v: (number | null)[] | undefined) =>
    (v ?? []).map((x) => (x === null ? "none" : +(x * 100).toFixed(2))).join(", ");
  const plain = (v: (number | null)[] | undefined, fallback: number[]) =>
    (v ?? fallback).map((x) => (x === null ? "none" : x)).join(", ");
  return {
    gridStops: pcs(g.stop_pcts),
    gridTp1: pcs(g.tp1_pcts),
    gridTrail: pcs(g.trail_pcts),
    gridHold: plain(g.max_hold_hours, [48, 168]),
    gridStopMode: g.stop_mode ?? "pct",
    gridAtr: plain(g.atr_mults, [1.5, 2, 3]),
    gridTp1R: plain(g.tp1_rs, [1, 1.5, 2]),
    gridTrailAtr: plain(g.trail_atr_mults, []),
  };
}

function planToDraft(p: ExitPlan): PlanFields {
  const pc = (x: number) => String(+(x * 100).toFixed(4));
  const target = (x: number) => (p.targets_in_r ? String(+x.toFixed(4)) : pc(x));
  return {
    stopMode: p.stop_mode ?? "pct",
    atr: String(p.atr_mult ?? 2),
    inR: Boolean(p.targets_in_r),
    stop: pc(p.stop_pct),
    tp1: p.take_profits[0] ? target(p.take_profits[0].pct) : "",
    tp1Sell: p.take_profits[0] ? pc(p.take_profits[0].fraction) : "",
    tp2: p.take_profits[1] ? target(p.take_profits[1].pct) : "",
    tp2Sell: p.take_profits[1] ? pc(p.take_profits[1].fraction) : "",
    trail: p.trail_pct ? pc(p.trail_pct) : "",
    trailAtr: p.trail_atr_mult ? String(p.trail_atr_mult) : "",
    hold: String(p.max_hold_hours),
  };
}

/** Switch targets between % and R, converting with the % stop (1R = the stop distance). */
function toUnit<T extends PlanFields>(x: T, inR: boolean): T {
  if (inR === x.inR) return x;
  const stop = Number(x.stop.replace(",", ".")) || 5;
  const conv = (v: string) => {
    const n = Number(v.replace(",", "."));
    if (!v.trim() || !Number.isFinite(n)) return v;
    return String(+(inR ? n / stop : n * stop).toFixed(2));
  };
  return { ...x, inR, tp1: conv(x.tp1), tp2: conv(x.tp2) };
}

/** Readable exit plan, matching the engine's own label. */
function planLabel(p: ExitPlan): string {
  const pc = (x: number) => `${+(x * 100).toFixed(2)}%`;
  const stop =
    p.stop_mode === "atr"
      ? `stop ${p.atr_mult ?? 2}× ATR`
      : p.stop_mode === "structure"
        ? "stop below the setup's low"
        : `stop −${pc(p.stop_pct)}`;
  const tps = p.take_profits
    .map((t) => `${p.targets_in_r ? `+${+t.pct.toFixed(2)}R` : `+${pc(t.pct)}`} sell ${pc(t.fraction)}`)
    .join(", ");
  const trail = p.trail_pct ? `, trail ${pc(p.trail_pct)}` : p.trail_atr_mult ? `, trail ${p.trail_atr_mult}× ATR` : "";
  return `${stop}${tps ? `, ${tps}` : ""}${trail}, max ${p.max_hold_hours} h`;
}

function NewRun({ meta, onQueued }: { meta: StrategiesResponse; onQueued: (id: number) => void }) {
  const params = useSearchParams();
  const assets = useApi<Asset[]>("market/assets?universe_only=true");
  const today = new Date();
  const defaultPreset = (key: string) => meta.strategies.find((s) => s.key === key)?.default_preset ?? "standard";
  const firstStrategy = params.get("strategy") ?? meta.strategies[0]?.key ?? "pullback";
  const gridFor = (key: string) => gridToDraft(meta.strategies.find((s) => s.key === key)?.grid ?? meta.default_grid);
  const [d, setD] = useState<Draft>(() => ({
    strategy: firstStrategy,
    symbols: "BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT",
    start: isoDay(new Date(today.getTime() - 365 * 86_400_000)),
    end: isoDay(new Date(today.getTime() - 86_400_000)),
    mode: "historical",
    preset: "default",
    ...planToDraft(meta.presets[defaultPreset(firstStrategy)] ?? meta.presets.standard),
    equity: "1000",
    risk: "1",
    positions: "3",
    fee: "0.1",
    market: "spot",
    makerFee: "0.02",
    maxLev: "3",
    slippage: "5",
    spread: "2",
    ...gridFor(firstStrategy),
    holdout: true,
    barrier: "2",
    horizon: "48",
  }));
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof Draft) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setD((x) => ({ ...x, [k]: e.target.value }));

  const resolved = (preset: string, strategy: string) => (preset === "default" ? defaultPreset(strategy) : preset);
  const choosePreset = (key: string) => {
    setD((x) => {
      const plan = meta.presets[resolved(key, x.strategy)];
      return { ...x, preset: key, ...(key !== "custom" && plan ? planToDraft(plan) : {}) };
    });
  };
  const chooseMarket = (market: "spot" | "futures") =>
    setD((x) => ({ ...x, market, fee: market === "futures" ? "0.05" : "0.1" }));
  const chooseStrategy = (key: string) => {
    setD((x) => {
      const plan = x.preset === "default" ? meta.presets[defaultPreset(key)] : undefined;
      const spec = meta.strategies.find((s) => s.key === key);
      const before = meta.strategies.find((s) => s.key === x.strategy);
      const shortOnly = spec?.side === "short";
      // trend strategies bring their own combinations (no fixed target, ATR trailing); switching back resets them
      const grid = spec?.grid || before?.grid ? gridFor(key) : {};
      const market = shortOnly ? "futures" : x.market;
      return {
        ...x,
        strategy: key,
        market,
        fee: market !== x.market ? "0.05" : x.fee,
        ...(plan ? planToDraft(plan) : {}),
        ...grid,
      };
    });
  };
  const shortStrategy = meta.strategies.find((s) => s.key === d.strategy)?.side === "short";
  const presetLabel = d.preset === "custom" ? null : (meta.preset_labels?.[resolved(d.preset, d.strategy)] ?? null);

  const submit = async () => {
    setError(null);
    const symbols = d.symbols.split(/[,\s]+/).map((s) => s.trim().toUpperCase()).filter(Boolean);
    const tps = [
      [d.tp1, d.tp1Sell],
      [d.tp2, d.tp2Sell],
    ]
      .filter(([p]) => p.trim())
      .map(([p, f]) => ({ pct: d.inR ? num(p) : num(p) / 100, fraction: num(f) / 100 }));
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
        ...(d.market === "futures" ? { maker_fee_pct: num(d.makerFee), max_leverage: Math.round(num(d.maxLev)) } : {}),
      },
      market: d.market,
    };
    if (d.preset === "custom") {
      body.preset = null;
      body.exit_plan = {
        stop_pct: d.stopMode === "pct" ? num(d.stop) / 100 : 0.05,
        take_profits: tps,
        trail_pct: d.trail.trim() ? num(d.trail) / 100 : null,
        trail_atr_mult: d.trailAtr.trim() ? num(d.trailAtr) : null,
        breakeven_after_tp1: tps.length > 0,
        max_hold_hours: num(d.hold),
        stop_mode: d.stopMode,
        atr_mult: num(d.atr) || 2,
        targets_in_r: d.inR,
      };
    } else body.preset = d.preset;
    if (d.mode === "pattern_report") {
      body.options = { barrier_pct: num(d.barrier), horizon_hours: num(d.horizon) };
    } else if (d.mode !== "historical") {
      const pcts = (v: string) => list(v).map((x) => (x === null ? null : x / 100));
      body.grid = {
        stop_mode: d.gridStopMode,
        trail_pcts: pcts(d.gridTrail),
        trail_atr_mults: list(d.gridTrailAtr).filter((x): x is number => x !== null),
        max_hold_hours: list(d.gridHold),
        ...(d.gridStopMode === "pct"
          ? { stop_pcts: pcts(d.gridStops), tp1_pcts: pcts(d.gridTp1) }
          : { atr_mults: list(d.gridAtr), tp1_rs: list(d.gridTp1R) }),
      };
      if (d.holdout) body.options = { holdout_days: HOLDOUT_DAYS };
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
        <label className={`block ${d.mode === "pattern_report" ? "opacity-50" : ""}`}>
          <span className="block text-muted">Strategy</span>
          <select
            value={d.strategy}
            onChange={(e) => chooseStrategy(e.target.value)}
            className={select}
            disabled={d.mode === "pattern_report"}
          >
            {meta.strategies.map((s) => (
              <option key={s.key} value={s.key}>
                {s.name} v{s.version}
                {s.side === "short" ? " (futures)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="block text-muted">Market</span>
          <select
            value={d.market}
            onChange={(e) => chooseMarket(e.target.value as "spot" | "futures")}
            className={select}
            disabled={shortStrategy}
          >
            <option value="spot">Spot</option>
            <option value="futures">Futures (USDT-M)</option>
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

      {d.mode === "pattern_report" ? (
        <fieldset className="space-y-3">
          <legend className="font-semibold">What counts as a win</legend>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Up or down by" suffix="%" value={d.barrier} onChange={set("barrier")} hint="Whichever comes first." />
            <Field label="Within" suffix="h" value={d.horizon} onChange={set("horizon")} />
          </div>
          <p className="text-xs text-faint">Fees, slippage and spread below are taken off every result.</p>
        </fieldset>
      ) : (
        <fieldset className="space-y-3">
          <legend className="font-semibold">{d.mode === "historical" ? "Exit plan" : "Exit plan if no combination qualifies"}</legend>
          <div className="flex flex-wrap gap-2">
            {["default", ...Object.keys(meta.presets), "custom"].map((k) => (
              <button
                key={k}
                type="button"
                aria-pressed={d.preset === k}
                onClick={() => choosePreset(k)}
                className={`rounded-sm border px-2.5 py-1 capitalize ${d.preset === k ? "border-paper text-paper" : "border-rule-strong text-muted hover:text-paper"}`}
              >
                {k === "default" ? "Strategy's own" : k === "atr" ? "ATR" : k}
              </button>
            ))}
          </div>
          {presetLabel ? <p className="text-muted">{presetLabel}</p> : null}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <label className="col-span-2 block">
              <span className="block text-muted">Stop placed by</span>
              <select
                value={d.stopMode}
                onChange={(e) => {
                  const mode = e.target.value as StopMode;
                  setD((x) => ({ ...toUnit(x, mode !== "pct" || x.inR), stopMode: mode }));
                }}
                className={select}
                disabled={d.preset !== "custom"}
              >
                {Object.entries(STOP_MODES).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
            {d.stopMode === "pct" ? (
              <Field label="Stop" suffix="%" value={d.stop} onChange={set("stop")} disabled={d.preset !== "custom"} />
            ) : d.stopMode === "atr" ? (
              <Field label="ATR multiple" suffix="×" value={d.atr} onChange={set("atr")} disabled={d.preset !== "custom"} />
            ) : (
              <div />
            )}
            <label className="block">
              <span className="block text-muted">Targets in</span>
              <select
                value={d.inR ? "r" : "pct"}
                onChange={(e) => setD((x) => toUnit(x, e.target.value === "r"))}
                className={select}
                disabled={d.preset !== "custom"}
              >
                <option value="pct">Percent</option>
                <option value="r">R</option>
              </select>
            </label>
            <Field label="TP1" suffix={d.inR ? "R" : "%"} value={d.tp1} onChange={set("tp1")} disabled={d.preset !== "custom"} />
            <Field label="Sell at TP1" suffix="%" value={d.tp1Sell} onChange={set("tp1Sell")} disabled={d.preset !== "custom"} />
            <Field label="TP2" suffix={d.inR ? "R" : "%"} value={d.tp2} onChange={set("tp2")} disabled={d.preset !== "custom"} />
            <Field label="Sell at TP2" suffix="%" value={d.tp2Sell} onChange={set("tp2Sell")} disabled={d.preset !== "custom"} />
            <Field label="Trail the rest" suffix="%" value={d.trail} onChange={set("trail")} disabled={d.preset !== "custom"} placeholder="off" />
            <Field
              label="Or trail by ATR"
              suffix="×"
              value={d.trailAtr}
              onChange={set("trailAtr")}
              disabled={d.preset !== "custom"}
              placeholder="off"
            />
            <Field label="Hold at most" suffix="h" value={d.hold} onChange={set("hold")} disabled={d.preset !== "custom"} />
          </div>
          <p className="text-xs text-faint">
            ATR is the average candle range on the strategy&apos;s timeframe, so an ATR stop widens in wild markets. 1R
            is the distance from entry to stop. After TP1 fills, the stop moves to the entry price. With no targets, the
            trailing stop follows the best price and decides the exit, so winners can run.
          </p>
        </fieldset>
      )}

      {d.mode !== "historical" && d.mode !== "pattern_report" ? (
        <fieldset className="space-y-3">
          <legend className="font-semibold">Combinations to try</legend>
          <label className="block">
            <span className="block text-muted">Stop placed by</span>
            <select
              value={d.gridStopMode}
              onChange={(e) => setD((x) => ({ ...x, gridStopMode: e.target.value as StopMode }))}
              className={select}
            >
              {Object.entries(STOP_MODES).map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <div className="grid gap-3 sm:grid-cols-2">
            {d.gridStopMode === "pct" ? (
              <>
                <Field label="Stops" suffix="%" value={d.gridStops} onChange={set("gridStops")} />
                <Field label="TP1" suffix="%" value={d.gridTp1} onChange={set("gridTp1")} hint="TP2 is set to twice TP1." />
              </>
            ) : (
              <>
                {d.gridStopMode === "atr" ? (
                  <Field label="ATR multiples" suffix="×" value={d.gridAtr} onChange={set("gridAtr")} />
                ) : null}
                <Field
                  label="TP1"
                  suffix="R"
                  value={d.gridTp1R}
                  onChange={set("gridTp1R")}
                  hint="TP2 is twice TP1. 'none' for no target."
                />
              </>
            )}
            <Field label="Trailing" suffix="%" value={d.gridTrail} onChange={set("gridTrail")} hint="'none' for no trailing stop." />
            <Field
              label="Trailing by ATR"
              suffix="×"
              value={d.gridTrailAtr}
              onChange={set("gridTrailAtr")}
              hint="Also tried. Leave empty to skip."
            />
            <Field label="Hold at most" suffix="h" value={d.gridHold} onChange={set("gridHold")} />
          </div>
          <label className="flex items-start gap-2">
            <input
              type="checkbox"
              className="mt-1"
              checked={d.holdout}
              onChange={(e) => setD((x) => ({ ...x, holdout: e.target.checked }))}
            />
            <span>
              Keep the last 6 months unseen
              <span className="block text-xs text-faint">
                Nothing is chosen on them; the winning plan is tested there once at the end. That is the honest number.
              </span>
            </span>
          </label>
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
          <Field
            label={d.market === "futures" ? "Taker fee" : "Fee per side"}
            suffix="%"
            value={d.fee}
            onChange={set("fee")}
            hint={d.market === "futures" ? "Market orders and stops" : undefined}
          />
          {d.market === "futures" ? (
            <>
              <Field label="Maker fee" suffix="%" value={d.makerFee} onChange={set("makerFee")} hint="Take-profit limits" />
              <Field label="Maximum leverage" suffix="x" value={d.maxLev} onChange={set("maxLev")} />
            </>
          ) : null}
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
    ["Avg R before costs", fmt(m.expectancy_r_gross), signed(m.expectancy_r_gross, "").cls],
    ["Costs per trade", m.cost_per_trade_r != null ? `${fmt(m.cost_per_trade_r)} R` : "—"],
    ...(m.market === "futures"
      ? ([["Funding paid", `${fmt(m.total_funding ?? 0)} USDT`, signed(-(m.total_funding ?? 0), "").cls]] as [
          string,
          string,
          string,
        ][])
      : []),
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

function Holdout({ h }: { h: NonNullable<BacktestReport["holdout"]> }) {
  const m = h.metrics;
  const ret = signed(m.total_return_pct);
  const avg = signed(m.expectancy_r, "");
  return (
    <div className="border-l-2 border-brass pl-4">
      <h4 className="font-semibold">Holdout: the last stretch, never used for choosing</h4>
      <p className="mt-1 text-muted">
        {day(h.start_ms)} to {day(h.end_ms - 1)} · {h.plan_label}
      </p>
      <dl className="num mt-3 grid grid-cols-2 gap-x-8 gap-y-3 sm:grid-cols-5">
        <div>
          <dt className="text-muted">Trades</dt>
          <dd className="text-md">{m.trades ?? "—"}</dd>
        </div>
        <div>
          <dt className="text-muted">Win rate</dt>
          <dd className="text-md">{fmt(m.win_rate_pct, "%", 1)}</dd>
        </div>
        <div>
          <dt className="text-muted">Average R</dt>
          <dd className={`text-md ${avg.cls}`}>{fmt(m.expectancy_r)}</dd>
        </div>
        <div>
          <dt className="text-muted">Before costs</dt>
          <dd className="text-md">{fmt(m.expectancy_r_gross)}</dd>
        </div>
        <div>
          <dt className="text-muted">Result</dt>
          <dd className={`text-md ${ret.cls}`}>{ret.text}</dd>
        </div>
      </dl>
      {(m.warnings ?? []).map((w) => (
        <p key={w} className="mt-2 text-brass">
          {w}
        </p>
      ))}
    </div>
  );
}

function Benchmarks({ b, risk }: { b: BacktestBenchmarks; risk?: number }) {
  const s = b.strategy;
  const rnd = b.random;
  const rows: { name: string; trades: string; avgR: number | null; result: number | null; drop: number | null }[] = [
    { name: "This strategy", trades: String(s.trades), avgR: s.expectancy_r, result: s.total_return_pct, drop: s.max_drawdown_pct },
  ];
  if (rnd) {
    rows.push({
      name: `Random entries (average of ${rnd.runs})`,
      trades: String(rnd.avg_trades),
      avgR: rnd.expectancy_r_mean,
      result: rnd.total_return_pct_mean,
      drop: null,
    });
  }
  if (b.btc_hold) {
    rows.push({ name: "Buy BTC and hold", trades: "—", avgR: null, result: b.btc_hold.return_pct, drop: b.btc_hold.max_drawdown_pct });
  }
  if (b.basket_hold && !(b.basket_hold.symbols.length === 1 && b.basket_hold.symbols[0] === "BTCUSDT")) {
    rows.push({
      name: `Buy the ${b.basket_hold.symbols.length} pairs and hold`,
      trades: "—",
      avgR: null,
      result: b.basket_hold.return_pct,
      drop: b.basket_hold.max_drawdown_pct,
    });
  }
  const edge =
    rnd && rnd.beaten !== null && s.expectancy_r !== null
      ? rnd.beaten >= Math.ceil(rnd.runs * 0.8) && s.expectancy_r > rnd.expectancy_r_mean
        ? `The entries beat random timing in ${rnd.beaten} of ${rnd.runs} runs, so the signals add something.`
        : `The entries beat random timing in only ${rnd.beaten} of ${rnd.runs} runs, so the signals add little: the result comes from the market move or the exit plan.`
      : "Too few trades to compare with random entries.";
  return (
    <div>
      <h4 className="font-semibold">Compared with</h4>
      <p className="mt-1 text-muted">
        {day(b.start_ms)} to {day(b.end_ms - 1)}. {edge}
      </p>
      <div className="mt-2 overflow-x-auto">
        <table className="grid-table">
          <thead>
            <tr>
              <th></th>
              <th>Trades</th>
              <th>Average R</th>
              <th>Result</th>
              <th>Worst drop</th>
            </tr>
          </thead>
          <tbody className="num">
            {rows.map((r) => {
              const res = signed(r.result);
              return (
                <tr key={r.name}>
                  <td className="font-sans">{r.name}</td>
                  <td>{r.trades}</td>
                  <td className={signed(r.avgR, "").cls}>{fmt(r.avgR)}</td>
                  <td className={res.cls}>{res.text}</td>
                  <td>{r.drop === null ? "—" : fmt(r.drop, "%", 1)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="mt-2 text-xs text-faint">
        Random entries use the same pairs, direction, exit plan, costs and risk, on random bars where the strategy could have
        decided. Holding puts all the money in from day one{risk ? `, while the strategy risks ${risk}% per trade` : ""}, so
        compare the worst drop as well as the result. Holding includes fees but no funding.
      </p>
    </div>
  );
}

function PatternReport({ r }: { r: NonNullable<BacktestReport["pattern_report"]> }) {
  const [context, setContext] = useState<"all" | "uptrend">("all");
  const rows: PatternRow[] = r.rows.filter((x) => x.context === context);
  return (
    <div className="space-y-3">
      <p className="max-w-prose">{r.how_to_read}</p>
      <p className="text-muted">
        Win = +{r.barrier_pct}% before −{r.barrier_pct}% within {r.horizon_hours} h. Costs taken off each result:{" "}
        {r.round_trip_cost_pct}% per round trip. {r.patterns_found} patterns found.
      </p>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Market context">
        {(["all", "uptrend"] as const).map((c) => (
          <button
            key={c}
            type="button"
            aria-pressed={context === c}
            onClick={() => setContext(c)}
            className={`rounded-sm border px-2.5 py-1 ${context === c ? "border-paper text-paper" : "border-rule-strong text-muted hover:text-paper"}`}
          >
            {c === "all" ? "Any market" : "Only in an uptrend (1D and 4H)"}
          </button>
        ))}
      </div>
      <div className="overflow-x-auto">
        <table className="grid-table">
          <thead>
            <tr>
              <th>Pattern</th>
              <th className="r">Seen</th>
              <th className="r">Up first</th>
              <th className="r">Down first</th>
              <th className="r">Neither</th>
              <th className="r">vs any hour</th>
              <th className="r">Avg after costs</th>
              <th className="r">Avg 24h move</th>
            </tr>
          </thead>
          <tbody className="num">
            {rows.map((x) => {
              const edge = signed(x.edge_vs_baseline_pp, " pp");
              const net = signed(x.avg_result_after_costs_pct);
              const baseline = x.pattern.includes("baseline");
              return (
                <tr key={`${x.pattern}-${x.context}`} className={baseline ? "text-muted" : ""}>
                  <td>{x.pattern}</td>
                  <td className="r">{x.count}</td>
                  <td className="r">{fmt(x.up_first_pct, "%", 1)}</td>
                  <td className="r">{fmt(x.down_first_pct, "%", 1)}</td>
                  <td className="r">{fmt(x.timeout_pct, "%", 1)}</td>
                  <td className={`r ${baseline ? "" : edge.cls}`}>{baseline ? "—" : edge.text}</td>
                  <td className={`r ${net.cls}`}>{net.text}</td>
                  <td className="r">{signed(x.avg_24h_move_pct).text}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-faint">
        Fewer than about 100 sightings is too few to judge. A few points above &ldquo;any hour&rdquo; can still lose
        money once costs are taken off; the &ldquo;avg after costs&rdquo; column is the one that pays.
      </p>
    </div>
  );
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
      <dt className="text-muted">Market</dt>
      <dd>
        {c.market === "futures"
          ? `USDT-M futures, leverage at most ${c.max_leverage ?? 3}x, funding included`
          : "Spot"}
      </dd>
      <dt className="text-muted">Costs</dt>
      <dd className="num">
        {c.market === "futures"
          ? `taker ${c.fee_rate_pct}%, maker ${c.maker_fee_pct ?? c.fee_rate_pct}%`
          : `fee ${c.fee_rate_pct}% per side`}
        , slippage {c.slippage_bps} bps, spread {c.spread_bps} bps; minimum order {c.min_notional} USDT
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
  const warnings = m.warnings ?? []; // a pattern report has no trade metrics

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
      {[...warnings, ...(rep.notes ?? [])].length ? (
        <div className="space-y-1">
          {warnings.map((w) => (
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
      {rep.pattern_report ? <PatternReport r={rep.pattern_report} /> : null}
      {r.mode !== "pattern_report" ? (
        <TradeResults
          r={r}
          m={m}
          equity={equity}
          trades={trades}
          allTrades={allTrades}
          onToggle={() => setAllTrades((x) => !x)}
        />
      ) : null}
      <p className="text-xs text-faint">
        Data fingerprint {r.data_fingerprint?.slice(0, 16)}… · fills at the next 15m open with slippage and half
        the spread; if a candle touches both the stop and a target, the stop is assumed first.
      </p>
    </div>
  );
}

function TradeResults({ r, m, equity, trades, allTrades, onToggle }: {
  r: BacktestDetail;
  m: BacktestMetrics;
  equity: number;
  trades: BacktestDetail["trades"];
  allTrades: boolean;
  onToggle: () => void;
}) {
  const rep = r.report ?? {};
  return (
    <>
      {rep.holdout ? <Holdout h={rep.holdout} /> : null}
      {rep.benchmarks ? <Benchmarks b={rep.benchmarks} risk={rep.config?.risk_per_trade_pct} /> : null}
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
            <button type="button" className="text-muted underline underline-offset-4 hover:text-paper" onClick={onToggle}>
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
    </>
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
                <td>
                  {r.strategy}
                  {r.market === "futures" ? <span className="block text-xs text-faint">futures</span> : null}
                </td>
                <td className="text-muted">{MODES[r.mode]?.label ?? r.mode}</td>
                <td>{r.symbols.length > 3 ? `${r.symbols.slice(0, 3).join(", ")} +${r.symbols.length - 3}` : r.symbols.join(", ")}</td>
                <td className={r.status === "failed" ? "text-down" : r.status === "completed" ? "" : "text-brass"}>
                  {r.status === "running" ? r.progress ?? "Running" : r.status}
                </td>
                <td className="r">{r.mode === "pattern_report" ? "—" : (r.headline?.trades ?? "—")}</td>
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
