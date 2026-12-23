"use client";

import { Segments } from "./ui";

export type Market = "spot" | "futures";
const OPTIONS = [
  ["spot", "Spot"],
  ["futures", "Futures"],
] as const;

/** Spot and futures are separate markets with separate data; pages show one at a time. */
export function MarketSwitch({ value, onChange }: { value: Market; onChange: (m: Market) => void }) {
  return <Segments label="Market" options={OPTIONS} value={value} onChange={onChange} />;
}
