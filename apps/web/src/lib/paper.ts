// Words and figures for the modes' PAPER trades.

import type { PaperMode, PaperTrade } from "./types";

export const MODE_NAMES: Record<string, string> = {
  futures_trend: "BTC + ETH, LONG/SHORT",
  spot_orders: "Spot jangka pendek",
  spot_hours: "Spot jangka pendek",
  spot_days: "Spot jangka pendek",
  futures_hours_long: "Futures LONG",
  futures_days_long: "Futures LONG",
  spot_weeks: "Spot jangka panjang",
  futures_hours_fade: "Futures SHORT",
  futures_days_fade: "Futures SHORT",
  spot_hours_weak: "Spot jangka pendek",
  futures_hours_long_weak: "Futures LONG",
};

export const EXIT_WORDS: Record<string, string> = {
  stop: "Kena stop loss",
  breakeven: "Kena stop di harga entry",
  trail: "Kena trailing stop",
  time: "Sudah 7 hari",
  trend: "Trend patah",
  market: "BTC di bawah rata-rata 200 hari",
  gone: "Koin berhenti diperdagangkan",
};

export function percent0(v: number): string {
  const n = Math.round(v);
  return n === 0 ? "0%" : `${n > 0 ? "+" : ""}${n}%`;
}

/** "+5% sampai +17%", or one figure when both ends round to the same. */
export function between(a: number, b: number): string {
  return percent0(a) === percent0(b) ? `sekitar ${percent0(a)}` : `${percent0(a)} sampai ${percent0(b)}`;
}

export function days([a, b]: [number, number]): string {
  const [x, y] = [Math.max(1, Math.round(a)), Math.max(1, Math.round(b))];
  return x === y ? `${x} hari` : `${x} sampai ${y} hari`;
}

const clock = (v: string) =>
  new Date(v).toLocaleString("id-ID", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

export function waitingNote(t: Pick<PaperTrade, "state" | "until" | "hits">, term: PaperMode["term"]): string {
  if (t.state === "open") return t.hits.length ? `${t.hits.at(-1)?.toUpperCase()} tercapai` : "Posisi berjalan";
  if (term === "trend") return "Masuk di candle berikutnya";
  if (term === "weeks" || !t.until) return "Dibeli di candle berikutnya";
  return `Menunggu harga di zona entry, sampai ${clock(t.until)}`;
}

/** The mode that lists buy orders every morning. */
export const ORDERS_MODE = "spot_orders";

/** How often a mode looks for new trades: "dicek tiap jam". */
export function cadence(m: Pick<PaperMode, "every_hours"> & { mode?: string }): string {
  if (m.mode === ORDERS_MODE) return "order pagi 07:00 WIB, sisanya dicek tiap jam";
  return m.every_hours === 1 ? "dicek tiap jam" : "dicek sekali sehari, 07:00 WIB";
}

/** What the market filter says now, and what follows from it. */
export function paperMarket(modes: PaperMode[]): { text: string; then: string } {
  const known = modes.find((m) => m.strong !== null && m.distance_pct !== null);
  const both = modes.some((m) => m.active && !m.filtered);
  if (!known) {
    const passed = modes.some((m) => m.passed);
    return passed
      ? { text: "Uji coba belum mulai.", then: "Mulainya sendiri di candle 15 menit berikutnya setelah worker jalan." }
      : {
          text: "Belum ada mode yang lolos uji histori versi ini.",
          then: "Hasil ujinya ada di Riset › Performa › Uji dua mode.",
        };
  }
  const away = Math.abs(known.distance_pct ?? 0).toFixed(0);
  const since = known.since
    ? `, sejak ${new Date(known.since).toLocaleDateString("id-ID", { day: "numeric", month: "long", year: "numeric" })}`
    : "";
  return known.strong
    ? { text: `BTC ${away}% di atas rata-rata 200 harinya${since}.`, then: "Semua mode boleh membuka trade baru kalau ada setup." }
    : {
        text: `BTC ${away}% di bawah rata-rata 200 harinya${since}.`,
        then: both
          ? "Mode yang cuma beli menunggu. LONG/SHORT di BTC dan ETH tetap jalan."
          : "Selama itu tidak ada trade baru dan uangnya tetap USDT. Kamu dikabari di Telegram begitu pasarnya sehat lagi.",
      };
}

/** What the trial without the BTC filter is doing now. */
export function trialState(trials: PaperMode[]): string {
  if (!trials.some((m) => m.passed)) return "Mulainya sendiri setelah uji histori berikutnya, Senin dini hari, karena angka historinya diukur dulu.";
  const known = trials.find((m) => m.strong !== null);
  if (!known) return "Mulainya sendiri di candle berikutnya setelah worker jalan.";
  return known.strong ? "BTC sedang di atas rata-rata 200 harinya, jadi tidak ada yang ditahan dan uji ini tidak membuka trade." : "Sekarang uji ini jalan, karena BTC di bawah rata-rata 200 harinya.";
}
