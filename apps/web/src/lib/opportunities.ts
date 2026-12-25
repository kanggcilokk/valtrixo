import { signedR, TREND_WORD, VOLATILITY_WORD } from "./regimes.ts";
import type {
  FilterVerdict,
  Opportunity,
  OpportunityDimension,
  OpportunityEvaluation,
  OpportunityFilter,
  OpportunityFlow,
  OpportunityResults,
} from "./types.ts";

const n = (v: number) => v.toLocaleString("en-US");
const join = (x: readonly string[]) => (x.length < 2 ? x.join("") : `${x.slice(0, -1).join(", ")} dan ${x.at(-1)}`);

/** The answer to "is it too strict?", from the numbers only. */
export function answer(e: OpportunityEvaluation): { title: string; text: string } {
  const { refused, issued, needs } = e;
  const than = issued.enough ? `, yang jadi sinyal ${signedR(issued.mean_r)}` : "";
  if (e.verdict === "early") {
    return {
      title: "Belum bisa dinilai",
      text: `Baru ${n(refused.closed)} peluang yang ditolak sudah selesai. Rata-ratanya ditampilkan mulai dari ${needs.shown}.`,
    };
  }
  const soon = e.filters.some((f) => f.verdict !== "few") ? "" : ` Penilaian per filter butuh ${needs.weeks} minggu data.`;
  const seen = `${n(refused.closed)} peluang yang ditolak dan sudah selesai rata-rata ${signedR(refused.mean_r)}${than}.`;
  if (e.verdict === "review") {
    const names = e.filters.filter((f) => f.verdict === "review").map((f) => `“${f.name}” (${f.by_name})`);
    return {
      title: names.length === 1 ? "Satu filter perlu ditinjau" : `${names.length} filter perlu ditinjau`,
      text: `${join(names)} menolak peluang yang ternyata untung. Belum ada yang berubah: melonggarkannya butuh uji histori dan persetujuanmu.`,
    };
  }
  if (e.verdict === "watch") {
    return { title: "Belum kelihatan jelas", text: `${seen} Belum ada filter yang terbukti terlalu ketat.${soon}` };
  }
  return { title: "Filternya belum kelihatan terlalu ketat", text: `${seen} Kalau diloloskan semua, hasilnya rugi.${soon}` };
}

export const FILTER_WORD: Record<FilterVerdict, string> = {
  review: "Perlu ditinjau",
  keep: "Pertahankan",
  few: "Belum cukup data",
};

/** What is still missing before a filter can be judged: "62 dari 100 selesai, 5 dari 12 minggu". */
export function missing(f: OpportunityFilter): string {
  const of = (code: string) => f.conditions.find((c) => c.code === code && !c.met);
  const trades = of("trades");
  const weeks = of("weeks");
  return [
    trades ? `${n(trades.have ?? 0)} dari ${trades.need} selesai` : "",
    weeks ? `${weeks.have ?? 0} dari ${weeks.need} minggu` : "",
  ]
    .filter(Boolean)
    .join(", ");
}

/** Each condition in words, in the order of the answer. */
export function conditionWords(f: OpportunityFilter): { code: string; met: boolean | null; text: string; note: string }[] {
  return f.conditions.map((c) => {
    switch (c.code) {
      case "trades":
        return { ...c, text: `Minimal ${c.need} peluang selesai yang cuma ditolak filter ini`, note: n(c.have ?? 0) };
      case "weeks":
        return { ...c, text: `Tersebar di ${c.need} minggu yang berbeda`, note: `${c.have ?? 0} minggu` };
      case "earned":
        return { ...c, text: "Untung meyakinkan setelah biaya: batas bawah 95% di atas nol", note: c.met === null ? "menunggu data" : `batas bawah ${signedR(c.have)}` };
      default:
        return {
          ...c,
          text: "Tidak lebih buruk dari yang diloloskan",
          note: c.met === null ? "belum bisa dibandingkan" : `${signedR(c.have)} lawan ${signedR(c.need)}`,
        };
    }
  });
}

export const FLOW: readonly (readonly [string, (f: OpportunityFlow) => number, boolean])[] = [
  ["Ditemukan", (f) => f.found, false],
  ["Batal sebelum entry", (f) => f.missed, false],
  ["Masih berjalan", (f) => f.running, false],
  ["Selesai", (f) => f.closed, false],
  ["Kena target atau trailing stop", (f) => f.ends.target, true],
  ["Kena stop di harga entry", (f) => f.ends.breakeven, true],
  ["Kena stop loss", (f) => f.ends.stop, true],
  ["Batas waktu", (f) => f.ends.time, true],
  ["Trend atau pasarnya berubah", (f) => f.ends.trend, true],
  ["Koin berhenti diperdagangkan", (f) => f.ends.gone, true],
];

/** The rows of the flow; the ways to end that never happened are left out. */
export function flow(issued: OpportunityFlow, refused: OpportunityFlow): { label: string; issued: number; refused: number; end: boolean }[] {
  return FLOW.map(([label, of, end]) => ({ label, issued: of(issued), refused: of(refused), end })).filter((r) => !r.end || r.issued + r.refused > 0);
}

export const DIMENSIONS: readonly (readonly [OpportunityDimension, string])[] = [
  ["strategy", "Strategi"],
  ["side", "Arah"],
  ["trend", "Arah pasar"],
  ["volatility", "Gejolak pasar"],
  ["timeframe", "Timeframe"],
  ["category", "Kategori"],
];

const SIDES: Record<string, string> = { "spot:long": "Spot, beli", "futures:long": "Futures LONG", "futures:short": "Futures SHORT", "spot:short": "Spot, jual" };
export const CATEGORY_WORD: Record<string, string> = { high: "HIGH CONVICTION", opportunity: "OPPORTUNITY", rejected: "Tidak masuk kategori" };

export function groupName(by: OpportunityDimension, g: { value: string; name?: string }): string {
  if (by === "side") return SIDES[g.value] ?? g.value;
  if (by === "trend") return TREND_WORD[g.value] ?? g.value;
  if (by === "volatility") return VOLATILITY_WORD[g.value] ?? g.value;
  if (by === "timeframe") return g.value.toUpperCase();
  if (by === "category") return CATEGORY_WORD[g.value] ?? g.value;
  return g.name ?? g.value;
}

/** Those with results first, the most of them on top; what has nothing in this part is left out. */
export function grouped(
  e: OpportunityEvaluation,
  by: OpportunityDimension,
  part: "issued" | "refused",
): { value: string; name: string; r: OpportunityResults }[] {
  return e.groups[by]
    .map((g) => ({ value: g.value, name: groupName(by, g), r: g[part] }))
    .filter((g) => g.r.found > 0)
    .sort((a, b) => b.r.closed - a.r.closed || b.r.found - a.r.found);
}

const EXITS: Record<string, string> = {
  stop: "Kena stop loss",
  breakeven: "Kena stop di harga entry",
  trail: "Kena trailing stop",
  time: "Batas waktu",
  trend: "Trend patah",
  market: "Pasarnya berubah",
  gone: "Koin berhenti diperdagangkan",
};
const MISSES: Record<string, string> = {
  zone: "Tidak pernah masuk zona entry",
  invalid: "Batal sebelum entry",
  no_data: "Datanya hilang",
  gone: "Koin berhenti diperdagangkan",
};

export function stateWord(o: Pick<Opportunity, "state" | "exit_reason" | "hits" | "waits_for">): string {
  if (o.state === "waiting") return "Menunggu entry";
  if (o.state === "open") return o.hits.length ? `Berjalan, ${o.hits.at(-1)?.toUpperCase()} tercapai` : "Berjalan";
  const why = o.exit_reason ?? "";
  if (o.state === "missed") return MISSES[why] ?? "Batal sebelum entry";
  return why.startsWith("tp") ? "Semua target tercapai" : (EXITS[why] ?? "Selesai");
}

const WAYS: Record<string, string> = { category: "Kategori", engine: "Mesin lama", paper: "PAPER", user: "Strategi pantauanmu" };
export const throughWord = (through: readonly string[]): string => through.map((w) => WAYS[w] ?? w).join(", ");

const STAGES: Record<string, string> = { found: "Ditemukan", entry: "Entry", closed: "Selesai", missed: "Batal" };
export const stageWord = (stage: string): string => STAGES[stage] ?? (stage.startsWith("tp") ? `${stage.toUpperCase()} tercapai` : stage);
export const profitFactor = (r: OpportunityResults): string => (r.profit_factor === null ? "—" : r.profit_factor.toFixed(2));
