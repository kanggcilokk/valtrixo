// Positions the owner took because of a signal: names for them, and which signals a trade can name.

import { when } from "./format.ts";
import { MODE_NAMES } from "./paper.ts";
import type { Decision, Linkable } from "./types";

export const signalName = (mode: string): string => MODE_NAMES[mode] ?? mode;

const plain = (v: number) => v.toLocaleString("en-US", { maximumSignificantDigits: 6 });

/** One line for a list: "Spot jangka pendek, 23 Des 14.00, harga 170 (sisa 1.4 SOL)". */
export function signalLine(s: Linkable): string {
  const left = s.held > 0 ? ` (sisa ${plain(s.held)} ${s.symbol.replace(/USDT$/, "")})` : "";
  return `${signalName(s.mode)}, ${when(s.signal_at)}, harga ${plain(s.price)}${left}`;
}

/** The signals a trade can name. A sale only names what is still held; ``keep`` is the one it names already. */
export function choices(
  all: Linkable[],
  trade: { symbol: string; side: "long" | "short"; selling?: boolean },
  keep: number | null = null,
): Linkable[] {
  return all.filter((s) => s.symbol === trade.symbol && s.side === trade.side && (!trade.selling || s.held > 0 || s.id === keep));
}

/** The stop the signal started with, for a form. Null while it waits, and once the stop has moved to the entry. */
export function firstStop(s: Linkable): string | null {
  if (s.stop === null || (s.side === "long" ? s.stop >= s.price * 0.999 : s.stop <= s.price * 1.001)) return null;
  return String(Number(s.stop.toPrecision(6)));
}

/** "ikut sinyal Spot jangka pendek" for advice that follows a signal, null for the general advice. */
export function followed(d: Decision): string | null {
  return d.details.mode ? `ikut sinyal ${signalName(d.details.mode)}` : null;
}

/** Advice per coin: what needs doing first, then what follows a signal, then the rest. */
export function byCoin(list: Decision[]): Record<string, Decision[]> {
  const out: Record<string, Decision[]> = {};
  for (const d of list) if (d.kind === "holding") (out[d.symbol.replace(/USDT$/, "")] ??= []).push(d);
  const rank = (d: Decision) => (d.decision.startsWith("HOLD") ? 2 : 0) + (d.details.mode ? 0 : 1);
  for (const rows of Object.values(out)) rows.sort((a, b) => rank(a) - rank(b) || b.ref_id - a.ref_id);
  return out;
}
