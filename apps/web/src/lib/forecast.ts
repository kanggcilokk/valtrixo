// Words and numbers shared by the Forecast and Performa pages.

import type { ForecastHorizon } from "./types";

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
};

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
