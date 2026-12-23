import type { Decision, DecisionWord, StrategyRecord } from "./types";

export const DECISION_LABEL: Record<DecisionWord, string> = {
  BUY: "BUY",
  LONG: "LONG",
  SHORT: "SHORT",
  WAIT: "WAIT",
  HOLD: "HOLD",
  PARTIAL_SELL: "JUAL SEBAGIAN",
  FULL_SELL: "JUAL SEMUA",
  HOLD_LONG: "HOLD LONG",
  HOLD_SHORT: "HOLD SHORT",
  CLOSE_LONG: "TUTUP LONG",
  CLOSE_SHORT: "TUTUP SHORT",
};

/** Teal to enter, brick to leave, brass to leave in part; holding and waiting stay quiet. */
export function decisionTone(d: DecisionWord): string {
  if (d === "BUY" || d === "LONG") return "text-up";
  if (d === "SHORT" || d === "FULL_SELL" || d === "CLOSE_LONG" || d === "CLOSE_SHORT") return "text-down";
  if (d === "PARTIAL_SELL") return "text-brass";
  return d === "WAIT" ? "text-muted" : "";
}

/** True when the owner has something to do for a coin or position they hold. */
export function needsAction(d: Decision): boolean {
  return d.kind !== "pair" && !d.decision.startsWith("HOLD");
}

export const TIER_LABEL: Record<StrategyRecord["tier"], string> = {
  proven: "lolos",
  trial: "percobaan",
  losing: "rugi",
  unmeasured: "data kurang",
};

export const TIER_TONE: Record<StrategyRecord["tier"], string> = {
  proven: "text-up",
  trial: "text-brass",
  losing: "text-down",
  unmeasured: "text-muted",
};

/** What to sell, as a quantity of the coin, from the advised share. */
export function sellQuantity(d: Decision): string | null {
  const { quantity, sell_pct } = d.details;
  if (!quantity || !sell_pct) return null;
  return (Number(quantity) * sell_pct).toLocaleString("en-US", { maximumSignificantDigits: 6 });
}

export function rText(v: number | null | undefined, digits = 2): string {
  return v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}R`;
}
