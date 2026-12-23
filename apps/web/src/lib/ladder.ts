// Where the price stands between the stop and the targets, as positions on a line from 0 (the stop) to 100 (the
// last target). Losing is always on the left and winning on the right, for a short as well.

export interface LadderInput {
  side: "long" | "short";
  entry: number | null;
  stop: number | null;
  targets: number[];
  /** Targets reached, as "tp1". */
  hits?: string[];
  price: number | null;
  /** What the percentages count from: the entry for a signal, the price now for what is held. */
  from?: "entry" | "price";
}

export interface Rung {
  kind: "stop" | "entry" | "target";
  label: string;
  price: number;
  /** Percent from ``from``; null for the entry itself and for a target that has been reached. */
  away: number | null;
  at: number;
  /** Where its label goes on a phone and on a wide screen: moved aside when two would overlap. */
  labelAt: number;
  labelWide: number;
  hit: boolean;
}

export interface Ladder {
  rungs: Rung[];
  now: { price: number; at: number; away: number | null } | null;
  /** From the entry to the price: what has been gained or lost so far. */
  run: { from: number; to: number; gain: boolean } | null;
}

/** Labels near an end of the line are aligned to it, so they reach further in than the centred ones. */
export const EDGE = 8;

/** Moves labels of ``width`` (percent of the line) apart, as little as needed. */
export function spread(at: number[], width: number): number[] {
  const out = [...at];
  const gap = (a: number, b: number) => (a < EDGE || b > 100 - EDGE ? 1.5 : 1) * width;
  const last = out.length - 1;
  for (let i = 1; i <= last; i++) out[i] = Math.max(out[i], out[i - 1] + gap(out[i - 1], out[i]));
  if (last >= 0 && out[last] > 100 - EDGE) out[last] = 100;
  for (let i = last - 1; i >= 0; i--) out[i] = Math.min(out[i], out[i + 1] - gap(out[i], out[i + 1]));
  return out.map((x) => Math.max(0, x));
}

/** Null when there is nothing to draw: no stop, or everything at one price. */
export function ladder(x: LadderInput): Ladder | null {
  const sign = x.side === "short" ? -1 : 1;
  const base = x.entry ?? x.price;
  if (x.stop === null || base === null || !(base > 0)) return null;
  const atEntry = x.entry !== null && Math.abs(x.stop / x.entry - 1) < 0.001;
  const rows: { kind: Rung["kind"]; label: string; price: number; hit: boolean }[] = [
    { kind: "stop", label: atEntry ? "Stop di entry" : "Stop", price: x.stop, hit: false },
  ];
  if (x.entry !== null && !atEntry) rows.push({ kind: "entry", label: "Entry", price: x.entry, hit: false });
  x.targets.forEach((price, i) => rows.push({ kind: "target", label: `TP${i + 1}`, price, hit: x.hits?.includes(`tp${i + 1}`) ?? false }));
  const values = [...rows.map((r) => r.price), ...(x.price !== null ? [x.price] : [])].map((v) => v * sign);
  const low = Math.min(...values);
  let high = Math.max(...values);
  // without a target the line would end at the price: leave room to the right, the trade has no ceiling
  if (!x.targets.length) high += (high - low) * 0.35;
  if (!(high > low)) return null;
  const place = (v: number) => ((v * sign - low) / (high - low)) * 100;
  const start = x.from === "price" && x.price ? x.price : base;
  const away = (v: number) => (v / start - 1) * 100;
  const ordered = rows.map((r) => ({ ...r, at: place(r.price) })).sort((a, b) => a.at - b.at);
  const narrow = spread(ordered.map((r) => r.at), 24);
  const wide = spread(ordered.map((r) => r.at), 13);
  const rungs = ordered.map((r, i) => ({ ...r, away: r.kind === "entry" || r.hit || r.price === start ? null : away(r.price), labelAt: narrow[i], labelWide: wide[i] }));
  const now = x.price !== null ? { price: x.price, at: place(x.price), away: x.entry !== null ? (x.price / x.entry - 1) * 100 * sign : null } : null;
  const from = x.entry !== null ? place(x.entry) : null;
  const run = now && from !== null ? { from: Math.min(from, now.at), to: Math.max(from, now.at), gain: now.at >= from } : null;
  return { rungs, now, run };
}

/** The price a PAPER trade stands at, from its entry and its result so far. */
export function priceFromResult(entry: number | null, resultPct: number | null, side: "long" | "short"): number | null {
  if (entry === null || resultPct === null) return null;
  return entry * (1 + ((side === "short" ? -1 : 1) * resultPct) / 100);
}
