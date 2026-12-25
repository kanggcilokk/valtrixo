import type { Permit, PermitCheck, PermitVerdict } from "./types.ts";

export const TREND_WORD: Record<string, string> = { bullish: "Naik", bearish: "Turun", sideways: "Datar" };
export const VOLATILITY_WORD: Record<string, string> = { high: "Bergejolak", normal: "Biasa", low: "Tenang" };
export const CELLS = [
  { kind: "trend", regime: "bullish" },
  { kind: "trend", regime: "bearish" },
  { kind: "trend", regime: "sideways" },
  { kind: "volatility", regime: "high" },
  { kind: "volatility", regime: "normal" },
  { kind: "volatility", regime: "low" },
] as const;
export const regimeWord = (regime: string): string => TREND_WORD[regime] ?? VOLATILITY_WORD[regime] ?? regime;

export const VERDICT_WORD: Record<PermitVerdict, string> = {
  passed: "Lolos",
  candidate: "Untung, belum terbukti",
  failed: "Tidak lolos",
  few: "Contoh kurang",
};

const CHECK_WORD: Record<PermitCheck, string> = {
  enough: "Contohnya cukup: 60 trade, 12 minggu, 3 masa pasar yang terpisah",
  double_cost: "Tetap untung kalau biayanya dobel",
  both_halves: "Untung di dua paruh waktu",
  better_than_random: "Lebih baik dari masuk acak di kondisi yang sama",
  older_years: "Untung juga di 2020 sampai 2023",
  not_luck: "Bukan kebetulan, walau kombinasi yang diuji banyak",
};
export const CHECKS = Object.entries(CHECK_WORD) as [PermitCheck, string][];

export interface StrategyRow {
  key: string;
  name: string;
  side: Permit["side"];
  mode: boolean;
  detector: boolean;
  cells: (Permit | undefined)[];
}

const RANK: Record<PermitVerdict, number> = { passed: 3, candidate: 2, few: 1, failed: 0 };

/** One row per strategy with its six cells in the order of CELLS: the modes on PAPER first, the best on top. */
export function table(permits: readonly Permit[], market: Permit["market"]): StrategyRow[] {
  const rows = new Map<string, StrategyRow>();
  for (const p of permits) {
    if (p.market !== market) continue;
    const row = rows.get(p.strategy_key) ?? {
      key: p.strategy_key,
      name: p.strategy_name,
      side: p.side,
      mode: p.strategy_key.startsWith("mode:"),
      detector: p.recorded_only,
      cells: CELLS.map(() => undefined),
    };
    const at = CELLS.findIndex((c) => c.kind === p.kind && c.regime === p.regime);
    if (at >= 0) row.cells[at] = p;
    rows.set(p.strategy_key, row);
  }
  const best = (r: StrategyRow) => r.cells.reduce((n, c) => n + (c && c.verdict !== "failed" && c.verdict !== "few" ? RANK[c.verdict] : 0), 0);
  return [...rows.values()].sort((a, b) => Number(b.mode) - Number(a.mode) || best(b) - best(a) || a.name.localeCompare(b.name));
}

/** Strategies that earned in both parts of today's market, the direction and the volatility. */
export function earnedNow(rows: readonly StrategyRow[], trend: string, volatility: string): StrategyRow[] {
  const good = (r: StrategyRow, regime: string) => {
    const c = r.cells[CELLS.findIndex((x) => x.regime === regime)];
    return c?.verdict === "passed" || c?.verdict === "candidate";
  };
  return rows.filter((r) => good(r, trend) && good(r, volatility));
}

/** What a row is: "Mode, SHORT", or a detector that nothing uses yet. */
export function kindOf(r: Pick<StrategyRow, "mode" | "detector" | "side">): string {
  const what = r.mode ? "Mode" : r.detector ? "Detektor baru, cuma dicatat" : "Strategi";
  return `${what}${r.side === "short" ? ", SHORT" : r.side === "both" ? ", LONG dan SHORT" : ""}`;
}

export const signedR = (v: number | null | undefined): string => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(2)}R`);
