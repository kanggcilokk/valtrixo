// Words and numbers shared by the Forecast and Performa pages.

import type { ForecastHorizon, HorizonForecast, SideCall } from "./types";

export const HORIZONS: ForecastHorizon[] = ["1H", "4H", "24H", "3D", "7D"];

export const HORIZON_LABEL: Record<ForecastHorizon, string> = {
  "1H": "1 jam",
  "4H": "4 jam",
  "24H": "24 jam",
  "3D": "3 hari",
  "7D": "7 hari",
};

export const REGIME_LABEL: Record<string, string> = {
  trend_up: "trend naik",
  trend_down: "trend turun",
  sideways: "sideways",
  volatile: "volatil",
  unknown: "belum diketahui",
};

export const MODEL_LABEL: Record<string, string> = {
  random_walk: "Random walk",
  momentum: "Momentum sederhana",
  lightgbm: "Model LightGBM",
};

/** The registry's keys: the model that makes the ranges, and the one that says higher or lower. The second has no range,
 *  so they are judged apart. */
export const RANGE_MODEL = "lightgbm";
export const SIDE_MODEL = "side";

/** Why a trained model is not used, in words. */
export const REASON_TEXT: Record<string, string> = {
  few_forecasts: "data uji terlalu sedikit",
  not_better: "tidak lebih baik dari patokan",
  coverage: "rentangnya tidak pas 80%",
  live_not_better: "kalah dari patokan di forecast yang sudah berjalan",
  live_claims_not_better: "arahnya salah di forecast yang sudah berjalan",
  median_not_better: "tidak lebih baik dari menebak harga tetap",
  few_claims: "hampir tidak pernah berani menyebut arah",
  claims_not_better: "tidak lebih sering benar dari menebak satu arah terus",
  forecast_failed: "dengan arah, forecast-nya tidak lolos uji",
  few_cases: "data uji terlalu sedikit",
  not_right_enough: "tidak cukup sering benar",
  one_way_better: "menebak satu arah terus sama bagusnya",
  chances_not_better: "persennya belum lebih baik dari 50:50",
  one_half_only: "cuma benar di separuh masa uji",
  live_not_right: "tidak cukup sering benar di prediksi yang sudah berjalan",
};

/** "1 jam", "1 jam dan 4 jam", "1 jam, 4 jam dan 24 jam". */
export function listed(items: string[]): string {
  if (items.length < 2) return items.join("");
  return `${items.slice(0, -1).join(", ")} dan ${items[items.length - 1]}`;
}

const TIPPED = 52; // percent; below this the two sides are as good as even

/** "Naik 56%", "Turun tipis 51%": the likelier side and its chance. `short` leaves out "tipis", for a table cell. */
export function sideText(s: SideCall, short = false): string {
  const chance = Math.round(sideChance(s));
  return `${s.lean === "up" ? "Naik" : "Turun"} ${chance < TIPPED && !short ? "tipis " : ""}${chance}%`;
}

/** The chance of the likelier side, 50 to 100. */
export function sideChance(s: SideCall): number {
  return Math.max(s.chance_up_pct, 100 - s.chance_up_pct);
}

/** Whether the moves these answers call are worth more than buying and selling costs; null when unknown. */
export function paysOff(sides: SideCall[]): boolean | null {
  const known = sides.filter((s) => s.gain_pct != null && s.cost_pct != null);
  return known.length ? known.some((s) => s.proven && Number(s.gain_pct) > Number(s.cost_pct)) : null;
}

export interface ConePoint {
  time: number; // UTC seconds
  lower: number;
  upper: number;
  /** The likelier side of the horizon this point leads to; null when even or unknown. */
  lean: { side: "up" | "down"; proven: boolean } | null;
}

function leanOf(f: HorizonForecast): ConePoint["lean"] {
  return f.side && Math.round(sideChance(f.side)) >= TIPPED ? { side: f.side.lean, proven: f.side.proven } : null;
}

/** The forecast ranges as two lines that open up from the last closed price, one point per candle of `step`
 *  seconds. Stops at the longest horizon that needs at most `maxBars` candles. Between horizons the lines follow
 *  the square root of time, the way uncertainty grows. */
export function cone(forecasts: HorizonForecast[], step: number, maxBars = 60): ConePoint[] {
  const live = forecasts.filter((f) => !f.expired);
  if (!live.length) return [];
  const seconds = (iso: string) => Math.floor(Date.parse(iso) / 1000);
  const newest = live.reduce((a, b) => (seconds(b.reference_at) > seconds(a.reference_at) ? b : a));
  const start = seconds(newest.reference_at);
  const origin = Number(newest.reference_price);
  const ends = live
    .map((f) => ({ time: seconds(f.target_at), lower: Number(f.lower_price), upper: Number(f.upper_price), lean: leanOf(f) }))
    .filter((p) => p.time > start && (p.time - start) / step <= maxBars && p.lower > 0)
    .sort((a, b) => a.time - b.time);
  const known: ConePoint[] = [{ time: start, lower: origin, upper: origin, lean: null }, ...ends];
  // a candle is drawn at its opening time, so a price at time t belongs to the candle that closes at or after t
  const first = Math.ceil(start / step) * step;
  const out: ConePoint[] = [{ time: first - step, lower: origin, upper: origin, lean: ends[0]?.lean ?? null }];
  for (let i = 1; i < known.length; i++) {
    const [a, b] = [known[i - 1], known[i]];
    const root = (t: number) => Math.sqrt(t - start);
    for (let t = Math.max(Math.floor(a.time / step) * step, first) + step; t <= b.time; t += step) {
      const share = (root(t) - root(a.time)) / (root(b.time) - root(a.time));
      const mix = (from: number, to: number) => Math.exp(Math.log(from) + share * (Math.log(to) - Math.log(from)));
      out.push({ time: t - step, lower: mix(a.lower, b.lower), upper: mix(a.upper, b.upper), lean: b.lean });
    }
  }
  return out.length > 1 ? out : [];
}

/** "+1.2%", "-0.35%": two decimals below 1%, one from there on. */
export function signedPct(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  const text = Math.abs(v).toFixed(Math.abs(v) < 1 ? 2 : 1);
  if (Number(text) === 0) return "0%";
  return `${v > 0 ? "+" : "-"}${text}%`;
}

/** Half the width of a range, for a table cell: "±1.2%". */
export function halfWidth(lower: number, upper: number): string {
  const half = (upper - lower) / 2;
  return `±${half.toFixed(half < 1 ? 2 : 1)}%`;
}
