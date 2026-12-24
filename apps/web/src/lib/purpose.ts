// What a coin is held for, and the words for its long-term sheet.

import type { CoinOutlook, Decision, PortfolioHolding, Purpose } from "./types";

export const PURPOSES: readonly (readonly [Purpose, string])[] = [
  ["short", "Jangka pendek"],
  ["long", "Jangka panjang"],
  ["keep", "Simpan"],
];

/** Next to the word "Tujuan", where three full names do not fit on a phone. */
export const PURPOSES_SHORT: readonly (readonly [Purpose, string])[] = [
  ["short", "Pendek"],
  ["long", "Panjang"],
  ["keep", "Simpan"],
];

export const PURPOSE_NAME: Record<Purpose, string> = { short: "jangka pendek", long: "jangka panjang", keep: "disimpan" };

export const PURPOSE_TEXT: Record<Purpose, string> = {
  short: "Jangka pendek: dinilai pakai garis stop dan trend harian koinnya. Biasanya sudah disuruh jual dalam beberapa minggu.",
  long: "Jangka panjang: pegang selama BTC di atas rata-rata 200 harinya, atau selama BTC murah. Di luar itu, di luar pasar dulu.",
  keep: "Simpan: tidak pernah disuruh jual. Kamu cuma dikasih catatan soal risikonya.",
};

/** A price of which only the size matters: "68,400", "0.3521". */
export const about = (v: number) => v.toLocaleString("en-US", { maximumSignificantDigits: 4 });
const no = (v: number, digits = 0) => v.toFixed(digits).replace(".", ",");
export const signedPct = (v: number, digits = 0) => {
  const text = no(v, digits);
  return /^-?0(,0+)?$/.test(text) ? "0%" : `${v > 0 ? "+" : ""}${text}%`;
};

export function rangeName(days: number): string {
  return days === 365 ? "1 tahun lagi" : `${Math.round(days / 30)} bulan lagi`;
}

/** Money without the noise: "$3,1 miliar". */
export function big(v: number): string {
  if (v >= 1e12) return `$${no(v / 1e12, 2)} triliun`;
  if (v >= 1e9) return `$${no(v / 1e9, v >= 1e10 ? 0 : 1)} miliar`;
  return `$${no(v / 1e6)} juta`;
}

export function count(v: number): string {
  if (v >= 1e6) return `${no(v / 1e6, 1)} juta`;
  return v >= 1e3 ? `${no(v / 1e3)} ribu` : no(v);
}

export const SIZE_NAME = { large: "koin besar", medium: "koin menengah", small: "koin kecil, risikonya lebih tinggi" } as const;

export const NEW_PURPOSE = "Tujuannya baru kamu ganti. Sarannya dihitung ulang di candle 15 menit berikutnya.";

/** Advice worked out for another purpose than the coin has now says nothing any more: it is held back until it is new. */
export function afterChoice(decisions: Decision[], holdings: Pick<PortfolioHolding, "asset" | "purpose">[]): Decision[] {
  const chosen = new Map(holdings.map((h) => [`${h.asset}USDT`, h.purpose]));
  return decisions.map((d) => {
    const now = chosen.get(d.symbol);
    if (d.kind !== "holding" || d.details.mode || !now || (d.details.purpose ?? null) === now) return d;
    return { ...d, decision: "HOLD", reasons: [NEW_PURPOSE], risks: [], details: { quantity: d.details.quantity, purpose: now } };
  });
}

const FAILED: Record<NonNullable<CoinOutlook["test"]>["checks"][number]["code"], string> = {
  enough: "contoh pembeliannya masih sedikit",
  middle: "hasil tengahnya kalah dari simpan terus",
  worst: "10% terburuknya tidak lebih baik dari simpan terus",
  general: "rata-ratanya kalah dari aturan jangka pendek",
  halves: "di salah satu paruh waktu, 10% terburuknya tidak lebih baik dari simpan terus",
};

export function whyNot(test: CoinOutlook["test"]): string | null {
  const failed = test?.checks.filter((c) => !c.passed).map((c) => FAILED[c.code]) ?? [];
  return failed.length ? `Belum lolos karena ${failed.join(", dan ")}.` : null;
}

type Market = NonNullable<CoinOutlook["market"]>;

export function marketTitle(m: Market): { word: string; tone: "up" | "brass" | "down" | "plain" } {
  if (m.kind === "healthy") return { word: "Pasar sehat", tone: "up" };
  if (m.kind === "cheap") return { word: "BTC murah", tone: "brass" };
  if (m.kind === "weak") return { word: "BTC lemah", tone: "down" };
  return { word: "Belum bisa dinilai", tone: "plain" };
}

export function marketText(m: Market): string {
  const side = m.distance_pct > 0 ? "di atas" : "di bawah";
  const line = `BTC ${no(Math.abs(m.distance_pct))}% ${side} rata-rata 200 harinya`;
  if (m.mvrv === null) return `${line}. Data harga beli pemiliknya telat.`;
  return `${line}, dan harganya ${no(m.mvrv, 2)}x harga beli rata-rata semua pemiliknya.`;
}

/** Where a price lies between the ends of a range, 0 to 100. Prices grow by factors, so the scale does too. */
export function place(low: number, high: number, at: number): number {
  const share = Math.log(at / low) / Math.log(high / low);
  return Math.min(100, Math.max(0, share * 100));
}

export function costNote(r: CoinOutlook["ranges"][number] | undefined, cost: number | null): string | null {
  if (!r || !cost) return null;
  const where = cost > r.high ? "di atas" : cost < r.low ? "di bawah" : "masih di dalam";
  return `Harga rata-ratamu ${about(cost)} ${where} rentang ${rangeName(r.days).replace(" lagi", "")}.`;
}

export interface WayRow {
  name: string;
  average: string;
  middle: string;
  worst: string;
}

/** The three ways of leaving in the rule's history test, side by side. */
export function wayRows(test: CoinOutlook["test"]): WayRow[] {
  const w = test?.ways;
  if (!w?.hold || !w.general || !w.long) return [];
  const names = [
    ["Simpan terus", w.hold],
    ["Aturan jangka pendek", w.general],
    ["Aturan jangka panjang", w.long],
  ] as const;
  return names.map(([name, x]) => ({ name, average: signedPct(x.average_pct), middle: signedPct(x.middle_pct), worst: signedPct(x.worst_tenth_pct) }));
}
