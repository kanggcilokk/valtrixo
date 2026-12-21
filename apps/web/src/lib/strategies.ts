// How strategies are grouped in the menu-facing pages (Strategi, Backtest).

export type StrategyCategory = "spot_short" | "futures" | "spot_long";

export const CATEGORIES: { key: StrategyCategory; label: string; note: string }[] = [
  {
    key: "spot_short",
    label: "Spot jangka pendek",
    note: "Ditahan beberapa jam sampai 2 minggu. Long saja; bisa juga dijalankan di futures lewat pilihan Market.",
  },
  {
    key: "futures",
    label: "Futures",
    note: "Strategi short, khusus futures USDT-M. Untuk long di futures, pakai strategi Spot jangka pendek dengan Market Futures.",
  },
  {
    key: "spot_long",
    label: "Spot jangka panjang",
    note: "Ditahan berminggu-minggu sampai berbulan-bulan, di chart harian. Spot saja, long saja.",
  },
];

/** Items grouped in CATEGORIES order; unknown categories fall into the first group. */
export function byCategory<T extends { category?: StrategyCategory }>(items: T[]) {
  return CATEGORIES.map((c) => ({
    ...c,
    items: items.filter((i) => (i.category ?? "spot_short") === c.key),
  })).filter((g) => g.items.length > 0);
}
