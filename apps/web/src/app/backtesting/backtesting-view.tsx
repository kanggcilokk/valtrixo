"use client";

import { useSearchParams } from "next/navigation";
import { useMemo, useState } from "react";

import { EquityChart } from "@/components/EquityChart";
import { Button, Field, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { day, when } from "@/lib/format";
import { apiSend } from "@/lib/send";
import { byCategory } from "@/lib/strategies";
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
  historical: { label: "Single test", help: "Satu kali jalan dengan exit plan di bawah. Cuma gambaran masa lalu." },
  grid: {
    label: "Coba banyak stop/target",
    help: "Mencoba semua kombinasi lalu pilih yang terbaik. Terlalu optimis: pemenangnya dipilih dari data yang sama.",
  },
  out_of_sample: {
    label: "Pilih, lalu cek di data baru",
    help: "Pilih kombinasi terbaik di 70% awal periode, lalu laporkan hasil 30% sisanya saja.",
  },
  walk_forward: {
    label: "Walk-forward (paling jujur)",
    help: "Berkali-kali memilih setelan dari potongan sebelumnya lalu trading di potongan berikutnya. Setiap trade memakai setelan yang dipilih sebelum trade itu.",
  },
  pattern_report: {
    label: "Laporan pola candle",
    help: "Tanpa trading. Menghitung semua pola candle 1H dan seberapa sering harga naik sesuai target sebelum turun sejauh yang sama, dibanding masuk di jam sembarang.",
  },
};
const STOP_MODES: Record<StopMode, string> = {
  pct: "Persen tetap",
  atr: "Kelipatan ATR",
  structure: "Di bawah low setup",
};
const HOLDOUT_DAYS = 182;
const RUN_STATUS: Record<string, string> = { queued: "antre", running: "berjalan", completed: "selesai", failed: "gagal" };
const EXIT_LABELS: Record<string, string> = {
  stop: "Stop loss",
  breakeven: "Stop di entry setelah TP1",
  trail: "Trailing stop",
  time: "Batas waktu",
  end: "Akhir tes",
  data_end: "Data habis",
  tp1: "TP1 (terjual semua)",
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
  return Number(v).toLocaleString("en-US", { maximumSignificantDigits: 7 });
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
        ? "stop di bawah low setup"
        : `stop −${pc(p.stop_pct)}`;
  const tps = p.take_profits
    .map((t) => `${p.targets_in_r ? `+${+t.pct.toFixed(2)}R` : `+${pc(t.pct)}`} jual ${pc(t.fraction)}`)
    .join(", ");
  const trail = p.trail_pct ? `, trail ${pc(p.trail_pct)}` : p.trail_atr_mult ? `, trail ${p.trail_atr_mult}× ATR` : "";
  return `${stop}${tps ? `, ${tps}` : ""}${trail}, maks ${p.max_hold_hours} jam`;
}

function NewRun({ meta, onQueued }: { meta: StrategiesResponse; onQueued: (id: number) => void }) {
  const params = useSearchParams();
  const assets = useApi<Asset[]>("market/assets?universe_only=true");
  const today = new Date();
  const defaultPreset = (key: string) => meta.strategies.find((s) => s.key === key)?.default_preset ?? "standard";
  const firstStrategy = params.get("strategy") ?? meta.strategies[0]?.key ?? "pullback";
  const firstSpec = meta.strategies.find((s) => s.key === firstStrategy);
  const firstMarket = firstSpec && firstSpec.markets.length === 1 ? firstSpec.markets[0] : "spot";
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
    fee: firstMarket === "futures" ? "0.05" : "0.1",
    market: firstMarket,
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
      const only = spec && spec.markets.length === 1 ? spec.markets[0] : null;
      // trend strategies bring their own combinations (no fixed target, ATR trailing); switching back resets them
      const grid = spec?.grid || before?.grid ? gridFor(key) : {};
      const market = only ?? x.market;
      return {
        ...x,
        strategy: key,
        market,
        fee: market !== x.market ? (market === "futures" ? "0.05" : "0.1") : x.fee,
        ...(plan ? planToDraft(plan) : {}),
        ...grid,
      };
    });
  };
  const oneMarket = (meta.strategies.find((s) => s.key === d.strategy)?.markets.length ?? 2) === 1;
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
      setError(err instanceof Error ? err.message : "Backtest gagal dimulai.");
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
          <span className="block text-muted">Strategi</span>
          <select
            value={d.strategy}
            onChange={(e) => chooseStrategy(e.target.value)}
            className={select}
            disabled={d.mode === "pattern_report"}
          >
            {byCategory(meta.strategies).map((g) => (
              <optgroup key={g.key} label={g.label}>
                {g.items.map((s) => (
                  <option key={s.key} value={s.key}>
                    {s.name} v{s.version}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="block text-muted">Market</span>
          <select
            value={d.market}
            onChange={(e) => chooseMarket(e.target.value as "spot" | "futures")}
            className={select}
            disabled={oneMarket}
          >
            <option value="spot">Spot</option>
            <option value="futures">Futures (USDT-M)</option>
          </select>
        </label>
        <label className="block">
          <span className="block text-muted">Metode</span>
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
        <Field label="Pair" value={d.symbols} onChange={set("symbols")} hint="Pair USDT Binance, dipisah koma." />
        {assets.data?.length ? (
          <button
            type="button"
            className="mt-1 text-xs text-muted underline decoration-faint underline-offset-4 hover:text-paper"
            onClick={() => setD((x) => ({ ...x, symbols: (assets.data ?? []).map((a) => a.symbol).join(", ") }))}
          >
            Pakai {assets.data.length} pair dari scanner (koin yang lagi ramai hari ini: hasilnya kelihatan lebih bagus dari kenyataan)
          </button>
        ) : null}
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Dari" type="date" value={d.start} onChange={set("start")} />
        <Field label="Sampai" type="date" value={d.end} onChange={set("end")} />
      </div>

      {d.mode === "pattern_report" ? (
        <fieldset className="space-y-3">
          <legend className="font-semibold">Yang dihitung menang</legend>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Naik atau turun" suffix="%" value={d.barrier} onChange={set("barrier")} hint="Mana yang duluan." />
            <Field label="Dalam" suffix="jam" value={d.horizon} onChange={set("horizon")} />
          </div>
          <p className="text-xs text-faint">Fee, slippage dan spread di bawah dipotong dari setiap hasil.</p>
        </fieldset>
      ) : (
        <fieldset className="space-y-3">
          <legend className="font-semibold">{d.mode === "historical" ? "Exit plan" : "Exit plan kalau tidak ada kombinasi yang lolos"}</legend>
          <div className="flex flex-wrap gap-2">
            {["default", ...Object.keys(meta.presets), "custom"].map((k) => (
              <button
                key={k}
                type="button"
                aria-pressed={d.preset === k}
                onClick={() => choosePreset(k)}
                className={`rounded-sm border px-2.5 py-1 capitalize ${d.preset === k ? "border-paper text-paper" : "border-rule-strong text-muted hover:text-paper"}`}
              >
                {k === "default" ? "Bawaan strategi" : k === "atr" ? "ATR" : k}
              </button>
            ))}
          </div>
          {presetLabel ? <p className="text-muted">{presetLabel}</p> : null}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <label className="col-span-2 block">
              <span className="block text-muted">Posisi stop</span>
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
              <Field label="Kelipatan ATR" suffix="×" value={d.atr} onChange={set("atr")} disabled={d.preset !== "custom"} />
            ) : (
              <div />
            )}
            <label className="block">
              <span className="block text-muted">Target dalam</span>
              <select
                value={d.inR ? "r" : "pct"}
                onChange={(e) => setD((x) => toUnit(x, e.target.value === "r"))}
                className={select}
                disabled={d.preset !== "custom"}
              >
                <option value="pct">Persen</option>
                <option value="r">R</option>
              </select>
            </label>
            <Field label="TP1" suffix={d.inR ? "R" : "%"} value={d.tp1} onChange={set("tp1")} disabled={d.preset !== "custom"} />
            <Field label="Jual di TP1" suffix="%" value={d.tp1Sell} onChange={set("tp1Sell")} disabled={d.preset !== "custom"} />
            <Field label="TP2" suffix={d.inR ? "R" : "%"} value={d.tp2} onChange={set("tp2")} disabled={d.preset !== "custom"} />
            <Field label="Jual di TP2" suffix="%" value={d.tp2Sell} onChange={set("tp2Sell")} disabled={d.preset !== "custom"} />
            <Field label="Trailing sisanya" suffix="%" value={d.trail} onChange={set("trail")} disabled={d.preset !== "custom"} placeholder="mati" />
            <Field
              label="Atau trailing ATR"
              suffix="×"
              value={d.trailAtr}
              onChange={set("trailAtr")}
              disabled={d.preset !== "custom"}
              placeholder="mati"
            />
            <Field label="Tahan maksimal" suffix="jam" value={d.hold} onChange={set("hold")} disabled={d.preset !== "custom"} />
          </div>
          <p className="text-xs text-faint">
            ATR adalah rata-rata range candle di timeframe strategi, jadi stop ATR melebar saat pasar liar. 1R adalah
            jarak entry ke stop. Setelah TP1 kena, stop pindah ke harga entry. Tanpa target, trailing stop mengikuti
            harga terbaik dan menentukan exit, jadi trade yang menang bisa jalan jauh. Ubah angkanya lewat preset
            Custom.
          </p>
        </fieldset>
      )}

      {d.mode !== "historical" && d.mode !== "pattern_report" ? (
        <fieldset className="space-y-3">
          <legend className="font-semibold">Kombinasi yang dicoba</legend>
          <label className="block">
            <span className="block text-muted">Posisi stop</span>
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
                <Field label="Stop" suffix="%" value={d.gridStops} onChange={set("gridStops")} />
                <Field label="TP1" suffix="%" value={d.gridTp1} onChange={set("gridTp1")} hint="TP2 otomatis dua kali TP1." />
              </>
            ) : (
              <>
                {d.gridStopMode === "atr" ? (
                  <Field label="Kelipatan ATR" suffix="×" value={d.gridAtr} onChange={set("gridAtr")} />
                ) : null}
                <Field
                  label="TP1"
                  suffix="R"
                  value={d.gridTp1R}
                  onChange={set("gridTp1R")}
                  hint="TP2 dua kali TP1. 'none' = tanpa target."
                />
              </>
            )}
            <Field label="Trailing" suffix="%" value={d.gridTrail} onChange={set("gridTrail")} hint="'none' = tanpa trailing stop." />
            <Field
              label="Trailing ATR"
              suffix="×"
              value={d.gridTrailAtr}
              onChange={set("gridTrailAtr")}
              hint="Ikut dicoba. Kosongkan kalau tidak perlu."
            />
            <Field label="Tahan maksimal" suffix="jam" value={d.gridHold} onChange={set("gridHold")} />
          </div>
          <label className="flex items-start gap-2">
            <input
              type="checkbox"
              className="mt-1"
              checked={d.holdout}
              onChange={(e) => setD((x) => ({ ...x, holdout: e.target.checked }))}
            />
            <span>
              Sisihkan 6 bulan terakhir
              <span className="block text-xs text-faint">
                Tidak dipakai untuk memilih apa pun; plan pemenang dites sekali di sana di akhir. Itu angka yang jujur.
              </span>
            </span>
          </label>
        </fieldset>
      ) : null}

      <fieldset className="space-y-3">
        <legend className="font-semibold">Akun</legend>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          <Field
            label="Saldo awal"
            suffix="USDT"
            value={d.equity}
            onChange={set("equity")}
            hint={Number.isFinite(amount(d.equity)) ? `= ${amount(d.equity).toLocaleString("en-US")} USDT` : "Isi angka"}
          />
          <Field label="Risiko per trade" suffix="%" value={d.risk} onChange={set("risk")} />
          <Field label="Maks posisi terbuka" value={d.positions} onChange={set("positions")} />
          {d.market === "futures" ? (
            <Field label="Leverage maksimal" suffix="x" value={d.maxLev} onChange={set("maxLev")} />
          ) : null}
        </div>
        <details className="pt-1">
          <summary className="cursor-pointer text-muted hover:text-paper">
            Biaya: {d.market === "futures" ? `taker ${d.fee}%, maker ${d.makerFee}%` : `fee ${d.fee}%`}, slippage{" "}
            {d.slippage} bps, spread {d.spread} bps
          </summary>
          <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3">
            <Field
              label={d.market === "futures" ? "Taker fee" : "Fee per sisi"}
              suffix="%"
              value={d.fee}
              onChange={set("fee")}
              hint={d.market === "futures" ? "Market order dan stop" : undefined}
            />
            {d.market === "futures" ? (
              <Field label="Maker fee" suffix="%" value={d.makerFee} onChange={set("makerFee")} hint="Limit take profit" />
            ) : null}
            <Field label="Slippage per sisi" suffix="bps" value={d.slippage} onChange={set("slippage")} />
            <Field label="Spread" suffix="bps" value={d.spread} onChange={set("spread")} />
          </div>
        </details>
      </fieldset>
      <Button type="submit" disabled={busy}>
        {busy ? "Memulai…" : "Jalankan backtest"}
      </Button>
      {error ? <Message tone="error">{error}</Message> : null}
      <p className="text-xs text-faint">
        Data historis diunduh worker dari arsip publik Binance dan dicek dengan checksum resminya. Tiap tes juga memuat{" "}
        {meta.warmup_days} hari sebelum tanggal mulai supaya indikator siap.
      </p>
    </form>
  );
}

/* ------------------------------------------------------------------------------------------ results */
function Headline({ m }: { m: BacktestMetrics }) {
  const ret = signed(m.total_return_pct);
  const items: [string, string, string?][] = [
    ["Hasil bersih", ret.text, ret.cls],
    ["Trade", String(m.trades)],
    ["Win rate", fmt(m.win_rate_pct, "%", 1)],
    ["Profit factor", fmt(m.profit_factor)],
    ["Rata-rata R", fmt(m.expectancy_r)],
    ["Rata-rata per trade", signed(m.expectancy_pct).text, signed(m.expectancy_pct).cls],
    ["Max drawdown", fmt(m.max_drawdown_pct, "%", 1), "text-down"],
    ["Rata-rata lama tahan", fmt(m.avg_hold_hours, " jam", 1)],
    ["Rata-rata menang / kalah", `${signed(m.avg_win_pct).text} / ${signed(m.avg_loss_pct).text}`],
    ["Kalah beruntun terpanjang", String(m.max_consecutive_losses)],
    ["Rata-rata R sebelum biaya", fmt(m.expectancy_r_gross), signed(m.expectancy_r_gross, "").cls],
    ["Biaya per trade", m.cost_per_trade_r != null ? `${fmt(m.cost_per_trade_r)} R` : "—"],
    ...(m.market === "futures"
      ? ([["Funding dibayar", `${fmt(m.total_funding ?? 0)} USDT`, signed(-(m.total_funding ?? 0), "").cls]] as [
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
      <h4 className="font-semibold">Holdout: periode terakhir yang tidak pernah dipakai untuk memilih</h4>
      <p className="mt-1 text-muted">
        {day(h.start_ms)} – {day(h.end_ms - 1)} · {h.plan_label}
      </p>
      <dl className="num mt-3 grid grid-cols-2 gap-x-8 gap-y-3 sm:grid-cols-5">
        <div>
          <dt className="text-muted">Trade</dt>
          <dd className="text-md">{m.trades ?? "—"}</dd>
        </div>
        <div>
          <dt className="text-muted">Win rate</dt>
          <dd className="text-md">{fmt(m.win_rate_pct, "%", 1)}</dd>
        </div>
        <div>
          <dt className="text-muted">Rata-rata R</dt>
          <dd className={`text-md ${avg.cls}`}>{fmt(m.expectancy_r)}</dd>
        </div>
        <div>
          <dt className="text-muted">Sebelum biaya</dt>
          <dd className="text-md">{fmt(m.expectancy_r_gross)}</dd>
        </div>
        <div>
          <dt className="text-muted">Hasil</dt>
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
    { name: "Strategi ini", trades: String(s.trades), avgR: s.expectancy_r, result: s.total_return_pct, drop: s.max_drawdown_pct },
  ];
  if (rnd) {
    rows.push({
      name: `Masuk acak (rata-rata ${rnd.runs} kali)`,
      trades: String(rnd.avg_trades),
      avgR: rnd.expectancy_r_mean,
      result: rnd.total_return_pct_mean,
      drop: null,
    });
  }
  if (b.btc_hold) {
    rows.push({ name: "Beli BTC lalu tahan", trades: "—", avgR: null, result: b.btc_hold.return_pct, drop: b.btc_hold.max_drawdown_pct });
  }
  if (b.basket_hold && !(b.basket_hold.symbols.length === 1 && b.basket_hold.symbols[0] === "BTCUSDT")) {
    rows.push({
      name: `Beli ${b.basket_hold.symbols.length} pair lalu tahan`,
      trades: "—",
      avgR: null,
      result: b.basket_hold.return_pct,
      drop: b.basket_hold.max_drawdown_pct,
    });
  }
  const edge =
    rnd && rnd.beaten !== null && s.expectancy_r !== null
      ? rnd.beaten >= Math.ceil(rnd.runs * 0.8) && s.expectancy_r > rnd.expectancy_r_mean
        ? `Entry strategi menang dari masuk acak di ${rnd.beaten} dari ${rnd.runs} kali, jadi sinyalnya ada gunanya.`
        : `Entry strategi cuma menang dari masuk acak di ${rnd.beaten} dari ${rnd.runs} kali, jadi sinyalnya hampir tidak menambah apa-apa: hasilnya datang dari gerak pasar atau exit plan.`
      : "Trade terlalu sedikit untuk dibandingkan dengan masuk acak.";
  return (
    <div>
      <h4 className="font-semibold">Dibandingkan dengan</h4>
      <p className="mt-1 text-muted">
        {day(b.start_ms)} – {day(b.end_ms - 1)}. {edge}
      </p>
      <div className="mt-2 overflow-x-auto">
        <table className="grid-table">
          <thead>
            <tr>
              <th></th>
              <th>Trade</th>
              <th>Rata-rata R</th>
              <th>Hasil</th>
              <th>Turun terdalam</th>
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
        Masuk acak memakai pair, arah, exit plan, biaya dan risiko yang sama, di candle acak tempat strategi bisa mengambil
        keputusan. Beli-tahan memasukkan semua uang dari hari pertama{risk ? `, sedangkan strategi cuma merisikokan ${risk}% per trade` : ""},
        jadi bandingkan juga turun terdalamnya, bukan cuma hasilnya. Beli-tahan sudah termasuk fee, tanpa funding.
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
        Menang = +{r.barrier_pct}% sebelum −{r.barrier_pct}% dalam {r.horizon_hours} jam. Biaya yang dipotong dari tiap hasil:{" "}
        {r.round_trip_cost_pct}% per buka-tutup. {r.patterns_found} pola ditemukan.
      </p>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Kondisi pasar">
        {(["all", "uptrend"] as const).map((c) => (
          <button
            key={c}
            type="button"
            aria-pressed={context === c}
            onClick={() => setContext(c)}
            className={`rounded-sm border px-2.5 py-1 ${context === c ? "border-paper text-paper" : "border-rule-strong text-muted hover:text-paper"}`}
          >
            {c === "all" ? "Semua kondisi" : "Hanya saat uptrend (1D dan 4H)"}
          </button>
        ))}
      </div>
      <div className="overflow-x-auto">
        <table className="grid-table">
          <thead>
            <tr>
              <th>Pola</th>
              <th className="r">Muncul</th>
              <th className="r">Naik duluan</th>
              <th className="r">Turun duluan</th>
              <th className="r">Tidak keduanya</th>
              <th className="r">vs jam sembarang</th>
              <th className="r">Rata-rata setelah biaya</th>
              <th className="r">Rata-rata gerak 24 jam</th>
            </tr>
          </thead>
          <tbody className="num">
            {rows.map((x) => {
              const edge = signed(x.edge_vs_baseline_pp, " pp");
              const net = signed(x.avg_result_after_costs_pct);
              const baseline = x.pattern.includes("baseline") || x.pattern.includes("pembanding");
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
        Di bawah sekitar 100 kemunculan terlalu sedikit untuk dinilai. Unggul beberapa poin dari &ldquo;jam sembarang&rdquo;
        masih bisa rugi setelah biaya; kolom &ldquo;rata-rata setelah biaya&rdquo; yang menentukan untung.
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
      <dt className="text-muted">Akun</dt>
      <dd className="num">
        {c.initial_equity.toLocaleString("en-US")} USDT, risiko {c.risk_per_trade_pct}% per trade, maks {c.max_open_positions} posisi
      </dd>
      <dt className="text-muted">Market</dt>
      <dd>
        {c.market === "futures"
          ? `Futures USDT-M, leverage maks ${c.max_leverage ?? 3}x, termasuk funding`
          : "Spot"}
      </dd>
      <dt className="text-muted">Biaya</dt>
      <dd className="num">
        {c.market === "futures"
          ? `taker ${c.fee_rate_pct}%, maker ${c.maker_fee_pct ?? c.fee_rate_pct}%`
          : `fee ${c.fee_rate_pct}% per sisi`}
        , slippage {c.slippage_bps} bps, spread {c.spread_bps} bps; order minimal {c.min_notional} USDT
      </dd>
    </dl>
  );
}

function Signals({ m }: { m: BacktestMetrics }) {
  const skipped = Object.entries(m.skipped_signals ?? {});
  if (m.signals_found === undefined && !skipped.length) return null;
  return (
    <div className="min-w-0 overflow-x-auto">
      <h4 className="font-semibold">Sinyal</h4>
      <table className="grid-table mt-2">
        <tbody className="num">
          <tr>
            <td>Sinyal entry ditemukan</td>
            <td className="r">{m.signals_found ?? "—"}</td>
          </tr>
          <tr>
            <td>Diambil</td>
            <td className="r">{m.trades}</td>
          </tr>
          {skipped.map(([k, v]) => (
            <tr key={k}>
              <td className="text-muted" style={{ whiteSpace: "normal" }}>
                Dilewati: {k}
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
  if (r.status === "failed") return <ErrorNote message="Backtest ini gagal." hint={r.error} />;
  if (!r.metrics) return <Empty>{r.progress ?? "Menunggu worker"}…</Empty>;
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
          {r.symbols.join(", ")} · {day(r.period_start)} – {day(new Date(r.period_end).getTime() - 1)}
          {rep.chosen_label ? ` · dipilih: ${rep.chosen_label}` : ""}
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
        Sidik data {r.data_fingerprint?.slice(0, 16)}… · order terisi di open 15m berikutnya dengan slippage dan setengah
        spread; kalau satu candle menyentuh stop dan target sekaligus, stop dianggap kena duluan.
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
          <h4 className="font-semibold">Cara trade berakhir</h4>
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
                  <td>{k.toUpperCase()} tercapai</td>
                  <td className="r" colSpan={2}>
                    {fmt(v, "%", 1)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="min-w-0 overflow-x-auto">
          <h4 className="font-semibold">Per pair</h4>
          <table className="grid-table mt-2">
            <thead>
              <tr>
                <th>Pair</th>
                <th className="r">Trade</th>
                <th className="r">Win rate</th>
                <th className="r">Profit/rugi USDT</th>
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
          <h4 className="font-semibold">Semua kombinasi yang dicoba (terbaik di atas)</h4>
          <div className="mt-2 max-h-80 overflow-auto">
            <table className="grid-table">
              <thead>
                <tr>
                  <th>Exit plan</th>
                  <th className="r">Trade</th>
                  <th className="r">Win rate</th>
                  <th className="r">Rata-rata R</th>
                  <th className="r">Hasil</th>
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
          <h4 className="font-semibold">Potongan walk-forward</h4>
          <div className="mt-2 overflow-x-auto">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Potongan</th>
                <th>Periode trading</th>
                <th>Dipilih dari potongan sebelumnya</th>
                <th className="r">Trade</th>
                <th className="r">Rata-rata R</th>
                <th className="r">Hasil</th>
              </tr>
            </thead>
            <tbody className="num">
              {rep.folds.map((f) => (
                <tr key={f.fold}>
                  <td>{f.fold}</td>
                  <td>
                    {day(f.test_start_ms)} – {day(f.test_end_ms - 1)}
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
            Trade {allTrades ? `(${r.trades.length} pertama dari ${r.trades_total})` : `(${trades.length} terakhir dari ${r.trades_total})`}
          </h4>
          {r.trades.length > 50 ? (
            <button type="button" className="text-muted underline underline-offset-4 hover:text-paper" onClick={onToggle}>
              {allTrades ? "Tampilkan 50 terakhir" : "Tampilkan lebih banyak"}
            </button>
          ) : null}
        </div>
        <div className="mt-2 max-h-[28rem] overflow-auto">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Pair</th>
                <th>Entry</th>
                <th className="r">Harga entry</th>
                <th>Exit</th>
                <th className="r">Rata-rata exit</th>
                <th>Berakhir karena</th>
                <th className="r">Hasil</th>
                <th className="r">R</th>
                <th className="r">Lama</th>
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
                    <td className="r">{t.details.hold_hours.toFixed(1)} jam</td>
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
  if (!runs.length) return <Empty>Belum ada backtest. Buat di tab Tes baru.</Empty>;
  const remove = async (id: number) => {
    if (!window.confirm(`Hapus backtest #${id}?`)) return;
    try {
      await apiSend("DELETE", `backtest/runs/${id}`);
      onDeleted();
    } catch (err) {
      window.alert(err instanceof Error ? err.message : "Gagal menghapus.");
    }
  };
  return (
    <div className="max-h-96 overflow-auto">
      <table className="grid-table">
        <thead>
          <tr>
            <th>#</th>
            <th>Strategi</th>
            <th className="r">Hasil</th>
            <th className="r">Rata-rata R</th>
            <th className="r">Trade</th>
            <th>Metode</th>
            <th>Pair</th>
            <th>Status</th>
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
                <td className={`r ${ret.cls}`}>{ret.text}</td>
                <td className={`r ${signed(r.headline?.expectancy_r, "").cls}`}>{fmt(r.headline?.expectancy_r)}</td>
                <td className="r">{r.mode === "pattern_report" ? "—" : (r.headline?.trades ?? "—")}</td>
                <td className="text-muted">{MODES[r.mode]?.label ?? r.mode}</td>
                <td>{r.symbols.length > 3 ? `${r.symbols.slice(0, 3).join(", ")} +${r.symbols.length - 3}` : r.symbols.join(", ")}</td>
                <td className={r.status === "failed" ? "text-down" : r.status === "completed" ? "" : "text-brass"}>
                  {r.status === "running" ? r.progress ?? "Berjalan" : (RUN_STATUS[r.status] ?? r.status)}
                </td>
                <td className="r">
                  {r.status !== "running" ? (
                    <button
                      type="button"
                      aria-label={`Hapus backtest ${r.id}`}
                      className="text-faint hover:text-down"
                      onClick={(e) => {
                        e.stopPropagation();
                        void remove(r.id);
                      }}
                    >
                      Hapus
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
  const params = useSearchParams();
  const meta = useApi<StrategiesResponse>("strategies");
  const runs = useApi<{ runs: BacktestRunSummary[] }>("backtest/runs", 5000);
  const [picked, setSelected] = useState<number | null>(null);
  const [chosenTab, setTab] = useState<"results" | "new" | null>(params.has("strategy") ? "new" : null);
  const firstDone = useMemo(() => runs.data?.runs.find((r) => r.status === "completed")?.id ?? null, [runs.data]);
  const selected = picked ?? firstDone;
  const selectedRun = runs.data?.runs.find((r) => r.id === selected);
  const tab = chosenTab ?? (runs.data && runs.data.runs.length === 0 ? "new" : "results");

  return (
    <div className="max-w-6xl space-y-8">
      <PageHeader title="Backtest">
        <span>Uji strategi di data historis asli, lengkap dengan biaya, sebelum dipercaya pakai uang.</span>
      </PageHeader>
      {meta.error ? <ErrorNote message={meta.error} /> : null}
      <div role="tablist" aria-label="Backtest" className="flex gap-2">
        {(
          [
            ["results", `Hasil${runs.data ? ` (${runs.data.runs.length})` : ""}`],
            ["new", "Tes baru"],
          ] as const
        ).map(([k, label]) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={tab === k}
            onClick={() => setTab(k)}
            className={`rounded-sm border px-3 py-1.5 ${tab === k ? "border-paper bg-paper text-ground" : "border-rule-strong text-muted hover:text-paper"}`}
          >
            {label}
          </button>
        ))}
      </div>
      {tab === "new" ? (
        <section aria-label="Tes baru" className="max-w-2xl">
          {meta.data ? (
            <NewRun
              meta={meta.data}
              onQueued={(id) => {
                setSelected(id);
                setTab("results");
                runs.reload();
              }}
            />
          ) : (
            <Loading />
          )}
        </section>
      ) : (
        <section aria-label="Hasil" className="min-w-0 space-y-8">
          {runs.error ? <ErrorNote message={runs.error} /> : null}
          {runs.data ? (
            <Runs
              runs={runs.data.runs}
              selected={selected}
              onSelect={setSelected}
              onDeleted={() => {
                setSelected(null);
                runs.reload();
              }}
            />
          ) : (
            <Loading />
          )}
          {selected !== null ? (
            <div className="border-t border-rule pt-6">
              <Detail key={`${selected}-${selectedRun?.status}`} id={selected} />
            </div>
          ) : null}
        </section>
      )}
    </div>
  );
}
