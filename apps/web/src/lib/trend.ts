// BTC and ETH futures, long or short: what the two cards on Ringkasan and Sinyal say.

import type { PaperMode, PaperResponse, PaperTrade, TrendCoin } from "./types";

export const TREND_MODE = "futures_trend";

export interface TrendCard {
  coin: string;
  /** What to be in now. */
  word: "LONG" | "SHORT" | "TUNGGU";
  now: TrendCoin;
  /** The PAPER trade that runs; null while waiting. */
  trade: PaperTrade | null;
  /** The daily closes that change something, the nearest first. */
  turns: { what: string; price: number }[];
  /** Why it waits, or what ends the trade when no price can be named. */
  note: string;
}

/** The mode, once it may trade, and until its last trade has ended. Otherwise its cards are not shown. */
export function trendMode(paper: PaperResponse | null | undefined): PaperMode | null {
  return paper?.enabled ? (paper.modes.find((m) => m.mode === TREND_MODE && (m.active || m.running.length > 0)) ?? null) : null;
}

function waiting(now: TrendCoin, m: PaperMode): Pick<TrendCard, "turns" | "note"> {
  const turns = [
    ...(now.long_above !== null ? [{ what: "LONG kalau tutup harian di atas", price: now.long_above }] : []),
    ...(now.short_below !== null ? [{ what: "SHORT kalau tutup harian di bawah", price: now.short_below }] : []),
  ].sort((a, b) => Math.abs(a.price - now.close) - Math.abs(b.price - now.close));
  if (now.agreed === null) return { turns, note: "Ketiga rata-ratanya belum sepakat, jadi belum ada posisi." };
  const side = now.agreed.toUpperCase();
  const stopped = m.finished.find((t) => t.symbol === now.symbol);
  if (stopped?.exit_reason === "stop" && stopped.side === now.agreed)
    return { turns, note: `Arahnya masih ${side}, tapi trade terakhir kena stop. Masuk lagi setelah ketiganya sempat tidak sepakat.` };
  if (now.late) return { turns, note: `Trend ${side}-nya sudah jalan ${now.agreed_days} hari. Mode ini cuma masuk di awal trend, jadi tunggu yang berikutnya.` };
  return { turns, note: `Ketiganya sepakat ${side}. Masuknya di pengecekan berikutnya, jam 07:00 WIB.` };
}

export function trendCards(paper: PaperResponse, m: PaperMode): TrendCard[] {
  return paper.trend.map((now) => {
    const coin = now.symbol.replace(/USDT$/, "");
    const trade = m.running.find((t) => t.symbol === now.symbol) ?? null;
    if (!trade) return { coin, word: "TUNGGU", now, trade, ...waiting(now, m) };
    const long = trade.side === "long";
    const end = long ? now.out_long : now.out_short;
    return {
      coin,
      word: long ? "LONG" : "SHORT",
      now,
      trade,
      turns: end === null ? [] : [{ what: `Tutup kalau tutup harian di ${long ? "bawah" : "atas"}`, price: end }],
      note:
        end === null
          ? "Trend-nya sudah balik. Ditutup di pengecekan berikutnya."
          : now.late && !trade.followed
            ? `Trend-nya sudah jalan ${now.agreed_days} hari. Kalau belum ikut, tunggu yang berikutnya.`
            : "",
    };
  });
}

/** What the account loses when the stop is hit, in percent of the PAPER money. */
export function lossAtStop(t: PaperTrade): number | null {
  const entry = t.entry_price ?? t.price;
  return t.stop === null || !entry ? null : t.share_pct * Math.abs(t.stop / entry - 1);
}
